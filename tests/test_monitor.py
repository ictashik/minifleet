import json
import threading
import urllib.request

import pytest

from minifleet import monitor
from minifleet.demo import DemoSource
from minifleet.monitor import LiveSource, MonitorServer, parse, status

MAC_HOST = {"name": "mini-01", "kind": "mac", "model_port": 11703}
LINUX_HOST = {"name": "gpu-box", "kind": "linux", "model_port": 0}


def test_parse_mac_with_macmon():
    macmon = {"temp": {"gpu_temp_avg": 61.2, "cpu_temp_avg": 55.0}, "sys_power": 31.5, "gpu_active_ratio": 0.93,
              "gpu_mem_alloc": 13.1e9, "fans": [{"rpm": 1900, "max_rpm": 4900}],
              "memory": {"ram_total": 24 * 2**30, "ram_usage": 16 * 2**30, "swap_usage": 0}}
    kv = {"cpu_idle": "90.0", "load1": "1.5", "disk_free_kb": "160000000", "disk_total_kb": "245000000",
          "boot": "1000", "thermal": "none", "server": "0.40.21", "model": "gpt-oss:20b", "macmon": json.dumps(macmon)}
    s = parse(MAC_HOST, kv)
    assert s["temp"] == 61.2 and s["power"] == 31.5 and s["gpu_util"] == pytest.approx(93)
    assert s["gpu_mem_gb"] == pytest.approx(13.1) and s["fan_rpm"] == 1900 and s["fan_max_rpm"] == 4900
    assert s["mem_used_pct"] == pytest.approx(100 * 16 / 24)
    assert s["cpu_util"] == pytest.approx(10) and s["disk_free_gb"] == pytest.approx(160)
    assert s["server"] == "0.40.21" and s["model"] == "gpt-oss:20b"
    assert status(MAC_HOST, s) == ("good", "OK")


def test_parse_mac_without_macmon_uses_vm_stat():
    kv = {"page_size": "16384", "pages_wired": "500000", "pages_active": "200000", "pages_compressed": "0",
          "mem_total": str(24 * 2**30), "gpu_util": "12", "macmon": ""}
    s = parse(MAC_HOST, kv)
    assert s["mem_used_pct"] == pytest.approx(100 * 700000 * 16384 / (24 * 2**30))
    assert "temp" not in s and s["gpu_util"] == 12


def test_parse_linux():
    kv = {"gpu_name": "NVIDIA GeForce RTX 4080", "gpu_temp": "65", "gpu_util": "88", "gpu_power": "240.5",
          "gpu_mem_used_mib": "13700", "gpu_mem_total_mib": "16376", "gpu_fan_pct": "58", "cpu_temp_milli": "51000",
          "fan_rpm": "0", "mem_total_kb": "65000000", "mem_avail_kb": "39000000", "uptime": "3600", "cpu_idle": "75"}
    s = parse(LINUX_HOST, kv)
    assert s["temp"] == 65 and s["power"] == 240.5 and s["cpu_temp"] == 51 and s["fan_rpm"] is None
    assert s["mem_used_pct"] == pytest.approx(40) and s["cpu_util"] == 25
    assert "server" not in s  # no model_port, so no server check


@pytest.mark.parametrize("s,level,text", [
    ({"reachable": False}, "critical", "Offline"),
    ({"reachable": True, "disk_free_gb": 10, "disk_total_gb": 245}, "critical", "Disk nearly full"),
    ({"reachable": True, "disk_free_gb": 35, "disk_total_gb": 1800}, "critical", "Disk nearly full"),  # under 3% free
    ({"reachable": True, "disk_free_gb": 35, "disk_total_gb": 960}, "warning", "Disk low"),
    ({"reachable": True, "temp": 90}, "critical", "Hot"),
    ({"reachable": True, "temp": 82}, "warning", "Warm"),
    ({"reachable": True, "mem_used_pct": 97}, "warning", "Memory almost full"),
    ({"reachable": True, "thermal": "CPU_Speed_Limit = 80"}, "warning", "Thermal warning"),
])
def test_status_rules(s, level, text):
    got = status(LINUX_HOST, s)
    assert got[0] == level and got[1].startswith(text)


