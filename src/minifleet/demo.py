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

    def router_status(self) -> dict:
        """Made-up router state for the sidebar: a main agent on the controller, helpers on the busy Macs, a short line."""
        now = time.time()
        macs = [h["name"] for h in self.hosts if h["group"] == "macs"]
        reasons = ["pinned", "least-busy", "least-busy", "fresh", "size", "spill", "main-spill"]
        active, backends = [], {}
        for i, n in enumerate(macs):
            if busy(n, now):
                age = (now - self.started) % 70 + 3 * i
                active.append({
                    "id": 100 + i, "state": "running", "role": "sub", "key": f"{i}a{i}b:{7 * i + 11:08x}", "project": "demo",
                    "backend": n, "reason": "pinned" if i % 2 else "least-busy", "est_tokens": 8000 + 3000 * i,
                    "arrival": now - age - 1, "queued_s": 1.0, "run_s": round(age, 1),
                })
        active.append({
            "id": 90, "state": "running", "role": "main", "key": "main0000:00c0ffee", "project": "demo", "backend": "controller",
            "reason": "main", "est_tokens": 61000, "arrival": now - 24, "queued_s": 0.0, "run_s": 24.0,
        })
        waiting = [{"role": "sub", "waited_s": 9.0, "est_tokens": 16000}] if int(now // 40) % 2 else []
        for j, w in enumerate(waiting):
            active.append({
                "id": 120 + j, "state": "waiting", "role": w["role"], "key": f"wait000{j}:0badf00d", "project": "demo", "backend": None,
                "reason": None, "est_tokens": w["est_tokens"], "arrival": now - w["waited_s"], "queued_s": w["waited_s"], "run_s": 0.0,
            })
        recent = []
        for k in range(14):
            r = _r("recent", k // 1)
            role = "main" if k % 4 == 0 else "sub"
            backend = "controller" if role == "main" or reasons[k % 7] in ("fresh", "size", "spill") else macs[k % len(macs)]
            recent.append({
                "id": 80 - k, "ts": now - 22 * (k + 1), "arrival": now - 22 * (k + 1) - 5, "role": role,
                "key": f"{k}x{k}y{k}:{k * 977 + 5:08x}",
                "project": "demo", "state": "done" if k != 9 else "gone", "status": 200 if k != 9 else "cancelled", "backend": backend,
                "reason": "main" if role == "main" else reasons[k % 7], "est_tokens": 5000 + 4000 * k, "tokens": 5200 + 4100 * k,
                "out_tokens": r.randint(40, 1800), "queued_s": round(r.uniform(0, 3) if k % 5 else r.uniform(15, 40), 1),
                "run_s": round(r.uniform(4, 70), 1),
            })
        for h in self.hosts:
            if h["group"] == "macs" or h["name"] == "controller":
                n, big = h["name"], h["name"] == "controller"
                run = [a for a in active if a["backend"] == n and a["state"] == "running"]
                backends[n] = {
                    "kind": "big" if big else "mac", "state": None, "state_since": 0, "foreign": [], "healthy": True, "up": True,
                    "version": SERVER, "models": [MODEL], "inflight": len(run), "main_inflight": sum(a["role"] == "main" for a in run),
                    "sub_inflight": sum(a["role"] == "sub" for a in run), "served": self.served.get(n, 40), "pinned": 2,
                    "context": 262144 if big else 65536, "slots": 4 if big else 1,
                }
        return {"now": now, "up": True, "active": active, "recent": recent, "backends": backends, "waiting": waiting, "conversations": 9,
                "chars_per_token": 3.9,
                "counts": {"main": 21, "pinned": 38, "least-busy": 29, "fresh": 6, "size": 3, "spill": 4, "main-spill": 2,
                                                   "to_big": 28, "to_mac": 75},
                "limits": {"spill_wait_s": 15}, "big": {"sub_cap": 2, "reserve_main": 2}, "shared": None}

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
