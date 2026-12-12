"""The router: one OpenAI-compatible address for every machine that serves your model.

Clients talk to one address. The router decides which machine runs each request and keeps the waiting line itself,
so a Mac (which can do one thing at a time) never gets a second request queued inside its own server.

Lanes
    nodes    the Macs: slow readers, small windows, one request at a time, many of them
    big      optional: one faster machine with several slots and a large window (a GPU box on the controller)
    shared   optional, experimental: a machine that belongs to someone else's jobs and is used only while it is idle

Roles. A client says who is asking by the path it calls:

    /main/v1/chat/completions   the main agent (and the built-in helpers that share its model)
    /sub/v1/chat/completions    subagents. A plain /v1/... path counts as a subagent, so existing clients keep working.

Where a request runs (the first rule that applies; every threshold is in [router.limits]):

  1. main role                           -> the big lane, which keeps reserve_main slots free for it
  2. conversation already on the big lane -> big lane (escalate only: moving back would cost a full re-read)
  3. estimated size over size_tokens      -> big lane (a node's window is too small)
  4. more than fresh_tokens to read       -> big lane (a node reads about ten times slower)
  5. otherwise                            -> the node the conversation is pinned to, or the least busy node
  6. waited spill_wait_s for a node       -> big lane, if a subagent slot is free (at most sub_cap of them)
  7. a small main request that has waited as long as a node needs to read it may use an idle node
Without a big lane, everything runs on the nodes and the rules above that name it simply do not apply.

A conversation is a session header plus a fingerprint of its first user message: coding agents give subagents their
parent's session id, and each helper's first message (its brief) is what tells parallel helpers apart.

GET /router/status (alias /pool/status) shows each machine, the waiting line, the recent requests and a count of every
routing reason. One log line per placement and per finished request goes to <state_dir>/logs/router.log.
"""

from __future__ import annotations

import collections
import hashlib
import http.client
import http.server
import json
import os
import re
import select
import socket
import subprocess
import threading
import time

from minifleet.config import Config

ROLES = ("main", "sub")
SESSION_HEADERS = ("x-session-id", "x-session-affinity", "x-opencode-session")
DEFAULT_LIMITS = {
    "size_tokens": 48000,  # a request estimated above this runs on the big lane
    "fresh_tokens": 15000,  # a subagent request with more than this to read fresh runs on the big lane
    "spill_wait_s": 15,  # a subagent waits this long for a node, then runs on the big lane if a slot is free
    "default_output": 8000,  # output tokens reserved when the request does not say
    "chars_per_token": 3.6,  # starting estimate; learned from the token counts the servers report
    "max_queue_wait_s": 1800,  # give up on a request that has waited this long
    "sticky_ttl_s": 3 * 3600,  # forget a conversation after this many idle seconds
    "main_spill_tokens": 20000,  # a main request up to this size may use an idle node while the big lane is full...
    "main_spill_wait_s": 30,  # ...after waiting this long, or as long as the node needs to read it (node_read_tps)
    "node_read_tps": 150,  # a node's prompt reading speed, for that rule
    "enforce_output_cap": False,  # copy max_completion_tokens into max_tokens (Ollama ignores the former)
}
DEFAULT_BIG = {"name": "big", "port": 11434, "model": "", "slots": 4, "context": 131072, "reserve_main": 2, "sub_cap": 2}
DEFAULT_SHARED = {
    "name": "shared", "port": 11716, "model": "", "slots": 2, "context": 131072, "ssh": "", "key": "", "require_flag": True,
    "cooldown_s": 300, "grace_s": 1, "poll_s": 1, "read_tps": 3000, "max_output": 8000, "first": False,
    "reserve_main": 1, "sub_cap": 1, "status_cmd": "~/llm/gpu_status.sh",
}  # fmt: skip


class RouterConfigError(ValueError):
    """The [router] section has a mistake. The message says which."""


