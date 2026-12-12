"""The fleet monitor: polls every machine, keeps the history, serves one status page.

Machines are the [nodes] (Macs) plus any [[monitor.host]] (Linux GPU boxes, the controller itself).
Each is read over SSH every interval_seconds with tools that need no admin rights:
- Linux: nvidia-smi, /proc and /sys;
- macOS: ioreg, vm_stat, sysctl, pmset, plus macmon (https://github.com/vladkens/macmon) when it is installed
  in the node's kit folder, for temperatures, power and fans.
History goes to SQLite (one row per machine per poll) and is kept for retention_days.

Page: /   JSON: /api/latest  /api/history?range=1h|6h|24h|7d|30d
"""

from __future__ import annotations

import concurrent.futures as cf
import http.server
import json
import os
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import urllib.request

from minifleet import __version__

PAGE = os.path.join(os.path.dirname(__file__), "data", "index.html")
RANGES = {"1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
METRICS = ("gpu_util", "temp", "power", "mem_used_pct")

MAC = r"""
p=$(ioreg -r -d 1 -w 0 -c IOAccelerator | grep -o '"PerformanceStatistics" = {[^}]*}' | head -1)
echo "gpu_util=$(echo "$p" | grep -o '"Device Utilization %"=[0-9]*' | cut -d= -f2)"
echo "gpu_mem_used=$(echo "$p" | grep -o '"In use system memory"=[0-9]*' | cut -d= -f2)"
echo "cpu_idle=$(top -l 2 -n 0 -s 1 | grep 'CPU usage' | tail -1 | sed -E 's/.* ([0-9.]+)% idle.*/\1/')"
vm_stat | awk '/page size of/{print "page_size="$8} /Pages wired down/{gsub(/\./,"",$4); print "pages_wired="$4}
  /Pages active/{gsub(/\./,"",$3); print "pages_active="$3} /occupied by compressor/{gsub(/\./,"",$5); print "pages_compressed="$5}'
echo "mem_total=$(sysctl -n hw.memsize)"
echo "swap_used_mb=$(sysctl -n vm.swapusage | sed -E 's/.*used = ([0-9.]+)M.*/\1/')"
df -k /System/Volumes/Data | awk 'NR==2{print "disk_free_kb="$4; print "disk_total_kb="$2}'
echo "boot=$(sysctl -n kern.boottime | sed -E 's/^\{ sec = ([0-9]+),.*/\1/')"
echo "load1=$(sysctl -n vm.loadavg | awk '{print $2}')"
t=$(pmset -g therm 2>/dev/null | grep -i 'level' | grep -vi 'has been recorded' | head -1); echo "thermal=${t:-none}"
if [ "${MP:-0}" -gt 0 ]; then
  echo "server=$(curl -s -m 2 127.0.0.1:$MP/api/version | sed -nE 's/.*"version":"([^"]*)".*/\1/p')"
  echo "model=$(curl -s -m 2 127.0.0.1:$MP/api/ps | grep -o '"name":"[^"]*"' | head -1 | cut -d'"' -f4)"
fi
[ -x "$HOME/$KIT/bin/macmon" ] && echo "macmon=$("$HOME/$KIT/bin/macmon" pipe -s 1 -i 500 2>/dev/null | tail -1)"
true
"""

LINUX = r"""
nvidia-smi --query-gpu=name,temperature.gpu,utilization.gpu,power.draw,memory.used,memory.total,fan.speed \
  --format=csv,noheader,nounits 2>/dev/null | head -1 | awk -F', ' '{print "gpu_name="$1; print "gpu_temp="$2;
  print "gpu_util="$3; print "gpu_power="$4; print "gpu_mem_used_mib="$5; print "gpu_mem_total_mib="$6; print "gpu_fan_pct="$7}'
t=0; for z in /sys/class/thermal/thermal_zone*/temp /sys/class/hwmon/hwmon*/temp*_input; do
  v=$(cat "$z" 2>/dev/null); [ "${v:-0}" -gt "$t" ] 2>/dev/null && t=$v; done; echo "cpu_temp_milli=$t"
f=0; for z in /sys/class/hwmon/hwmon*/fan*_input; do v=$(cat "$z" 2>/dev/null); [ "${v:-0}" -gt "$f" ] 2>/dev/null && f=$v; done
echo "fan_rpm=$f"
echo "cpu_idle=$(top -bn2 -d0.5 | grep '%Cpu' | tail -1 | sed -E 's/.* ([0-9.]+) id.*/\1/')"
awk '/^MemTotal:/{print "mem_total_kb="$2} /^MemAvailable:/{print "mem_avail_kb="$2}' /proc/meminfo
df -k / | awk 'NR==2{print "disk_free_kb="$4; print "disk_total_kb="$2}'
echo "uptime=$(cut -d. -f1 /proc/uptime)"
echo "load1=$(cut -d' ' -f1 /proc/loadavg)"
if [ "${MP:-0}" -gt 0 ]; then
  echo "server=$(curl -s -m 2 127.0.0.1:$MP/api/version | sed -nE 's/.*"version":"([^"]*)".*/\1/p')"
  echo "model=$(curl -s -m 2 127.0.0.1:$MP/api/ps | grep -o '"name":"[^"]*"' | head -1 | cut -d'"' -f4)"
fi
true
"""


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------------------------- reading a machine
def parse_mac(kv: dict, now: float | None = None) -> dict:
    s: dict = {"reachable": True}
    s["gpu_util"] = num(kv.get("gpu_util"))
    s["gpu_mem_gb"] = (num(kv.get("gpu_mem_used")) or 0) / 1e9 or None
    # "used" as Activity Monitor counts it: wired (including GPU model weights) + active + compressed
    page, total = num(kv.get("page_size")), num(kv.get("mem_total"))
    pages = [num(kv.get(k)) for k in ("pages_wired", "pages_active", "pages_compressed")]
    s["mem_used_pct"] = 100 * sum(pages) * page / total if page and total and None not in pages else None
    s["mem_total_gb"] = total / 2**30 if total else None
    s["swap_gb"] = (num(kv.get("swap_used_mb")) or 0) / 1024
    boot = num(kv.get("boot"))
    s["uptime_s"] = (now or time.time()) - boot if boot else None
    s["thermal"] = kv.get("thermal", "none")
    try:
        mm = json.loads(kv["macmon"]) if kv.get("macmon") else None
    except ValueError:
        mm = None
    if isinstance(mm, dict):  # macmon: temperatures, power, fans, GPU residency and allocation
        t = mm.get("temp") or {}
        s["temp"] = num(t.get("gpu_temp_avg")) or num(t.get("cpu_temp_avg"))
        s["cpu_temp"] = num(t.get("cpu_temp_avg"))
        # the whole machine's draw from the mains where reported, else the SoC's system power
        s["power"] = num(mm.get("dc_in_power")) or num(mm.get("sys_power")) or num(mm.get("all_power"))
        if mm.get("gpu_active_ratio") is not None:
            s["gpu_util"] = 100 * num(mm["gpu_active_ratio"])
        if mm.get("gpu_mem_alloc"):
            s["gpu_mem_gb"] = num(mm["gpu_mem_alloc"]) / 1e9  # memory the GPU has reserved (a loaded model)
        fans = [f for f in mm.get("fans") or [] if f.get("rpm") is not None]
        if fans:
            s["fan_rpm"] = max(num(f["rpm"]) for f in fans)
            s["fan_max_rpm"] = max(num(f.get("max_rpm")) or 0 for f in fans) or None
        mem = mm.get("memory") or {}
        if mem.get("ram_total"):
            s["mem_used_pct"] = 100 * (num(mem.get("ram_usage")) or 0) / num(mem["ram_total"])
            s["swap_gb"] = (num(mem.get("swap_usage")) or 0) / 2**30
    return s


def parse_linux(kv: dict) -> dict:
    s: dict = {"reachable": True}
    s["gpu_name"] = kv.get("gpu_name")
    s["gpu_util"] = num(kv.get("gpu_util"))
    s["temp"] = num(kv.get("gpu_temp"))
    s["power"] = num(kv.get("gpu_power"))
    used, total = num(kv.get("gpu_mem_used_mib")), num(kv.get("gpu_mem_total_mib"))
    s["gpu_mem_gb"] = used / 1024 if used is not None else None
    s["gpu_mem_total_gb"] = total / 1024 if total is not None else None
    s["gpu_fan_pct"] = num(kv.get("gpu_fan_pct"))
    rpm = num(kv.get("fan_rpm"))
    s["fan_rpm"] = rpm or None
    ct = num(kv.get("cpu_temp_milli"))
    s["cpu_temp"] = ct / 1000 if ct else None
    mt, ma = num(kv.get("mem_total_kb")), num(kv.get("mem_avail_kb"))
    s["mem_used_pct"] = 100 * (1 - ma / mt) if mt and ma is not None else None
    s["mem_total_gb"] = mt / 2**20 if mt else None
    s["uptime_s"] = num(kv.get("uptime"))
    return s


def parse(h: dict, kv: dict) -> dict:
    s = parse_mac(kv) if h["kind"] == "mac" else parse_linux(kv)
    idle = num(kv.get("cpu_idle"))
    s["cpu_util"] = 100 - idle if idle is not None else None
    s["load1"] = num(kv.get("load1"))
    fk, tk = num(kv.get("disk_free_kb")), num(kv.get("disk_total_kb"))
    s["disk_free_gb"] = fk / 1e6 if fk is not None else None
    s["disk_total_gb"] = tk / 1e6 if tk is not None else None
    if h.get("model_port"):
        s["server"] = kv.get("server") or None
        s["model"] = kv.get("model") or None
    return s


def control_path() -> str | None:
    """Where SSH keeps shared connections between polls. Unix sockets are limited to ~104 bytes, and %C expands
    to 40 characters, so a long home path means no connection sharing rather than failed polls."""
    path = os.path.join(os.path.expanduser("~/.ssh"), "cm-minifleet-%C")
    if len(path) - 2 + 40 > 100:
        return None
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    return path


def poll(h: dict, kit_dir: str, control: str | None) -> dict:
    mp = int(h.get("model_port") or 0)
    script = MAC if h["kind"] == "mac" else LINUX
    if h["kind"] == "local":
        cmd, env = ["bash", "-s"], dict(os.environ, MP=str(mp), KIT=kit_dir)
    else:
        share = ["-o", "ControlMaster=auto", "-o", f"ControlPath={control}", "-o", "ControlPersist=300"] if control else []
        cmd = ["ssh", "-i", h["key"], "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
               "-o", "LogLevel=ERROR", "-o", "ServerAliveInterval=15", *share, h["ssh"], f"MP={mp} KIT={kit_dir} bash -s"]
        env = None
    try:
        p = subprocess.run(cmd, input=script, capture_output=True, text=True, timeout=45, env=env)
    except subprocess.TimeoutExpired:
        return {"reachable": False, "error": "timed out"}
    if p.returncode != 0 and "=" not in p.stdout:
        return {"reachable": False, "error": (p.stderr.strip() or f"exit {p.returncode}")[-160:]}
    return parse(h, dict(line.split("=", 1) for line in p.stdout.splitlines() if "=" in line))


# (warning, critical) in °C. Apple silicon GPUs sit at 95-103 °C under full model load with no throttling, so a Mac
# needs its own limits; the NVIDIA defaults would report a healthy Mac as critical all the time.
TEMP_LIMITS = {"mac": (105, 110)}
TEMP_LIMITS_DEFAULT = (80, 88)


def status(h: dict, s: dict) -> tuple[str, str]:
    """Overall state of one machine: (level, text). Levels: good, warning, serious, critical."""
    if not s or not s.get("reachable"):
        return "critical", "Offline"
    issues = []
    free, total = s.get("disk_free_gb"), s.get("disk_total_gb")
    if free is not None:
        pct = 100 * free / total if total else 100
        if free < 20 or pct < 3:
            issues.append(("critical", f"Disk nearly full ({free:.0f} GB free, {100 - pct:.0f}% used)"))
        elif free < 40 or pct < 10:
            issues.append(("warning", f"Disk low ({free:.0f} GB free, {100 - pct:.0f}% used)"))
    t = s.get("temp")
    if t is not None:
        warm, hot = TEMP_LIMITS.get(h.get("kind"), TEMP_LIMITS_DEFAULT)
        if t >= hot:
            issues.append(("critical", f"Hot ({t:.0f} °C)"))
        elif t >= warm:
            issues.append(("warning", f"Warm ({t:.0f} °C)"))
    if (s.get("mem_used_pct") or 0) >= 95:
        issues.append(("warning", "Memory almost full"))
    if s.get("thermal") not in (None, "none"):
        issues.append(("warning", "Thermal warning"))
    if h.get("model_port") and not s.get("server"):
        issues.append(("serious", "Model server down"))
    if not issues:
        return "good", "OK"
    order = {"critical": 0, "serious": 1, "warning": 2}
    issues.sort(key=lambda x: order[x[0]])
    return issues[0][0], "; ".join(text for _, text in issues)


def host_card(h: dict, s: dict) -> dict:
    return dict(name=h["name"], role=h.get("role", ""), kind=h["kind"], hw=h.get("hw", ""),
                group=h.get("group", "servers"), **s)


# ---------------------------------------------------------------------------------------------- data sources
class LiveSource:
    """Polls the real machines in a background thread and stores the history in SQLite."""

    demo = False

    def __init__(self, cfg):
        self.hosts = cfg.monitor_hosts
        self.interval = cfg.monitor_interval
        self.retention_days = cfg.monitor_retention_days
        self.db_path = cfg.monitor_db
        self.kit_dir = cfg.remote_dir
        self.pool_url = cfg.pool_status_url
        self.router_url = cfg.router_status_url
        self._router: tuple[float, dict | None] = (0.0, None)
        self.control = control_path()
        self.latest_by_host: dict[str, dict] = {}
        self.pool: dict = {}
        self.lock = threading.Lock()
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)

    def db(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path, timeout=30)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE IF NOT EXISTS samples (ts INTEGER, host TEXT, data TEXT)")
        c.execute("CREATE INDEX IF NOT EXISTS samples_host_ts ON samples (host, ts)")
        c.execute("CREATE INDEX IF NOT EXISTS samples_ts ON samples (ts)")
        return c

    def router_status(self) -> dict | None:
        """The router's live view (waiting line, running requests, recent routes), cached for half a second for the sidebar."""
        t, cached = self._router
        if time.time() - t < 0.5:
            return cached
        try:
            with urllib.request.urlopen(self.router_url, timeout=2) as r:
                value = json.load(r)
        except Exception:
            value = None
        self._router = (time.time(), value)
        return value

    def pool_status(self) -> dict | None:
        if not self.pool_url:
            return None
        try:
            with urllib.request.urlopen(self.pool_url, timeout=2) as r:
                return json.load(r)
        except Exception:
            return None

    def record(self, ts: int, results: list[dict], pool: dict | None, con: sqlite3.Connection) -> None:
        rows = []
        with self.lock:
            self.pool = pool or {}
            for h, s in zip(self.hosts, results, strict=True):
                s["ts"] = ts
                s["level"], s["status"] = status(h, s)
                b = (pool or {}).get("backends", {}).get(h["name"])
                if b:
                    s["jobs_active"], s["jobs_served"] = b.get("inflight", 0), b.get("served", 0)
                self.latest_by_host[h["name"]] = s
                rows.append((ts, h["name"], json.dumps(s)))
        con.executemany("INSERT INTO samples VALUES (?,?,?)", rows)
        con.commit()

    def collect_forever(self) -> None:
        con, last_trim = self.db(), 0.0
        with cf.ThreadPoolExecutor(max(1, len(self.hosts))) as ex:
            while True:
                t0 = time.time()
                results = list(ex.map(lambda h: poll(h, self.kit_dir, self.control), self.hosts))
                self.record(int(t0), results, self.pool_status(), con)
                if t0 - last_trim > 3600:
                    con.execute("DELETE FROM samples WHERE ts < ?", (int(t0 - self.retention_days * 86400),))
                    con.commit()
                    last_trim = t0
                time.sleep(max(1, self.interval - (time.time() - t0)))

    def start(self) -> None:
        threading.Thread(target=self.collect_forever, daemon=True).start()

    def latest(self) -> dict:
        with self.lock:
            hosts = [host_card(h, self.latest_by_host.get(h["name"], {})) for h in self.hosts]
            pool = {"up": bool(self.pool), "conversations": self.pool.get("conversations")}
        return {"hosts": hosts, "pool": pool}

    def history(self, rng: str) -> dict:
        span = RANGES.get(rng, RANGES["6h"])
        bucket = max(self.interval, span // 120)
        start = int(time.time()) - span
        cols = ", ".join(f"AVG(json_extract(data,'$.{m}'))" for m in METRICS)
        con = self.db()
        try:
            rows = con.execute(f"SELECT host, (ts/{bucket})*{bucket} AS b, {cols} FROM samples "
                               "WHERE ts >= ? GROUP BY host, b ORDER BY b", (start,)).fetchall()
        finally:
            con.close()
        out = {h["name"]: {"t": [], **{m: [] for m in METRICS}} for h in self.hosts}
        for r in rows:
            if r[0] in out:
                out[r[0]]["t"].append(r[1] + bucket // 2)
                for i, m in enumerate(METRICS):
                    out[r[0]][m].append(None if r[2 + i] is None else round(r[2 + i], 1))
        return {"start": start, "end": int(time.time()), "bucket": bucket, "hosts": out}


# ---------------------------------------------------------------------------------------------- web server
class Handler(http.server.BaseHTTPRequestHandler):
    server: MonitorServer

    def log_message(self, *a):
        pass

    def send(self, code: int, body, ctype: str) -> None:
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        src = self.server.source
        url = urllib.parse.urlparse(self.path)
        if url.path in ("/", "/index.html"):
            with open(PAGE, "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if url.path == "/api/latest":
            body = {"interval": src.interval, "retention_days": src.retention_days, "now": int(time.time()),
                    "demo": src.demo, "version": __version__, **src.latest()}
            return self.send(200, json.dumps(body), "application/json")
        if url.path == "/api/router":
            st = src.router_status()
            return self.send(200, json.dumps({**st, "up": True} if st else {"up": False}), "application/json")
        if url.path == "/api/history":
            rng = urllib.parse.parse_qs(url.query).get("range", ["6h"])[0]
            rng = rng if rng in RANGES else "6h"
            return self.send(200, json.dumps({"range": rng, **src.history(rng)}), "application/json")
        self.send(404, "not found", "text/plain")


class MonitorServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, source):
        self.source = source
        super().__init__(addr, Handler)


def serve(source, host: str, port: int) -> None:
    if hasattr(source, "start"):
        source.start()
    kind = "demo data" if source.demo else f"{len(source.hosts)} machine(s), every {source.interval}s"
    print(f"minifleet monitor on http://{host}:{port}/ ({kind})", flush=True)
    MonitorServer((host, port), source).serve_forever()
