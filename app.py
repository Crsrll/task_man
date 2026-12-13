"""Custom Task Manager - Flask + psutil backend.
Run:  pip install flask psutil   then   python app.py
Open: http://127.0.0.1:5000
"""
import os, re, csv, time, shutil, platform, subprocess, threading
import psutil
from flask import Flask, jsonify, render_template, abort

app = Flask(__name__)
NCPU = psutil.cpu_count() or 1
IS_WIN = platform.system() == "Windows"
_procs = {}          # keeps Process objects so cpu_percent works between calls
_last = {"t": time.time(), "disk": psutil.disk_io_counters(), "net": psutil.net_io_counters()}

# One background thread measures CPU once per second. Every request reads this
# shared result, so overlapping requests can no longer reset each other's
# measurement (that is what made the CPU read 0%).
_cpu = {"total": 0.0, "cores": [0.0] * NCPU}


def _cpu_sampler():
    while True:
        cores = psutil.cpu_percent(interval=1, percpu=True)
        _cpu["cores"] = cores
        _cpu["total"] = round(sum(cores) / len(cores), 1)


threading.Thread(target=_cpu_sampler, daemon=True).start()

# ---------- GPU sampler ----------
# Windows: per-process GPU use from the same performance counters the real Task
# Manager reads (any GPU brand). NVIDIA: nvidia-smi adds memory, temperature, watts.
_gpu = {"pids": {}, "total": 0.0, "info": None}
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HAS_NV = shutil.which("nvidia-smi") is not None


def _run(cmd, timeout):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=_NOWIN).stdout
    except Exception:
        return ""


def _num(s):
    try:
        return float(s)
    except ValueError:
        return None


def _gpu_sampler():
    while True:
        if IS_WIN:
            out = _run(["typeperf", r"\GPU Engine(*)\Utilization Percentage", "-sc", "1"], 15)
            lines = [l for l in out.splitlines() if l.startswith('"')]
            if len(lines) >= 2:
                head, vals = list(csv.reader(lines[:2]))
                per = {}
                for name, v in zip(head[1:], vals[1:]):
                    m, x = re.search(r"pid_(\d+)_.*?engtype_([^)]+)\)", name), _num(v)
                    if m and x is not None:
                        e = per.setdefault(int(m.group(1)), {})
                        e[m.group(2)] = e.get(m.group(2), 0.0) + x
                _gpu["pids"] = {p: min(100.0, max(e.values())) for p, e in per.items()}
                eng = {}
                for e in per.values():
                    for k, x in e.items():
                        eng[k] = eng.get(k, 0.0) + x
                _gpu["total"] = min(100.0, max(eng.values())) if eng else 0.0
        if HAS_NV:
            out = _run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
                        "--format=csv,noheader,nounits"], 6).strip().splitlines()
            if out:
                f = [x.strip() for x in out[0].split(",")]
                if len(f) >= 6:
                    _gpu["info"] = {"name": f[0], "mem_used": _num(f[2]), "mem_total": _num(f[3]),
                                    "temp": _num(f[4]), "power": _num(f[5])}
                    if _num(f[1]) is not None:
                        _gpu["total"] = _num(f[1])
        time.sleep(1 if IS_WIN else 2)


threading.Thread(target=_gpu_sampler, daemon=True).start()
_io = {}  # pid -> (total bytes, time) for disk speed


def power_label(score):
    for limit, name in ((1, "Very low"), (5, "Low"), (15, "Moderate"), (40, "High")):
        if score < limit:
            return name
    return "Very high"

_lock = threading.Lock()
_cache = {"t": 0.0, "rows": []}


@app.route("/")
def index():
    return render_template("index.html", host=platform.node(), os=f"{platform.system()} {platform.release()}")


def _collect():
    rows, seen, now = [], set(), time.time()
    conns = {}
    try:
        for c in psutil.net_connections(kind="inet"):
            if c.pid:
                conns[c.pid] = conns.get(c.pid, 0) + 1
    except (psutil.Error, OSError):
        pass
    for p in psutil.process_iter():
        pid = p.pid
        seen.add(pid)
        if pid not in _procs:
            _procs[pid] = p
            try:
                p.cpu_percent(None)
            except psutil.Error:
                pass
        pr = _procs[pid]
        try:
            with pr.oneshot():
                try:
                    user = pr.username()
                except psutil.Error:
                    user = "-"
                try:
                    io = pr.io_counters()
                    tot = io.read_bytes + io.write_bytes
                except (psutil.Error, AttributeError):
                    tot = None
                disk, prev = 0.0, _io.get(pid)
                if tot is not None:
                    if prev:
                        disk = max(0.0, (tot - prev[0]) / max(now - prev[1], 0.001))
                    _io[pid] = (tot, now)
                cpu = round(pr.cpu_percent(None) / NCPU, 1)
                gpu = round(_gpu["pids"].get(pid, 0.0), 1)
                score = cpu + 0.5 * gpu + min(disk / 1048576 * 2, 20)
                rows.append({
                    "pid": pid, "name": pr.name(), "user": user, "cpu": cpu,
                    "mem": pr.memory_info().rss, "threads": pr.num_threads(),
                    "status": pr.status(), "disk": round(disk), "conns": conns.get(pid, 0),
                    "gpu": gpu, "pscore": round(score, 1), "power": power_label(score),
                })
        except psutil.Error:
            continue
    for pid in list(_procs):
        if pid not in seen:
            del _procs[pid]
    for pid in list(_io):
        if pid not in seen:
            del _io[pid]
    return rows