def settings(cfg: Config) -> dict:
    """Everything the router needs, from the controller's config."""
    raw = cfg.router_raw
    limits = {**DEFAULT_LIMITS, **(raw.get("limits") or {})}
    unknown = set(raw.get("limits") or {}) - set(DEFAULT_LIMITS)
    if unknown:
        raise RouterConfigError(f"[router.limits]: unknown setting(s) {', '.join(sorted(unknown))}")
    big = {**DEFAULT_BIG, **raw["big"]} if raw.get("big") else None
    if big and not big["model"]:
        raise RouterConfigError("[router.big] needs a model, the tag its server answers to")
    shared = {**DEFAULT_SHARED, **raw["shared"]} if raw.get("shared") else None
    if shared:
        for field in ("model", "ssh", "key"):
            if not shared[field]:
                raise RouterConfigError(f"[router.shared] needs {field}")
        shared["key"] = os.path.expanduser(shared["key"])
    return {
        "model": raw.get("model", ""),
        "limits": limits,
        "big": big,
        "shared": shared,
        "node_ctx": cfg.context,
        "nodes": [(name, n["local_port"]) for name, n in cfg.nodes.items()],
        "default_node_model": cfg.pool_model,
        "log": os.path.join(cfg.log_dir, "router.log"),
    }


def conversation_key(headers, body: bytes) -> tuple[str, str]:
    """(key, model) for a request. The key is '' when the request carries neither a session nor a user message."""
    session = next((headers.get(h) for h in SESSION_HEADERS if headers.get(h)), "") or ""
    model, first = "", ""
    try:
        req = json.loads(body)
        model = str(req.get("model", ""))
        for m in req.get("messages", []):
            if m.get("role") == "user":
                first = json.dumps(m.get("content"), sort_keys=True)
                break
    except (ValueError, AttributeError, TypeError):
        pass
    if not (session or first):
        return "", model
    return f"{session[-8:]}:{hashlib.sha1(first.encode()).hexdigest()[:8]}", model


class Backend:
    def __init__(self, name, kind, port, model, ctx, slots):
        self.name, self.kind, self.port, self.model, self.ctx, self.slots = name, kind, port, model, ctx, slots
        self.healthy, self.models, self.version = False, [], None
        self.inflight = self.main_inflight = self.sub_inflight = self.served = 0
        self.last_key = None  # the conversation this machine served last: its cache is warm for that one only
        self.state, self.foreign, self.state_since = None, [], 0  # shared lane only: off|unknown|busy|cooldown|free


class Req:
    """One request, from arrival until it has been served."""

    def __init__(self, role, key, chars, out, now, project="", model=""):
        self.role, self.key, self.chars, self.out, self.arrival, self.project, self.model = role, key, chars, out, now, project, model
        self.id, self.finished = 0, False
        self.event = threading.Event()
        self.backend = self.reason = self.error = None
        self.exclude: set[str] = set()  # machines that failed for this request
        self.est_total = self.est_fresh = self.est_low = 0  # est_low: the least it could plausibly be (for "can it fit at all")
        self.measured = False  # est_total rests on a token count the model server reported
        self.placed_at = None
        self.released = False
        self.preempted, self.abort = False, None  # the shared machine's owner needs it: stop this request there


