"""The router: one OpenAI-compatible address for every node.

Each node's model server is reached through its SSH tunnel on the controller (127.0.0.1:<local_port>).

- Sticky: a conversation stays on the node that served its first request, so that node keeps the conversation
  in its prompt cache. A Mac mini reads a prompt at a few hundred tokens/s, so re-reading a long context on
  another node costs minutes.
- The conversation key is the session header the client sends (x-session-id and friends) plus a fingerprint of
  the conversation's first user message. Coding agents such as opencode give subagents their parent's session ID,
  so the header alone would pin every helper of one task to one node. Each helper's first message (its brief)
  differs, and stays the same on every turn of that helper's conversation.
- Least busy: a new conversation goes to the node with the fewest requests in progress, then the fewest pinned
  conversations, then the fewest served.
- Model-aware: only nodes that have the requested model are used.
- Failover: if a node can't be reached before any reply was sent, the request is retried on another one.

GET /pool/status shows the nodes, requests in progress and pinned conversations.
"""

from __future__ import annotations

import hashlib
import http.client
import http.server
import json
import os
import threading
import time

SESSION_HEADERS = ("x-session-id", "x-session-affinity", "x-opencode-session")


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


class Pool:
    def __init__(self, backends: dict[str, int], backend_host: str = "127.0.0.1", ttl: float = 3 * 3600,
                 log_path: str | None = None, timeout: float = 900):
        self.backends = {n: {"port": p, "healthy": False, "version": None, "models": [], "inflight": 0, "served": 0}
                         for n, p in backends.items()}
        self.backend_host, self.ttl, self.log_path, self.timeout = backend_host, ttl, log_path, timeout
        self.sticky: dict[str, list] = {}  # conversation key -> [backend, last used]
        self.lock = threading.Lock()
        if log_path:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)

    def log(self, *parts) -> None:
        if self.log_path:
            with open(self.log_path, "a") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(p) for p in parts) + "\n")

    # ------------------------------------------------------------------ health
    def check(self, name: str) -> None:
        b = self.backends[name]
        models, ok, ver = [], False, None
        try:
            c = http.client.HTTPConnection(self.backend_host, b["port"], timeout=3)
            c.request("GET", "/api/version")
            r = c.getresponse()
            ok, ver = r.status == 200, json.loads(r.read()).get("version")
            c.request("GET", "/api/tags")  # which models this node can serve right now
            models = sorted(m["name"] for m in json.loads(c.getresponse().read()).get("models", []))
            c.close()
        except Exception:
            ok, ver = False, None
        with self.lock:
            if b["healthy"] != ok or b["models"] != models:
                self.log("health", name, "up" if ok else "DOWN", "models:", ",".join(models) or "none")
            b["healthy"], b["version"], b["models"] = ok, ver, models

    def check_all(self) -> None:
        for n in self.backends:
            self.check(n)
        now = time.time()
        with self.lock:
            for k in [k for k, (_, t) in self.sticky.items() if now - t > self.ttl]:
                del self.sticky[k]

    def health_loop(self, every: float = 5) -> None:
        while True:
            self.check_all()
            time.sleep(every)

    # ------------------------------------------------------------------ choosing a node
    def _usable(self, name: str, model: str) -> bool:
        b = self.backends[name]
        return b["healthy"] and (not model or model in b["models"])

    def _pinned_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for n, _ in self.sticky.values():
            counts[n] = counts.get(n, 0) + 1
        return counts

    def choose(self, key: str, exclude: list[str], model: str) -> tuple[str | None, str]:
        with self.lock:
            if key in self.sticky:
                name = self.sticky[key][0]
                if self._usable(name, model) and name not in exclude:
                    self.sticky[key][1] = time.time()
                    self.backends[name]["inflight"] += 1
                    return name, "pinned"
            cands = [n for n in self.backends if self._usable(n, model) and n not in exclude]
            if not cands:
                return None, "none"
            pinned = self._pinned_counts()
            b = self.backends
            name = min(cands, key=lambda n: (b[n]["inflight"], pinned.get(n, 0), b[n]["served"]))
            if key:
                self.sticky[key] = [name, time.time()]
            b[name]["inflight"] += 1
            return name, "new"

    def release(self, name: str) -> None:
        with self.lock:
            self.backends[name]["inflight"] -= 1
            self.backends[name]["served"] += 1

    def status(self) -> dict:
        with self.lock:
            pinned = self._pinned_counts()
            return {"backends": {n: dict(b, pinned=pinned.get(n, 0)) for n, b in self.backends.items()},
                    "conversations": len(self.sticky)}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Server

    def log_message(self, *a):
        pass

    def send_json(self, code: int, obj) -> None:
        data = json.dumps(obj, indent=1).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        pool = self.server.pool
        if self.path.startswith("/pool/status"):
            return self.send_json(200, pool.status())
        if self.path.startswith("/v1/models"):
            for b in list(pool.backends.values()):
                if b["healthy"]:
                    try:
                        c = http.client.HTTPConnection(pool.backend_host, b["port"], timeout=5)
                        c.request("GET", "/v1/models")
                        r = c.getresponse()
                        return self.send_json(r.status, json.loads(r.read()))
                    except (OSError, ValueError):
                        continue
            return self.send_json(503, {"error": {"message": "no healthy node"}})
        self.send_json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        pool = self.server.pool
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        key, model = conversation_key(self.headers, body)
        tried: list[str] = []
        t0 = time.time()
        while True:
            name, how = pool.choose(key, tried, model)
            if not name:
                pool.log("REJECT", key or "-", self.path, model, "no healthy node with this model", "tried:", ",".join(tried) or "-")
                return self.send_json(503, {"error": {"message": f"no healthy node in the pool has {model or 'a model'} loaded"}})
            port = pool.backends[name]["port"]
            try:
                conn = http.client.HTTPConnection(pool.backend_host, port, timeout=pool.timeout)
                conn.request("POST", self.path, body, {"Content-Type": self.headers.get("Content-Type", "application/json"),
                                                       "Content-Length": str(len(body))})
                resp = conn.getresponse()
            except OSError as e:
                pool.release(name)
                with pool.lock:
                    pool.backends[name]["healthy"] = False
                pool.log("FAILOVER", key or "-", name, type(e).__name__)
                tried.append(name)
                continue
            sent = 0
            released = False
            try:
                self.send_response(resp.status)
                for h, v in resp.getheaders():
                    if h.lower() in ("content-type", "cache-control"):
                        self.send_header(h, v)
                self.send_header("X-Pool-Backend", name)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                while chunk := resp.read1(65536):
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                    sent += len(chunk)
                # Give the node back before the client sees the end of the reply. Released afterwards, a request that
                # follows at once can still find the node "busy" and queue behind a request that has finished.
                pool.release(name)
                released = True
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError as e:  # the client went away, or the node stopped mid-reply
                pool.log("BROKEN", key or "-", name, type(e).__name__)
                self.close_connection = True
            finally:
                if not released:
                    pool.release(name)
                conn.close()
                pool.log("REQ", key or "-", name, how, resp.status, f"{time.time() - t0:.1f}s", f"{sent}B")
            return


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, pool: Pool):
        self.pool = pool
        super().__init__(addr, Handler)


def serve(cfg) -> None:
    pool = Pool({n: v["local_port"] for n, v in cfg.nodes.items()}, log_path=os.path.join(cfg.log_dir, "pool.log"))
    pool.check_all()
    threading.Thread(target=pool.health_loop, daemon=True).start()
    pool.log("start", f"listening on {cfg.pool_host}:{cfg.pool_port}",
             "backends:", ",".join(f"{n}:{b['port']}" for n, b in pool.backends.items()))
    print(f"minifleet pool on http://{cfg.pool_host}:{cfg.pool_port}/v1 for {len(pool.backends)} node(s)", flush=True)
    Server((cfg.pool_host, cfg.pool_port), pool).serve_forever()