def test_server_down_is_serious_and_worst_issue_wins():
    s = {"reachable": True, "server": None, "temp": 106}
    assert status(MAC_HOST, s) == ("serious", "Model server down; Warm (106 °C)")


def test_a_mac_at_full_model_load_is_not_hot():
    """Apple silicon GPUs run at 95-103 °C under load with no throttling; the same reading on an NVIDIA card is critical."""
    assert status(MAC_HOST, {"reachable": True, "temp": 98, "server": "0.40"}) == ("good", "OK")
    assert status(MAC_HOST, {"reachable": True, "temp": 111, "server": "0.40"})[0] == "critical"
    assert status(LINUX_HOST, {"reachable": True, "temp": 98})[0] == "critical"


def test_live_history_buckets(cfg):
    src = LiveSource(cfg)
    con = src.db()
    now = int(__import__("time").time())
    results = [{"reachable": True, "gpu_util": 50.0, "temp": 40.0, "power": 10.0, "mem_used_pct": 60.0}
               for _ in cfg.monitor_hosts]
    src.record(now - 120, results, {"backends": {"mini-01": {"inflight": 1, "served": 4}}, "conversations": 1}, con)
    latest = src.latest()
    mini = next(h for h in latest["hosts"] if h["name"] == "mini-01")
    assert mini["jobs_active"] == 1 and mini["jobs_served"] == 4 and mini["level"] == "serious"  # no server reported
    hist = src.history("1h")
    assert hist["hosts"]["mini-01"]["gpu_util"] == [50.0]
    assert set(hist["hosts"]) == {h["name"] for h in cfg.monitor_hosts}


@pytest.fixture
def demo_url():
    srv = MonitorServer(("127.0.0.1", 0), DemoSource())
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_demo_server_end_to_end(demo_url):
    page = urllib.request.urlopen(demo_url + "/").read().decode()
    assert "<title>minifleet monitor</title>" in page
    latest = json.load(urllib.request.urlopen(demo_url + "/api/latest"))
    assert latest["demo"] is True and len(latest["hosts"]) == 8
    levels = {h["name"]: h["level"] for h in latest["hosts"]}
    assert levels["lab-server"] == "warning" and levels["mini-01"] == "good"
    for rng in monitor.RANGES:
        hist = json.load(urllib.request.urlopen(f"{demo_url}/api/history?range={rng}"))
        series = hist["hosts"]["mini-02"]
        assert 100 <= len(series["t"]) <= 125 and len(series["power"]) == len(series["t"])
    assert json.load(urllib.request.urlopen(demo_url + "/api/history?range=bogus"))["range"] == "6h"


def test_router_feed_is_passed_through_and_reports_down_when_the_router_is_not_there(cfg, tmp_path):
    import http.server

    payload = {"now": 1.0, "active": [], "recent": [], "backends": {}, "waiting": [], "conversations": 0, "counts": {}}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    src = LiveSource(cfg)
    srv = MonitorServer(("127.0.0.1", 0), src)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/api/router"
    try:
        src.router_url = "http://127.0.0.1:9/router/status"  # nothing listens there
        assert json.load(urllib.request.urlopen(url)) == {"up": False}
        src._router = (0.0, None)
        src.router_url = f"http://127.0.0.1:{fake.server_address[1]}/router/status"
        got = json.load(urllib.request.urlopen(url))
        assert got["up"] is True and got["conversations"] == 0
    finally:
        srv.shutdown()
        srv.server_close()
        fake.shutdown()
        fake.server_close()


def test_demo_has_router_data_for_the_sidebar(demo_url):
    d = json.load(urllib.request.urlopen(demo_url + "/api/router"))
    assert d["up"] and d["recent"] and {b["kind"] for b in d["backends"].values()} == {"big", "mac"}