class Fleet:
    """All routing state and decisions. No network in here, so tests can drive it with a fake clock."""

    def __init__(self, st: dict, clock=time.time, logger=None):
        self.st, self.clock, self.logger = st, clock, logger or (lambda *a: None)
        self.lock = threading.RLock()
        node_model = st["default_node_model"]
        self.nodes = [Backend(n, "mac", p, node_model, st["node_ctx"], 1) for n, p in st["nodes"]]
        b = st["big"]
        # Without a big lane this stand-in is never healthy, so every rule that names it quietly does not apply.
        self.big = Backend(b["name"], "big", b["port"], b["model"], b["context"], b["slots"]) if b else Backend("big", "big", 0, "", 0, 0)
        self.big_configured = bool(b)
        self.shared = None
        sh = st["shared"]
        if sh:
            self.shared = Backend(sh["name"], "shared", sh["port"], sh["model"], sh["context"], sh["slots"])
            self.shared.state, self.shared.state_since = "unknown", clock()
        self.last_foreign = clock() - max(0, (sh or {}).get("cooldown_s", 300) - 60)  # at start: usable after 60 s of seeing it clear
        lanes = ([self.big] if self.big_configured else []) + self.nodes + ([self.shared] if self.shared else [])
        self.backends = {x.name: x for x in lanes}
        self.sticky: dict[str, dict] = {}  # conversation key -> {backend, ts, tokens, chars}
        self.waiting: list[Req] = []
        self.cpt = float(st["limits"]["chars_per_token"])  # characters per token, learned from the counts servers report
        self.counts: collections.Counter = collections.Counter()
        self.seq = 0
        self.active: dict[int, Req] = {}  # request id -> Req, while waiting or running
        self.recent: collections.deque = collections.deque(maxlen=300)  # finished requests, for the monitor

    # ------------------------------------------------------------------ records
    def _finish(self, w, state, status=None, tokens=None, out_tokens=None):
        """Write the request's closing record once."""
        if w.finished:
            return
        w.finished = True
        now = self.clock()
        self.active.pop(w.id, None)
        self.recent.append(
            {
                "id": w.id, "ts": now, "arrival": w.arrival, "role": w.role, "key": w.key, "project": w.project, "state": state,
                "status": status, "backend": w.backend.name if w.backend else None, "reason": w.reason,
                "est_tokens": w.est_total, "tokens": tokens, "out_tokens": out_tokens,
                "queued_s": round((w.placed_at or now) - w.arrival, 1),
                "run_s": round(now - w.placed_at, 1) if w.placed_at else 0.0,
            }
        )  # fmt: skip

    # ------------------------------------------------------------------ estimates
    def estimate(self, key, chars):
        st = self.sticky.get(key)
        if st and st["tokens"] and st["chars"]:
            return int(st["tokens"] + max(0, chars - st["chars"]) / self.cpt)
        return int(chars / self.cpt)

    def up(self, b):
        return b.healthy and b.state in (None, "free")

    def serves(self, b, w):
        """Does this machine have the model the client asked for? The router's own model name means "whatever this lane runs"."""
        unified = self.st["model"]
        return (w.model in b.models) or (bool(unified) and w.model in ("", unified) and b.model in b.models)

    def target_model(self, b, w):
        return w.model if w.model in b.models else b.model

    def pinned_count(self, b):
        return sum(1 for v in self.sticky.values() if v["backend"] == b.name)

    def fresh(self, w, pinned):
        """Tokens the chosen machine would have to read for this request. A node keeps the cache of only the conversation
        it served last, so a conversation that comes back after another one has to read it all again."""
        st = self.sticky.get(w.key)
        if pinned is not None and pinned.kind == "mac" and st and st["tokens"] and pinned.last_key == w.key:
            return max(0, w.est_total - st["tokens"])
        return w.est_total

    # ------------------------------------------------------------------ capacity
    def admit(self, b, role):
        if not b.healthy:
            return False
        if b.kind == "mac":
            return b.inflight == 0
        if b.inflight >= b.slots:
            return False
        if role == "main":
            return True
        lane = self.st["big"] if b.kind == "big" else self.st["shared"]
        held = max(0, lane["reserve_main"] - b.main_inflight)  # slots still kept free for the main agent
        return b.sub_inflight < lane["sub_cap"] and b.inflight + held < b.slots

    def shared_need(self, w):
        """How long a request should have waited for the big lane before the shared machine is worth it: its re-read there."""
        read_s = w.est_total / self.st["shared"]["read_tps"]
        return 0 if read_s <= 2 else max(5, read_s)

    # ------------------------------------------------------------------ decision
    def decide(self, w):
        """None = keep waiting, ('ok', backend, reason), or ('reject', message)."""
        lim, now, big = self.st["limits"], self.clock(), self.big
        waited = now - w.arrival

        def usable(b):
            return self.up(b) and self.serves(b, w) and b.name not in w.exclude

        nodes = [b for b in self.nodes if usable(b)]

        def fits(b):
            return w.est_total + w.out <= b.ctx

        node_fits = [b for b in nodes if fits(b)]
        # The big lane is the largest. A guess from characters must never refuse a conversation that may well fit it, so only a
        # size the model server really reported (or a guess too big even at 5 characters per token) can rule it out.
        big_ok = usable(big) and (fits(big) or (not w.measured and w.est_low + w.out <= big.ctx))
        sh = self.shared
        sh_ok = sh is not None and usable(sh) and fits(sh)
        pin = self.sticky.get(w.key)
        pinned = self.backends.get(pin["backend"]) if pin else None
        if pinned is not None and not usable(pinned):
            pinned = None
        w.est_fresh = self.fresh(w, pinned)

        want = None
        if w.role == "main":
            want = "main"
        elif pinned is big:
            want = "escalated"
        elif w.est_total > lim["size_tokens"] or (nodes and not node_fits):
            want = "size"
        elif w.est_fresh > lim["fresh_tokens"]:
            want = "fresh"
        elif not nodes:
            want = "nodes-down"
        if want:
            if sh_ok and pinned is sh and self.admit(sh, w.role):
                return ("ok", sh, "shared")  # a conversation that moved there stays while the lane is free
            if sh_ok and self.st["shared"]["first"] and self.admit(sh, w.role):
                return ("ok", sh, "shared")  # first choice while it is free
            if big_ok:
                if self.admit(big, w.role):
                    return ("ok", big, want)
                if sh_ok and self.admit(sh, w.role) and waited >= self.shared_need(w):
                    return ("ok", sh, "shared")  # the big lane is full and the shared machine is idle
                alt = self.main_spill(w, node_fits, waited) if w.role == "main" else None
                return ("ok", alt, "main-spill") if alt else None
            if sh_ok and self.admit(sh, w.role):
                return ("ok", sh, "shared")
            if not node_fits:
                return (
                    "reject",
                    f"no machine can take a request of about {w.est_total} tokens right now "
                    f"(big lane {'down' if not usable(big) else 'too small'}, nodes {'down' if not nodes else 'too small'})",
                )
            want = "fallback"  # the big lane can't, but a node can

        free = [b for b in node_fits if self.admit(b, w.role)]
        can_spill = waited >= lim["spill_wait_s"] and big_ok and self.admit(big, "sub")
        shared_spill = waited >= lim["spill_wait_s"] and sh_ok and self.admit(sh, "sub")
        spill = ("ok", big, "spill") if can_spill else (("ok", sh, "shared") if shared_spill else None)
        if sh_ok and pinned is sh and self.admit(sh, w.role):
            return ("ok", sh, "shared")
        if pinned is not None and pinned.kind == "mac" and pinned in node_fits:
            if self.admit(pinned, w.role):
                return ("ok", pinned, "fallback" if want else "pinned")
            return spill
        if free:
            return ("ok", min(free, key=lambda b: (self.pinned_count(b), b.served)), want or "least-busy")
        return spill

    def main_spill(self, w, node_fits, waited):
        """A small main request may use an idle node while the big lane is full. It must have waited at least as long as the
        node needs to read what it does not already hold (so a move never costs more than twice the wait), and at least
        main_spill_wait_s unless that read is a few seconds."""
        lim = self.st["limits"]
        if w.est_total > lim["main_spill_tokens"]:
            return None
        st = self.sticky.get(w.key)

        def fresh_on(b):
            warm = st and st["backend"] == b.name and st["tokens"] and b.last_key == w.key
            return max(0, w.est_total - st["tokens"]) if warm else w.est_total

        free = [b for b in node_fits if self.admit(b, "main")]
        if not free:
            return None
        best = min(free, key=fresh_on)
        read_s = fresh_on(best) / lim["node_read_tps"]
        need = 0 if read_s <= 5 else max(lim["main_spill_wait_s"], read_s)
        return best if waited >= need else None

    def dispatch(self):
        """Place every waiting request that can be placed now. Main before subagents, then oldest first."""
        with self.lock:
            for w in sorted(self.waiting, key=lambda r: (ROLES.index(r.role), r.arrival)):
                res = self.decide(w)
                if res is None:
                    continue
                self.waiting.remove(w)
                if res[0] == "reject":
                    w.error = res[1]
                    self.counts["reject"] += 1
                    self.logger("REJECT", w.key or "-", w.role, res[1])
                    self._finish(w, "rejected", status=503)
                else:
                    self._reserve(w, res[1], res[2])
                w.event.set()

    def _reserve(self, w, b, reason):
        now = self.clock()
        b.inflight += 1
        if b.kind in ("big", "shared"):
            if w.role == "main":
                b.main_inflight += 1
            else:
                b.sub_inflight += 1
        w.backend, w.reason, w.placed_at = b, reason, now
        if w.key:
            old = self.sticky.get(w.key)
            keep = old and old["backend"] == b.name
            self.sticky[w.key] = {
                "backend": b.name,
                "ts": now,
                "tokens": old["tokens"] if keep else 0,
                "chars": old["chars"] if keep else 0,
            }
        self.counts[reason] += 1
        self.counts[f"to_{b.kind}"] += 1
        self.logger(
            "ROUTE", w.key or "-", w.role, b.name, reason, f"est={w.est_total}", f"fresh={w.est_fresh}", f"queued={now - w.arrival:.1f}s"
        )

    # ------------------------------------------------------------------ lifecycle
    def enqueue(self, w):
        with self.lock:
            self.seq += 1
            w.id = self.seq
            w.est_total = self.estimate(w.key, w.chars)
            st = self.sticky.get(w.key)
            w.measured = bool(st and st["tokens"] and st["chars"])
            w.est_low = w.est_total if w.measured else int(w.chars / max(self.cpt, 5.0))  # tool-heavy text runs to about 5 chars/token
            self.active[w.id] = w
            self.waiting.append(w)
            self.dispatch()

    def release(self, w, tokens=None, ok=True, status=None, final=True, out_tokens=None):
        """Call exactly once after a placed request has finished (or failed)."""
        with self.lock:
            if w.released or w.backend is None:
                return
            w.released = True
            b = w.backend
            b.inflight -= 1
            if b.kind in ("big", "shared"):
                if w.role == "main":
                    b.main_inflight -= 1
                else:
                    b.sub_inflight -= 1
            if ok:
                b.served += 1
                b.last_key = w.key
                st = self.sticky.get(w.key)
                if tokens and st:
                    st["tokens"], st["chars"], st["ts"] = tokens, w.chars, self.clock()
            if tokens and w.chars > 2000:
                self.cpt = 0.8 * self.cpt + 0.2 * min(6.0, max(1.5, w.chars / tokens))
            if final:
                self._finish(w, "done" if ok else "failed", status=status, tokens=tokens, out_tokens=out_tokens)
            self.dispatch()

    def retry(self, w, failed, mark_down=True):
        """The machine could not be reached (or its owner needs it): give the slot back and queue the request elsewhere."""
        with self.lock:
            if mark_down:
                failed.healthy = False
            self.release(w, ok=False, final=False)
            w.exclude.add(failed.name)
            w.released, w.backend, w.reason, w.placed_at = False, None, None, None
            w.preempted, w.abort = False, None
            w.event.clear()
            self.counts["failover"] += 1
            self.waiting.append(w)
            self.dispatch()

    def set_state(self, b, state, foreign=()):
        """Record the shared machine's availability. Returns the previous state."""
        with self.lock:
            old = b.state
            b.foreign = list(foreign)
            if state != old:
                b.state, b.state_since = state, self.clock()
                self.logger("STATE", b.name, f"{old} -> {state}", "; ".join(foreign)[:120])
            return old

    def preempt(self, b):
        """The shared machine is needed by someone else: stop everything we are running there."""
        with self.lock:
            victims = [w for w in self.active.values() if w.backend is b and not w.released and w.placed_at is not None]
            for w in victims:
                w.preempted = True
                self.counts["preempted"] += 1
                self.logger("PREEMPT", w.key or "-", w.role, b.name, f"ran={self.clock() - w.placed_at:.1f}s")
        for w in victims:
            if w.abort:
                try:
                    w.abort()
                except Exception:
                    pass
        return len(victims)

    def cancel(self, w):
        with self.lock:
            if w in self.waiting:
                self.waiting.remove(w)
            self.release(w, ok=False, status="cancelled")
            self._finish(w, "gone")  # no-op if release() already closed it

    def expire(self):
        with self.lock:
            now = self.clock()
            ttl = self.st["limits"]["sticky_ttl_s"]
            for k in [k for k, v in self.sticky.items() if now - v["ts"] > ttl]:
                del self.sticky[k]

    def status(self, recent=60):
        with self.lock:
            now = self.clock()
            active = []
            for w in sorted(self.active.values(), key=lambda r: r.arrival):
                running = w.backend is not None and w.placed_at is not None
                active.append(
                    {
                        "id": w.id, "state": "running" if running else "waiting", "role": w.role, "key": w.key, "project": w.project,
                        "backend": w.backend.name if running else None, "reason": w.reason, "est_tokens": w.est_total,
                        "arrival": w.arrival, "queued_s": round((w.placed_at if running else now) - w.arrival, 1),
                        "run_s": round(now - w.placed_at, 1) if running else 0.0,
                    }
                )  # fmt: skip
            backends = {}
            for n, b in self.backends.items():
                backends[n] = {
                    "kind": b.kind, "state": b.state, "state_since": b.state_since, "foreign": b.foreign, "healthy": b.healthy,
                    "up": self.up(b) and bool(b.models), "version": b.version, "models": b.models, "inflight": b.inflight,
                    "main_inflight": b.main_inflight, "sub_inflight": b.sub_inflight, "served": b.served,
                    "pinned": self.pinned_count(b), "context": b.ctx, "slots": b.slots,
                }  # fmt: skip
            return {
                "now": now, "active": active, "recent": list(self.recent)[::-1][:recent], "backends": backends,
                "waiting": [{"role": w.role, "waited_s": round(now - w.arrival, 1), "est_tokens": w.est_total} for w in self.waiting],
                "conversations": len(self.sticky), "chars_per_token": round(self.cpt, 2), "counts": dict(self.counts),
                "limits": self.st["limits"], "big": self.st["big"], "shared": self.st["shared"],
            }  # fmt: skip