def collect():
    """Process list, measured at most once per second and shared by all tabs."""
    with _lock:
        if time.time() - _cache["t"] >= 1.0:
            _cache.update(rows=_collect(), t=time.time())
        return _cache["rows"]


@app.route("/api/processes")
def processes():
    rows = collect()
    return jsonify({"rows": rows, "cpu": _cpu["total"], "mem": psutil.virtual_memory().percent, "gpu": _gpu["total"]})


def _battery():
    try:
        b = psutil.sensors_battery()
    except Exception:
        b = None
    if not b:
        return None
    return {"percent": round(b.percent), "plugged": bool(b.power_plugged), "secsleft": b.secsleft}


@app.route("/api/performance")
def performance():
    now = time.time()
    dt = max(now - _last["t"], 0.001)
    d, n = psutil.disk_io_counters(), psutil.net_io_counters()
    out = {
        "disk_read": (d.read_bytes - _last["disk"].read_bytes) / dt,
        "disk_write": (d.write_bytes - _last["disk"].write_bytes) / dt,
        "net_sent": (n.bytes_sent - _last["net"].bytes_sent) / dt,
        "net_recv": (n.bytes_recv - _last["net"].bytes_recv) / dt,
    }
    _last.update(t=now, disk=d, net=n)
    vm = psutil.virtual_memory()
    freq = psutil.cpu_freq()
    out.update({
        "cpu": _cpu["total"],
        "cores": _cpu["cores"],
        "freq": round(freq.current) if freq else None,
        "physical": psutil.cpu_count(logical=False), "logical": NCPU,
        "mem_percent": vm.percent, "mem_used": vm.used, "mem_total": vm.total,
        "mem_available": vm.available,
        "procs": len(psutil.pids()),
        "uptime": int(now - psutil.boot_time()),
        "gpu": _gpu["total"], "gpu_info": _gpu["info"],
        "gpu_supported": IS_WIN or _gpu["info"] is not None,
        "battery": _battery(),
    })
    return jsonify(out)


IS_WIN = platform.system() == "Windows"


@app.route("/api/users")
def users():
    """Per-user totals (like the Users tab) plus signed-in sessions."""
    agg = {}
    for p in collect():
        u = agg.setdefault(p["user"], {"user": p["user"], "procs": 0, "cpu": 0.0, "mem": 0})
        u["procs"] += 1
        u["cpu"] = round(u["cpu"] + p["cpu"], 1)
        u["mem"] += p["mem"]
    sessions = [{"user": s.name, "terminal": s.terminal or "-", "started": int(s.started)} for s in psutil.users()]
    return jsonify({"users": list(agg.values()), "sessions": sessions})


@app.route("/api/services")
def services():
    if not IS_WIN:
        return jsonify({"supported": False, "rows": []})
    rows = []
    for s in psutil.win_service_iter():
        try:
            i = s.as_dict()
            rows.append({"name": i["name"], "display": i["display_name"], "status": i["status"],
                         "start": i["start_type"], "pid": i["pid"] or ""})
        except psutil.Error:
            continue
    return jsonify({"supported": True, "rows": rows})


@app.route("/api/service/<name>/<action>", methods=["POST"])
def service_action(name, action):
    if not IS_WIN:
        abort(400, "Services are available on Windows only.")
    if action not in ("start", "stop") or not re.fullmatch(r"[\w .\-]{1,256}", name):
        abort(400, "Bad request.")
    r = subprocess.run(["sc", action, name], capture_output=True, text=True)
    if r.returncode != 0:
        abort(403, "Could not " + action + " the service. Try running as administrator.")
    return jsonify(ok=True)


@app.route("/api/startup")
def startup():
    """Programs that launch at sign-in: registry Run keys and Startup folders."""
    if not IS_WIN:
        return jsonify({"supported": False, "rows": []})
    import winreg
    rows = []
    keys = [(winreg.HKEY_CURRENT_USER, "Current user"), (winreg.HKEY_LOCAL_MACHINE, "All users")]
    for hive, who in keys:
        try:
            with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
                n = winreg.QueryInfoKey(k)[1]
                for i in range(n):
                    name, cmd, _ = winreg.EnumValue(k, i)
                    rows.append({"name": name, "command": str(cmd), "source": "Registry", "scope": who})
        except OSError:
            pass
    folders = [(os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"), "Current user"),
               (os.path.expandvars(r"%PROGRAMDATA%\Microsoft\Windows\Start Menu\Programs\StartUp"), "All users")]
    for path, who in folders:
        if os.path.isdir(path):
            for f in os.listdir(path):
                if f.lower() != "desktop.ini":
                    rows.append({"name": f, "command": os.path.join(path, f), "source": "Startup folder", "scope": who})
    return jsonify({"supported": True, "rows": rows})


@app.route("/api/kill/<int:pid>", methods=["POST"])
def kill(pid):
    if pid == os.getpid():
        abort(403, "This is the Task Manager itself.")
    try:
        psutil.Process(pid).terminate()
        return jsonify(ok=True)
    except psutil.NoSuchProcess:
        abort(404, "Process already ended.")
    except psutil.AccessDenied:
        abort(403, "Access denied. Try running as administrator.")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
