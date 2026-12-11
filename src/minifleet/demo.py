"""Made-up readings for `minifleet monitor demo`: try the dashboard (or take screenshots) without a fleet.

The numbers follow what the real thing shows: Mac minis that idle at a few watts and jump to full GPU while a
helper job runs, a controller that is always somewhat busy, and one server whose disk is filling up.
"""

from __future__ import annotations

import math
import random
import time

from minifleet.monitor import METRICS, RANGES, host_card, status

MODEL, SERVER = "gpt-oss:20b", "0.40.21"

HOSTS = [
    {"name": "controller", "group": "servers", "kind": "local", "hw": "Linux · NVIDIA GB10 · 128 GB unified",
     "role": "main agent, router, this monitor", "model_port": 11434},
    {"name": "gpu-box", "group": "servers", "kind": "linux", "hw": "RTX 4080 16 GB · 64 GB RAM",
     "role": "fast helper, projects", "model_port": 11434},
    {"name": "lab-server", "group": "servers", "kind": "linux", "hw": "NVIDIA L40S 48 GB · 256 GB RAM",
     "role": "projects", "model_port": 0},
] + [{"name": f"mini-0{i}", "group": "macs", "kind": "mac", "hw": "Mac mini M4 · 24 GB", "role": "helper pool",
      "model_port": 11703} for i in range(1, 6)]


def _r(*key) -> random.Random:
    return random.Random(":".join(str(k) for k in key))


def busy(name: str, t: float) -> bool:
    """Is this machine working on a job at time t? Jobs come in 20-minute blocks."""
    block = int(t // 1200)
    p = {"controller": 0.75, "gpu-box": 0.5, "lab-server": 0.3}.get(name, 0.35)
    return _r(name, "busy", block).random() < p


def reading(h: dict, t: float) -> dict:
    """The four charted metrics for one machine at time t."""
    n, b = h["name"], busy(h["name"], t)
    jitter = _r(n, "j", int(t // 60)).uniform(-1, 1)
    day = math.sin(2 * math.pi * (t % 86400) / 86400)
    if h["kind"] == "mac":
        gpu = 93 + 4 * jitter if b else max(0.0, 1.5 + 1.5 * jitter)
        return {"gpu_util": gpu, "temp": 39 + 0.26 * gpu + 1.5 * jitter, "power": 6.5 + 0.28 * gpu + 1.2 * jitter,
                "mem_used_pct": 67 + 1.5 * jitter}
    if n == "controller":
        gpu = (62 if b else 18) + 10 * day + 8 * jitter
        return {"gpu_util": gpu, "temp": 46 + 0.22 * gpu + jitter, "power": 18 + 0.45 * gpu + 2 * jitter,
                "mem_used_pct": 71 + 2 * jitter}
    if n == "gpu-box":
        gpu = 88 + 8 * jitter if b else 2 + 2 * abs(jitter)
        return {"gpu_util": gpu, "temp": 38 + 0.33 * gpu + jitter, "power": 22 + 2.4 * gpu + 6 * jitter,
                "mem_used_pct": 38 + 3 * jitter}
    gpu = 55 + 25 * day + 10 * jitter if b else 0.0
    return {"gpu_util": max(0.0, gpu), "temp": 34 + 0.4 * max(0.0, gpu) + jitter,
            "power": 36 + 2.6 * max(0.0, gpu) + 5 * jitter, "mem_used_pct": 54 + 4 * jitter}


class DemoSource:
    demo = True
    interval = 30
    retention_days = 30

    def __init__(self):
        self.hosts = HOSTS
        self.started = time.time()
        self.served = {h["name"]: _r(h["name"], "served").randint(6, 15) for h in HOSTS if h["group"] == "macs"}

    def latest(self) -> dict:
        now = time.time()
        cards = []
        for h in self.hosts:
            n, b, r = h["name"], busy(h["name"], now), _r(h["name"], "fixed")
            s = {"reachable": True, "ts": int(now) - 4, **reading(h, now)}
            s["cpu_util"] = (35 if b else 4) + r.uniform(0, 6)
            s["load1"] = (2.4 if b else 0.4) + r.uniform(0, 0.6)
            s["uptime_s"] = 86400 * r.uniform(1.5, 6) + (now - self.started)
            if h["kind"] == "mac":
                s.update(disk_total_gb=245.1, disk_free_gb=r.uniform(150, 175), gpu_mem_gb=13.1, swap_gb=0.0,
                         fan_rpm=1900 if b else 1000, fan_max_rpm=4900, cpu_temp=s["temp"] - 3, thermal="none",
                         mem_total_gb=24.0, server=SERVER, model=MODEL,
                         jobs_active=1 if b else 0, jobs_served=self.served[n] + int((now - self.started) // 900))
            elif n == "controller":
                s.update(disk_total_gb=3840.0, disk_free_gb=2950.0, gpu_mem_gb=None, cpu_temp=s["temp"] - 4,
                         mem_total_gb=119.7, server=SERVER, model="qwen3-coder:30b")
            elif n == "gpu-box":
                s.update(disk_total_gb=1950.0, disk_free_gb=1310.0, gpu_mem_gb=13.4, gpu_mem_total_gb=16.0,
                         gpu_fan_pct=58 if b else 30, cpu_temp=51.0, mem_total_gb=62.5, server=SERVER, model=MODEL)
            else:
                s.update(disk_total_gb=960.0, disk_free_gb=36.0, gpu_mem_gb=21.0 if b else 0.6, gpu_mem_total_gb=46.0,
                         gpu_fan_pct=None, cpu_temp=48.0, mem_total_gb=251.0)
            s["level"], s["status"] = status(h, s)
            cards.append(host_card(h, s))
        return {"hosts": cards, "pool": {"up": True, "conversations": sum(1 for c in cards if c.get("jobs_active"))}}

    def history(self, rng: str) -> dict:
        span = RANGES.get(rng, RANGES["6h"])
        bucket = max(self.interval, span // 120)
        end = int(time.time())
        start = end - span
        out = {}
        for h in self.hosts:
            series = {"t": [], **{m: [] for m in METRICS}}
            for b0 in range(start - start % bucket, end, bucket):
                t = b0 + bucket // 2
                v = reading(h, t)
                series["t"].append(t)
                for m in METRICS:
                    series[m].append(round(v[m], 1))
            out[h["name"]] = series
        return {"start": start, "end": end, "bucket": bucket, "hosts": out}