# ---------------------------------------------------------------------- HTTP side
def parse_path(path):
    """'/main/v1/chat/completions' -> ('main', '/v1/chat/completions'); an unprefixed path has no role."""
    for role in ROLES:
        if path.startswith(f"/{role}/"):
            return role, path[len(role) + 1 :]
    return None, path


def client_gone(sock):
    try:
        readable, _, _ = select.select([sock], [], [], 0)
        return bool(readable) and sock.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


def make_handler(fleet: Fleet, st: dict, log):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def send_json(self, code, obj, extra=None):
            data = json.dumps(obj, indent=1).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/router/status", "/pool/status"):
                m = re.search(r"recent=(\d+)", self.path)
                return self.send_json(200, fleet.status(recent=min(300, int(m.group(1))) if m else 60))
            _, fwd = parse_path(path)
            if fwd.startswith("/v1/models"):
                with fleet.lock:
                    names = {m for b in fleet.backends.values() if fleet.up(b) for m in b.models}
                if st["model"]:
                    names.add(st["model"])
                return self.send_json(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in sorted(names)]})
            self.send_json(404, {"error": "not found"})

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            role, fwd = parse_path(self.path.split("?")[0])
            if not fwd.startswith("/v1/"):
                return self.send_json(404, {"error": {"message": "the router serves /v1/... , optionally under /main or /sub"}})
            hdr_role = self.headers.get("x-router-role")
            role = role or (hdr_role if hdr_role in ROLES else "sub")
            try:
                req = json.loads(body)
                if not isinstance(req, dict):
                    raise ValueError
            except ValueError:
                return self.send_json(400, {"error": {"message": "request body is not a JSON object"}})
            key, model = conversation_key(self.headers, body)
            out = req.get("max_completion_tokens") or req.get("max_tokens") or st["limits"]["default_output"]
            project = (self.headers.get("x-opencode-project") or "")[:6]
            w = Req(role, key, len(body), int(out), fleet.clock(), project, model)
            fleet.enqueue(w)
            try:
                self.serve(w, req, key, fwd)
            except Exception as e:  # never leave a slot reserved for a request that crashed
                fleet.cancel(w)
                log("ERROR", key or "-", role, type(e).__name__, e)
                raise

        def serve(self, w, req, key, fwd):
            max_wait = st["limits"]["max_queue_wait_s"]
            while not w.event.wait(1.0):
                if client_gone(self.connection):
                    fleet.cancel(w)
                    log("GONE", key or "-", w.role, f"waited={fleet.clock() - w.arrival:.0f}s")
                    return
                if fleet.clock() - w.arrival > max_wait:
                    fleet.cancel(w)
                    log("TIMEOUT", key or "-", w.role)
                    return self.send_json(503, {"error": {"message": f"the router's waiting line is full: waited {max_wait} s"}})
            if w.error:
                return self.send_json(503, {"error": {"message": w.error}})
            self.forward(w, req, key, fwd)

        def forward(self, w, req, key, fwd):
            def shut(c):
                try:
                    c.sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass

            while True:
                b = w.backend
                out_req = dict(req, model=fleet.target_model(b, w))
                if st["limits"]["enforce_output_cap"] and not req.get("max_tokens") and req.get("max_completion_tokens"):
                    out_req["max_tokens"] = req["max_completion_tokens"]  # Ollama ignores max_completion_tokens
                if b.kind == "shared":  # someone else's machine: no answer may run long there
                    wanted = out_req.get("max_tokens") or req.get("max_completion_tokens") or st["limits"]["default_output"]
                    out_req["max_tokens"] = min(int(wanted), st["shared"]["max_output"])
                payload = json.dumps(out_req).encode()
                t0 = time.time()
                conn, resp, first, failed = None, None, b"", None
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", b.port, timeout=900)
                    w.abort = lambda c=conn: shut(c)
                    if w.preempted:
                        raise OSError("preempted before the request was sent")
                    conn.request("POST", fwd, payload, {"Content-Type": "application/json", "Content-Length": str(len(payload))})
                    resp = conn.getresponse()
                    if resp.status == 200:
                        # Read the first bytes of the answer before telling the client anything: a request that is cut off
                        # until then can move to another machine and the client never notices.
                        first = resp.read1(65536)
                except (OSError, http.client.HTTPException) as e:
                    failed = type(e).__name__
                if failed or w.preempted:
                    log("PREEMPT-RETRY" if w.preempted else "FAILOVER", key or "-", w.role, b.name, failed or "owner needs the machine")
                    if conn:
                        conn.close()
                    fleet.retry(w, b, mark_down=not w.preempted)
                    while not w.event.wait(1.0):
                        if client_gone(self.connection):
                            fleet.cancel(w)
                            return
                    if w.error:
                        return self.send_json(503, {"error": {"message": w.error}})
                    continue
                break
            sent, tail, status, closed = 0, b"", resp.status, []

            def close_books(code):
                """Release the machine and record the token counts. Runs once, before the client sees the end of the stream,
                so a request that follows straight after finds the books up to date."""
                if closed:
                    return
                closed.append(1)
                found = re.findall(rb'"prompt_tokens"\s*:\s*(\d+)', tail)
                wrote = re.findall(rb'"completion_tokens"\s*:\s*(\d+)', tail)
                tokens = int(found[-1]) if found else None
                fleet.release(w, tokens=tokens, ok=(code == 200), status=code, out_tokens=int(wrote[-1]) if wrote else None)
                log(
                    "REQ",
                    key or "-",
                    w.role,
                    b.name,
                    w.reason,
                    code,
                    f"{time.time() - t0:.1f}s",
                    f"{sent}B",
                    f"tokens={tokens}",
                    f"est={w.est_total}",
                )

            try:
                self.send_response(resp.status)
                for h, v in resp.getheaders():
                    if h.lower() in ("content-type", "cache-control"):
                        self.send_header(h, v)
                self.send_header("X-Router-Backend", b.name)
                self.send_header("X-Pool-Backend", b.name)
                self.send_header("X-Router-Reason", w.reason)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                chunk = first or resp.read1(65536)
                while chunk:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                    sent += len(chunk)
                    tail = (tail + chunk)[-4096:]
                    chunk = resp.read1(65536)
                if w.preempted:
                    status = "preempted"
                close_books(status)
                if not w.preempted:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                status = "preempted" if w.preempted else "client-gone"
            except http.client.HTTPException:  # the machine's stream ended early (cut by us, or it died)
                status = "preempted" if w.preempted else "backend-cut"
            finally:
                conn.close()  # closing also tells the model server to stop writing
                close_books(status)
                if w.preempted:  # an answer cut off half way must look cut off, not finished
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

    return Handler


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


