"""Custom Task Manager - Flask + psutil backend.
Run:  pip install flask psutil   then   python app.py
Open: http://127.0.0.1:5000
"""
import os, re, time, platform, subprocess
import psutil
from flask import Flask, jsonify, render_template, abort

app = Flask(__name__)
NCPU = psutil.cpu_count() or 1
_procs = {}          # keeps Process objects so cpu_percent works between calls
_last = {"t": time.time(), "disk": psutil.disk_io_counters(), "net": psutil.net_io_counters()}
psutil.cpu_percent(percpu=True)  # prime


@app.route("/")
def index():
    return render_template("index.html", host=platform.node(), os=f"{platform.system()} {platform.release()}")


def collect():
    rows, seen = [], set()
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
                rows.append({
                    "pid": pid, "name": pr.name(), "user": user,
                    "cpu": round(pr.cpu_percent(None) / NCPU, 1),
                    "mem": pr.memory_info().rss, "threads": pr.num_threads(),
                    "status": pr.status(),
                })
        except psutil.Error:
            continue
    for pid in list(_procs):
        if pid not in seen:
            del _procs[pid]
    return rows


@app.route("/api/processes")
def processes():
    rows = collect()
    return jsonify({"rows": rows, "cpu": psutil.cpu_percent(), "mem": psutil.virtual_memory().percent})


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
        "cpu": psutil.cpu_percent(),
        "cores": psutil.cpu_percent(percpu=True),
        "freq": round(freq.current) if freq else None,
        "physical": psutil.cpu_count(logical=False), "logical": NCPU,
        "mem_percent": vm.percent, "mem_used": vm.used, "mem_total": vm.total,
        "mem_available": vm.available,
        "procs": len(psutil.pids()),
        "uptime": int(now - psutil.boot_time()),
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