# ---------------------------------------------------------------------- health, the shared lane's guard, startup
def check(fleet: Fleet, b: Backend) -> bool:
    """Ask a machine for its version and models. Returns True if anything changed."""
    models, ok, ver = [], False, None
    try:
        c = http.client.HTTPConnection("127.0.0.1", b.port, timeout=3)
        c.request("GET", "/api/version")
        r = c.getresponse()
        ok, ver = r.status == 200, json.loads(r.read()).get("version")
        c.request("GET", "/api/tags")
        models = sorted(m["name"] for m in json.loads(c.getresponse().read()).get("models", []))
        c.close()
    except Exception:
        ok, ver = False, None
    with fleet.lock:
        changed = b.healthy != ok or b.models != models
        b.healthy, b.version, b.models = ok, ver, models
    return changed


def make_ssh_poll(st: dict):
    """One ssh call to the shared machine: is the owner's switch on, and does any process other than ours hold the GPU?"""
    c = st["shared"]
    cmd = [
        "ssh", "-i", c["key"], "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
        "-o", "ControlMaster=auto", "-o", "ControlPath=/tmp/minifleet-router-%C", "-o", "ControlPersist=120", c["ssh"], c["status_cmd"],
    ]  # fmt: skip

    def poll():
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip()[:100] or f"ssh exit {r.returncode}")
        out = {"flag": None, "util": None, "free_mb": None, "foreign": []}
        for line in r.stdout.splitlines():
            k, _, v = line.partition("=")
            if k == "flag":
                out["flag"] = v.strip() == "1"
            elif k == "gpu":
                util, _, free = v.partition(",")
                out["util"], out["free_mb"] = int(util), int(free)
            elif k == "foreign":
                out["foreign"].append(v.strip())
        if out["flag"] is None or out["util"] is None:
            raise RuntimeError("unexpected answer from the shared machine: " + r.stdout[:80])
        return out

    return poll


def guard_step(fleet: Fleet, poll, fails: list, after=None, unload=None):
    """One look at the shared machine. 'free' needs: the owner's switch on, no foreign GPU process now, and none for cooldown_s."""
    b, c = fleet.shared, fleet.st["shared"]
    now = fleet.clock()
    try:
        s = poll()
        fails[0] = 0
        if s["foreign"]:
            fleet.last_foreign, state = now, "busy"
        elif c["require_flag"] and not s["flag"]:
            state = "off"
        elif now - fleet.last_foreign < c["cooldown_s"]:
            state = "cooldown"
        else:
            state = "free"
        foreign = s["foreign"]
    except Exception as e:
        fails[0] += 1
        if fails[0] < 3:
            return b.state
        state, foreign = "unknown", [f"cannot read the shared machine: {e}"]
    old = fleet.set_state(b, state, foreign)
    if old == "free" and state != "free":

        def act():
            if b.state != "free":
                fleet.preempt(b)
                if unload:
                    unload()

        (after or (lambda secs, fn: threading.Timer(secs, fn).start()))(c["grace_s"], act)
    fleet.dispatch()
    return state


def start_background(fleet: Fleet, log, interval: float = 5):
    def health():
        while True:
            changed = False
            for b in list(fleet.backends.values()):
                if check(fleet, b):
                    changed = True
                    log("health", b.name, "up" if b.healthy else "DOWN", "models:", ",".join(b.models) or "none")
            if changed:
                fleet.dispatch()
            fleet.expire()
            time.sleep(interval)

    def tick():  # the spill wait is a timer, so look at the line every second
        while True:
            time.sleep(1)
            fleet.dispatch()

    def guard():
        poll, fails = make_ssh_poll(fleet.st), [0]
        port, model = fleet.shared.port, fleet.shared.model

        def unload():  # free the shared machine's GPU memory for its owner
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/api/generate", json.dumps({"model": model, "keep_alive": 0}), {"Content-Type": "application/json"})
                c.getresponse().read()
                c.close()
            except Exception:
                pass

        while True:
            guard_step(fleet, poll, fails, unload=unload)
            time.sleep(fleet.st["shared"]["poll_s"])

    threads = [health, tick] + ([guard] if fleet.shared and fleet.st["shared"].get("guard", True) else [])
    for fn in threads:
        threading.Thread(target=fn, daemon=True).start()


def serve(cfg: Config) -> None:
    st = settings(cfg)
    os.makedirs(os.path.dirname(st["log"]), exist_ok=True)
    lock = threading.Lock()

    def log(*parts):
        with lock, open(st["log"], "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(p) for p in parts) + "\n")

    fleet = Fleet(st, logger=log)
    for b in fleet.backends.values():
        check(fleet, b)
    start_background(fleet, log)
    log("start", f"listening on {cfg.pool_host}:{cfg.pool_port}", "limits:", json.dumps(st["limits"]),
        "machines:", ",".join(f"{n}:{b.port}" for n, b in fleet.backends.items()))  # fmt: skip
    print(f"minifleet router on http://{cfg.pool_host}:{cfg.pool_port}/v1 for {len(fleet.backends)} machine(s)", flush=True)
    Server((cfg.pool_host, cfg.pool_port), make_handler(fleet, st, log)).serve_forever()
