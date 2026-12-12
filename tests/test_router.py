"""Routing rules with a fake clock, then real HTTP through the router to stub servers (nothing beyond 127.0.0.1)."""

import http.client
import http.server
import json
import os
import threading
import time

import pytest

from minifleet import router as R
from minifleet.config import Config

BIG_TAG, MAC_TAG = "big-model:1", "mac-model:1"
SHARED = {
    "name": "shared", "port": 3, "model": BIG_TAG, "slots": 4, "context": 131072, "ssh": "x", "key": "x", "require_flag": True,
    "cooldown_s": 300, "grace_s": 5, "poll_s": 2, "read_tps": 6000, "max_output": 8000, "first": False, "reserve_main": 2,
    "sub_cap": 2, "status_cmd": "x", "guard": False,
}  # fmt: skip


def make_st(n_nodes=5, big_port=1, node_ports=None, shared=None, big=True, model="qwen4", **limits):
    ports = node_ports or [100 + i for i in range(n_nodes)]
    return {
        "model": model,
        "limits": {**R.DEFAULT_LIMITS, "max_queue_wait_s": 30, **limits},
        "shared": shared,
        "node_ctx": 65536,
        "default_node_model": MAC_TAG,
        "log": os.devnull,
        "big": {**R.DEFAULT_BIG, "name": "big", "port": big_port, "model": BIG_TAG, "slots": 4, "context": 262144} if big else None,
        "nodes": [(f"m{i + 1}", p) for i, p in enumerate(ports)],
    }


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make_fleet(**kw):
    clk = Clock()
    f = R.Fleet(make_st(**kw), clock=clk)
    for b in f.backends.values():
        b.healthy, b.models = True, [b.model]
    if f.shared:
        f.shared.state = "free"
    return f, clk


def req(f, role="sub", key="k1", tokens=1000, out=8000, model="qwen4"):
    w = R.Req(role, key, int(tokens * f.cpt), out, f.clock(), "proj", model)
    f.enqueue(w)
    return w


def fill_big(f, n=4):
    return [req(f, "main", key=f"busy{n_}", tokens=500) for n_ in range(n)]


# ------------------------------------------------------------------------------------------------ conversation key
def chat(first_user_message, turn=0):
    msgs = [{"role": "system", "content": "you are a helper"}, {"role": "user", "content": first_user_message}]
    msgs += [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "go on"}] * turn
    return {"model": "qwen4", "messages": msgs, "stream": True}


def test_key_uses_session_and_first_user_message():
    h = {"x-session-id": "ses_parent_1234abcd"}
    k1, model = R.conversation_key(h, json.dumps(chat("write tests for a.py")).encode())
    k2, _ = R.conversation_key(h, json.dumps(chat("write tests for b.py")).encode())
    k1_later, _ = R.conversation_key(h, json.dumps(chat("write tests for a.py", turn=3)).encode())
    assert model == "qwen4"
    assert k1 != k2  # two helpers of one parent session are told apart by their briefs
    assert k1 == k1_later  # and each helper's key stays the same on later turns
    assert k1.startswith("1234abcd:")


def test_key_is_empty_without_session_or_messages():
    assert R.conversation_key({}, b"not json") == ("", "")


# ------------------------------------------------------------------------------------------------ the rules
def test_main_goes_to_the_big_lane():
    f, _ = make_fleet()
    w = req(f, "main")
    assert (w.backend.name, w.reason) == ("big", "main")


def test_small_helper_goes_to_a_node_and_helpers_spread():
    f, _ = make_fleet()
    a, b = req(f, key="a"), req(f, key="b")
    assert (a.backend.kind, a.reason) == ("mac", "least-busy")
    assert b.backend.kind == "mac"
    assert a.backend != b.backend


def test_a_node_takes_one_request_at_a_time():
    f, _ = make_fleet(n_nodes=2)
    ws = [req(f, key=f"c{i}") for i in range(3)]
    assert sum(1 for w in ws if w.backend) == 2
    assert len(f.waiting) == 1
    f.release(next(w for w in ws if w.backend))
    assert len(f.waiting) == 0


def test_big_prompt_goes_to_the_big_lane():
    f, _ = make_fleet()
    w = req(f, tokens=50000)
    assert (w.backend.name, w.reason) == ("big", "size")


def test_too_much_fresh_reading_goes_to_the_big_lane():
    f, _ = make_fleet()
    w = req(f, tokens=20000)
    assert (w.backend.name, w.reason) == ("big", "fresh")


def test_warm_conversation_with_a_small_delta_stays_on_its_node():
    f, _ = make_fleet()
    a = req(f, key="y", tokens=14000)
    node = a.backend
    f.release(a, tokens=14000)
    b = req(f, key="y", tokens=16000)  # 16k in total but only 2k new, and the node still holds the cache
    assert (b.backend, b.reason) == (node, "pinned")
    assert b.est_fresh == 2000


def test_cold_cache_after_another_conversation_sends_a_big_read_to_the_big_lane():
    f, _ = make_fleet(n_nodes=1)
    for key in ("s", "t"):  # two small conversations take turns on the one node, so its cache is the last one's
        w = req(f, key=key, tokens=5000)
        f.release(w, tokens=5000)
    u = req(f, key="s", tokens=17000)  # s is back: cold, and 17k to read again
    assert (u.backend.name, u.reason) == ("big", "fresh")


def test_escalate_only():
    f, _ = make_fleet()
    a = req(f, key="e", tokens=50000)
    f.release(a, tokens=50000)
    b = req(f, key="e", tokens=1000)
    assert (b.backend.name, b.reason) == ("big", "escalated")


def test_helper_spills_to_the_big_lane_after_the_wait_not_before():
    f, clk = make_fleet(n_nodes=1)
    a = req(f, key="a", tokens=3000)
    f.release(a, tokens=3000)  # a is pinned to the one node
    assert req(f, key="b", tokens=3000).backend.kind == "mac"  # b occupies it
    c = req(f, key="a", tokens=3500)
    assert c.backend is None
    clk.t += 14
    f.dispatch()
    assert c.backend is None
    clk.t += 2
    f.dispatch()
    assert (c.backend.name, c.reason) == ("big", "spill")


def test_helpers_hold_at_most_sub_cap_slots_of_the_big_lane():
    f, _ = make_fleet(n_nodes=0)
    ws = [req(f, key=f"s{i}", tokens=1000) for i in range(4)]  # no nodes: every job wants the big lane
    assert sum(1 for w in ws if w.backend) == 2
    assert len(f.waiting) == 2


def test_main_keeps_its_reserved_slots():
    f, _ = make_fleet()
    s1, s2, s3 = (req(f, key=f"s{i}", tokens=60000) for i in range(3))
    assert f.big.sub_inflight == 2
    assert s3.backend is None
    m1, m2 = req(f, "main", key="m1"), req(f, "main", key="m2")
    assert (m1.backend.name, m2.backend.name) == ("big", "big")
    assert f.big.inflight == 4
    assert s1.backend and s2.backend


def test_main_goes_first_when_a_slot_frees():
    f, _ = make_fleet()
    fill_big(f)
    sub = req(f, key="s", tokens=60000)
    main = req(f, "main", key="mm")
    assert sub.backend is None and main.backend is None
    done = next(w for w in list(f.active.values()) if w.backend and w.role == "main")
    f.release(done)
    assert main.backend is not None and sub.backend is None


def test_without_a_big_lane_everything_runs_on_the_nodes():
    f, _ = make_fleet(big=False)
    assert f.big_configured is False and "big" not in f.backends
    w = req(f, "main", tokens=5000)
    assert (w.backend.kind, w.reason) == ("mac", "fallback")
    assert req(f, key="h", tokens=3000).backend.kind == "mac"


def test_big_lane_down_main_falls_back_to_a_node_if_it_fits():
    f, _ = make_fleet()
    f.big.healthy = False
    w = req(f, "main", tokens=5000)
    assert (w.backend.kind, w.reason) == ("mac", "fallback")


def test_nothing_can_take_it_is_rejected_with_a_reason():
    f, _ = make_fleet()
    f.big.healthy = False
    w = req(f, "main", tokens=60000)
    assert w.backend is None and "no machine can take" in w.error
    assert f.recent[-1]["state"] == "rejected"


def test_nodes_down_a_small_helper_uses_the_big_lane():
    f, _ = make_fleet()
    for n in f.nodes:
        n.healthy = False
    w = req(f, tokens=2000)
    assert (w.backend.name, w.reason) == ("big", "nodes-down")


def test_a_guess_never_refuses_a_conversation_the_big_lane_may_hold():
    f, _ = make_fleet()
    w = req(f, "main", key="long", tokens=318000)  # the guess says 318k, the limit is 262k: at 5 chars/token it is about 230k
    assert (w.backend.name, w.reason) == ("big", "main")


def test_a_measured_size_that_is_too_big_is_still_refused():
    f, _ = make_fleet()
    a = req(f, "main", key="huge", tokens=1000)
    f.release(a, tokens=1000)
    f.sticky["huge"].update(tokens=300000, chars=int(300000 * 3.6))
    b = req(f, "main", key="huge", tokens=300500)
    assert b.backend is None and "no machine can take" in b.error


def test_failover_excludes_the_failed_machine():
    f, _ = make_fleet(n_nodes=2)
    w = req(f, tokens=2000)
    first = w.backend
    f.retry(w, first)
    assert w.backend != first and w.backend.kind == "mac" and not first.healthy


def test_usage_teaches_the_estimate():
    f, _ = make_fleet()
    w = req(f, key="u", tokens=10000)
    f.release(w, tokens=8000)  # the server says 8000, we guessed 10000
    assert f.sticky["u"]["tokens"] == 8000
    assert f.cpt == pytest.approx(0.8 * 3.6 + 0.2 * (w.chars / 8000), abs=0.01)
    assert f.estimate("u", w.chars + 3000) == pytest.approx(8000 + 3000 / f.cpt, abs=2)  # last count + the new characters


def test_request_log_records_the_route():
    f, clk = make_fleet()
    w = req(f, "main", key="log1")
    clk.t += 5
    f.release(w, tokens=900, status=200, out_tokens=40)
    r = f.recent[-1]
    assert (r["backend"], r["reason"], r["state"], r["status"], r["tokens"], r["out_tokens"]) == ("big", "main", "done", 200, 900, 40)
    assert r["run_s"] == 5.0
    st = f.status()
    assert st["active"] == [] and st["recent"][0]["id"] == r["id"]


def test_cancelled_while_waiting_leaves_a_record():
    f, _ = make_fleet(n_nodes=1)
    req(f, key="a")
    w = req(f, key="b")
    assert w.backend is None
    f.cancel(w)
    assert f.recent[-1]["state"] == "gone" and not f.waiting


def test_status_lists_the_waiting_line():
    f, clk = make_fleet(n_nodes=1)
    req(f, key="a")
    req(f, key="b")
    clk.t += 7
    st = f.status()
    assert [a["state"] for a in st["active"]] == ["running", "waiting"]
    assert st["active"][1]["queued_s"] == 7.0


def test_status_works_for_a_request_that_was_cut_and_queued_again():
    f, _ = make_fleet()
    w = req(f, "main", key="cut")
    f.retry(w, w.backend, mark_down=False)
    mine = next(a for a in f.status()["active"] if a["key"] == "cut")  # used to crash on a stale placement time
    assert mine["state"] in ("running", "waiting")
    if mine["state"] == "running":
        assert mine["backend"] is not None


# ------------------------------------------------------------------------------------------------ small main requests on a node
def test_tiny_main_request_uses_an_idle_node_when_the_big_lane_is_full():
    f, _ = make_fleet()
    fill_big(f)
    w = req(f, "main", key="title", tokens=500)
    assert (w.backend.kind, w.reason) == ("mac", "main-spill")


def test_bigger_main_request_waits_as_long_as_the_node_would_need_to_read_it():
    f, clk = make_fleet()
    fill_big(f)
    w = req(f, "main", key="mid", tokens=9000)  # 9000 / 150 = 60 s of reading
    clk.t += 45
    f.dispatch()
    assert w.backend is None  # past the 30 s floor, but not yet worth it
    clk.t += 16
    f.dispatch()
    assert (w.backend.kind, w.reason) == ("mac", "main-spill")


def test_large_main_request_never_leaves_the_big_lane_queue():
    f, clk = make_fleet()
    fill_big(f)
    w = req(f, "main", key="big", tokens=25000)
    clk.t += 600
    f.dispatch()
    assert w.backend is None


def test_main_prefers_the_big_lane_when_it_has_room():
    f, _ = make_fleet()
    assert req(f, "main", key="free", tokens=500).backend.name == "big"


def test_spilled_main_conversation_with_a_warm_node_moves_at_once():
    f, _ = make_fleet()
    fill_big(f)
    a = req(f, "main", key="conv", tokens=500)
    node = a.backend
    f.release(a, tokens=500)
    b = req(f, "main", key="conv", tokens=900)  # 400 new tokens, the node holds the rest
    assert (b.backend, b.reason) == (node, "main-spill")


# ------------------------------------------------------------------------------------------------ the shared lane
def shared_fleet(**over):
    return make_fleet(shared={**SHARED, **over})


def test_shared_takes_overflow_when_free_and_the_big_lane_is_full():
    f, _ = shared_fleet()
    fill_big(f)
    w = req(f, "main", key="x", tokens=3000)
    assert (w.backend.name, w.reason) == ("shared", "shared")


def test_big_lane_is_preferred_when_it_has_room_and_shared_is_not_first():
    f, _ = shared_fleet()
    assert req(f, "main", key="x").backend.name == "big"


@pytest.mark.parametrize("state", ["off", "unknown", "busy", "cooldown"])
def test_shared_is_never_used_unless_free(state):
    f, _ = shared_fleet()
    f.shared.state = state
    fill_big(f)
    w = req(f, "main", key="x", tokens=500)
    assert (w.backend.name if w.backend else None) != "shared"


def test_a_big_request_waits_as_long_as_the_reread_before_going_to_shared():
    f, clk = shared_fleet(read_tps=2000)
    fill_big(f)
    w = req(f, "main", key="big", tokens=60000)  # 60000 / 2000 = 30 s of reading
    clk.t += 20
    f.dispatch()
    assert w.backend is None
    clk.t += 11
    f.dispatch()
    assert w.backend.name == "shared"


def test_first_choice_when_free_and_the_big_lane_has_room():
    f, _ = shared_fleet(first=True)
    w = req(f, "main", key="x")
    assert (w.backend.name, w.reason) == ("shared", "shared")
    assert req(f, key="h", tokens=60000).backend.name == "shared"  # a helper that needs the big lane too


def test_small_helpers_still_use_the_nodes_when_shared_is_first_choice():
    f, _ = shared_fleet(first=True)
    assert req(f, key="small", tokens=3000).backend.kind == "mac"


def test_first_choice_falls_back_when_not_free_or_full():
    f, _ = shared_fleet(first=True)
    f.shared.state = "busy"
    assert req(f, "main", key="a").backend.name == "big"
    f.shared.state = "free"
    for i in range(4):
        req(f, "main", key=f"m{i}")  # four mains fill the shared lane
    assert req(f, "main", key="e").backend.name == "big"


def test_helpers_hold_at_most_sub_cap_shared_slots():
    f, _ = shared_fleet(first=True)
    for i in range(4):
        req(f, key=f"s{i}", tokens=60000)
    assert f.shared.sub_inflight == 2


def test_conversation_stays_on_shared_while_free_and_leaves_when_not():
    f, _ = shared_fleet()
    fill_big(f)
    a = req(f, "main", key="conv", tokens=3000)
    assert a.backend.name == "shared"
    f.release(a, tokens=3000)
    f.release(next(w for w in f.active.values() if w.backend is f.big))  # the big lane has room again
    b = req(f, "main", key="conv", tokens=3200)
    assert b.backend.name == "shared"  # stays put: its cache is there
    f.release(b, tokens=3200)
    f.shared.state = "busy"
    assert req(f, "main", key="conv", tokens=3400).backend.name == "big"


def test_helper_that_waited_too_long_for_a_node_may_use_shared():
    f, clk = make_fleet(n_nodes=1, shared=dict(SHARED))
    f.big.healthy = False
    req(f, key="a", tokens=3000)  # takes the only node
    w = req(f, key="b", tokens=3000)
    clk.t += 16
    f.dispatch()
    assert (w.backend.name, w.reason) == ("shared", "shared")


def test_guard_state_machine():
    f, clk = shared_fleet()
    f.shared.state = "unknown"
    fails, later, unloaded = [0], [], []
    feed = {"flag": True, "util": 0, "free_mb": 40000, "foreign": []}
    poll = lambda: dict(feed)  # noqa: E731

    def step():
        return R.guard_step(f, poll, fails, after=lambda secs, fn: later.append((secs, fn)), unload=lambda: unloaded.append(1))

    assert step() == "cooldown"  # just started: 60 s of clear still needed
    clk.t += 61
    assert step() == "free"
    fill_big(f)
    w = req(f, "main", key="r2", tokens=500)
    assert w.backend.name == "shared"
    feed["foreign"] = ["123,12000,python reconstruct.py"]
    assert step() == "busy"
    assert later[0][0] == 5  # preempt after the grace period
    later[0][1]()
    assert w.preempted and unloaded == [1]
    feed["foreign"] = []
    clk.t += 100
    assert step() == "cooldown"
    clk.t += 201
    assert step() == "free"
    feed["flag"] = False
    assert step() == "off"
    feed["flag"] = True

    def broken():
        raise RuntimeError("ssh down")

    poll = broken  # noqa: F841
    step2 = lambda: R.guard_step(f, broken, fails, after=lambda s_, fn: None)  # noqa: E731
    assert step2() == "off"
    assert step2() == "off"  # two failures: keep the last state
    assert step2() == "unknown"  # the third: fail closed


def test_gone_before_the_grace_period_ends_does_not_preempt():
    f, clk = shared_fleet()
    fails, later = [0], []
    feed = {"flag": True, "util": 0, "free_mb": 1, "foreign": []}
    clk.t += 400

    def step():
        return R.guard_step(f, lambda: dict(feed), fails, after=lambda s_, fn: later.append(fn))

    step()
    fill_big(f)
    w = req(f, "main", key="b", tokens=500)
    feed["foreign"] = ["9,1,x"]
    step()
    feed["foreign"] = []
    f.shared.state = "free"  # it left within the grace period
    later[0]()
    assert not w.preempted


# ------------------------------------------------------------------------------------------------ settings and config
def cfg_with(router=None, **defaults):
    data = {"defaults": {"state_dir": "/tmp/mf-test-state", **defaults}, "nodes": {"mini-01": {"host": "192.0.2.1", "user": "llm"}}}
    if router is not None:
        data["router"] = router
    return Config(data, "/tmp/mf-test.toml")


def test_settings_default_to_nodes_only():
    st = R.settings(cfg_with())
    assert st["big"] is None and st["shared"] is None and st["nodes"] == [("mini-01", 11711)]
    assert st["limits"] == R.DEFAULT_LIMITS


def test_settings_reject_mistakes_with_a_clear_message():
    with pytest.raises(R.RouterConfigError, match="unknown setting"):
        R.settings(cfg_with({"limits": {"size_tokenz": 1}}))
    with pytest.raises(R.RouterConfigError, match=r"\[router.big\] needs a model"):
        R.settings(cfg_with({"big": {"port": 11434}}))
    with pytest.raises(R.RouterConfigError, match=r"\[router.shared\] needs ssh"):
        R.settings(cfg_with({"shared": {"model": "m", "key": "k"}}))


def test_serve_env_reaches_the_serve_script():
    from minifleet.remote import SERVE, fill

    out = fill(cfg_with(serve_env={"LLAMA_ARG_CACHE_RAM": "0", "LLAMA_ARG_CTX_CHECKPOINTS": "4"}), SERVE)
    assert "export LLAMA_ARG_CACHE_RAM=0\n" in out and "export LLAMA_ARG_CTX_CHECKPOINTS=4\nexec " in out
    assert "@EXTRA_ENV@" not in fill(cfg_with(), SERVE)


# ------------------------------------------------------------------------------------------------ real HTTP through the router
class Stub:
    """A fake Ollama: /api/version, /api/tags and a streaming chat completion that can be held open."""

    def __init__(self, tag, tokens=777):
        self.tag, self.tokens, self.seen = tag, tokens, []
        self.hold, self.mid, self.arrived = threading.Event(), threading.Event(), threading.Event()
        self.hold.set()
        self.mid.set()  # mid: pause after the first chunk of the answer
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, o):
                d = json.dumps(o).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(d)))
                self.end_headers()
                self.wfile.write(d)

            def do_GET(self):
                self._json({"version": "stub"} if self.path == "/api/version" else {"models": [{"name": outer.tag}]})

            def do_POST(self):
                outer.seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                outer.arrived.set()
                outer.hold.wait(10)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                usage = b'data: {"choices":[],"usage":{"prompt_tokens":%d,"completion_tokens":5}}\n\n' % outer.tokens
                parts = (b'data: {"choices":[{"delta":{"content":"hel"}}]}\n\n', b'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n',
                         usage, b"data: [DONE]\n\n")  # fmt: skip
                try:
                    for i, d in enumerate(parts):
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(d), d))
                        self.wfile.flush()
                        if i == 0:
                            outer.mid.wait(10)
                    self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.hold.set()
        self.mid.set()
        self.srv.shutdown()
        self.srv.server_close()


class Live:
    def __init__(self, n_nodes=2, model="qwen4", **limits):
        self.big, self.nodes = Stub(BIG_TAG), [Stub(MAC_TAG) for _ in range(n_nodes)]
        self.st = make_st(big_port=self.big.port, node_ports=[n.port for n in self.nodes], model=model, spill_wait_s=1, **limits)
        self.log = []
        self.fleet = R.Fleet(self.st, logger=lambda *a: self.log.append(a))
        for b in self.fleet.backends.values():
            R.check(self.fleet, b)
        R.start_background(self.fleet, lambda *a: None, interval=1)
        self.srv = R.Server(("127.0.0.1", 0), R.make_handler(self.fleet, self.st, lambda *a: None))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.extra = []

    def add_shared(self, **over):
        stub = Stub(BIG_TAG)
        self.extra.append(stub)
        self.st["shared"] = {**SHARED, "port": stub.port, **over}
        b = R.Backend("shared", "shared", stub.port, BIG_TAG, 131072, 4)
        b.state, b.healthy, b.models = "free", True, [BIG_TAG]
        self.fleet.shared = b
        self.fleet.backends["shared"] = b
        self.fleet.big.inflight = self.fleet.big.main_inflight = 4  # pretend the big lane is full
        return stub

    def post(self, role, text="hi", session="ses_abcdefgh", model="qwen4", extra=None, path=None, timeout=15):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        body = {
            "model": model,
            "stream": True,
            "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": text}],
            **(extra or {}),
        }
        c.request(
            "POST", path or f"/{role}/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json", "x-session-id": session}
        )
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def seen_with(self, text):
        for st in [self.big, *self.nodes, *self.extra]:
            for body in st.seen:
                if body["messages"][-1]["content"] == text:
                    return body
        raise AssertionError(f"no machine saw {text!r}")

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()
        for s in [self.big, *self.nodes, *self.extra]:
            s.stop()


@pytest.fixture
def live():
    made = []

    def make(**kw):
        x = Live(**kw)
        made.append(x)
        return x

    yield make
    for x in made:
        x.close()


def test_helper_request_lands_on_a_node_with_the_node_tag(live):
    lv = live()
    r, data = lv.post("sub")
    assert r.status == 200 and r.getheader("X-Router-Backend").startswith("m")
    assert b"hel" in data and b"[DONE]" in data
    seen = [b for n in lv.nodes for b in n.seen]
    assert len(seen) == 1 and seen[0]["model"] == MAC_TAG


def test_main_request_lands_on_the_big_lane_with_its_tag(live):
    lv = live()
    r, _ = lv.post("main")
    assert (r.status, r.getheader("X-Router-Backend"), r.getheader("X-Router-Reason")) == (200, "big", "main")
    assert lv.big.seen[0]["model"] == BIG_TAG


def test_a_plain_v1_path_is_a_helper_and_the_old_header_is_still_sent(live):
    lv = live()
    r, _ = lv.post(None, path="/v1/chat/completions")
    assert r.getheader("X-Router-Backend").startswith("m") and r.getheader("X-Pool-Backend") == r.getheader("X-Router-Backend")


def test_without_a_router_model_clients_name_the_model_a_machine_has(live):
    lv = live(model="")
    assert lv.post("sub", model=MAC_TAG)[0].getheader("X-Router-Backend").startswith("m")
    assert lv.post("sub", model="nobody-has-this")[0].status == 503  # model-aware, as the pool was


def test_status_and_models_endpoints(live):
    lv = live()
    c = http.client.HTTPConnection("127.0.0.1", lv.port)
    for path in ("/router/status", "/pool/status"):
        c.request("GET", path)
        assert "backends" in json.loads(c.getresponse().read())
    c.request("GET", "/sub/v1/models")
    ids = {m["id"] for m in json.loads(c.getresponse().read())["data"]}
    assert {"qwen4", BIG_TAG, MAC_TAG} <= ids
    c.request("POST", "/sub/v1/chat/completions", "not json", {"Content-Type": "application/json"})
    r = c.getresponse()
    r.read()
    assert r.status == 400
    c.request("POST", "/sub/other", "{}", {"Content-Type": "application/json"})
    r = c.getresponse()
    r.read()
    assert r.status == 404


def test_usage_in_the_stream_is_learned_and_the_node_is_free_when_the_reply_ends(live):
    lv = live()
    for i in range(25):  # a race, so repeat: nothing may still be counted busy once the client has the whole reply
        lv.post("main", text="x" * 6000 + str(i), session=f"ses_learn{i:04d}")
        assert all(b.inflight == 0 for b in lv.fleet.backends.values())
    assert lv.fleet.recent[-1]["out_tokens"] == 5
    assert next(iter(lv.fleet.sticky.values()))["tokens"] == 777


def test_waiting_line_and_spill(live):
    lv = live()
    for n in lv.nodes:
        n.hold.clear()  # both nodes are busy until released
    out = []
    ts = [threading.Thread(target=lambda i=i: out.append(lv.post("sub", text=f"job {i}", session=f"ses_job{i:05d}"))) for i in range(3)]
    for t in ts:
        t.start()
        time.sleep(0.15)
    deadline = time.time() + 6
    while not out and time.time() < deadline:
        time.sleep(0.1)
    assert len(out) == 1  # the third job spilled to the big lane after 1 s
    assert (out[0][0].getheader("X-Router-Reason"), out[0][0].getheader("X-Router-Backend")) == ("spill", "big")
    c = http.client.HTTPConnection("127.0.0.1", lv.port)
    c.request("GET", "/router/status")
    assert sorted(a["state"] for a in json.loads(c.getresponse().read())["active"]) == ["running", "running"]
    for n in lv.nodes:
        n.hold.set()
    for t in ts:
        t.join(10)
    assert len(out) == 3


def test_unreachable_node_fails_over(live):
    lv = live()
    lv.nodes[0].stop()  # the port dies after the router saw it healthy
    r, _ = lv.post("sub", text="fail over")
    assert r.status == 200 and r.getheader("X-Router-Backend") == "m2" and not lv.fleet.backends["m1"].healthy


def test_a_client_that_leaves_the_line_holds_nothing(live):
    lv = live()
    for n in lv.nodes:
        n.hold.clear()
    held = [threading.Thread(target=lambda i=i: lv.post("sub", text=f"hold {i}", session=f"ses_hold{i:05d}", timeout=20)) for i in range(2)]
    for t in held:
        t.start()
    time.sleep(0.4)
    c = http.client.HTTPConnection("127.0.0.1", lv.port, timeout=5)
    body = json.dumps({"model": "qwen4", "messages": [{"role": "user", "content": "queued then gone"}]})
    c.request("POST", "/sub/v1/chat/completions", body, {"Content-Type": "application/json", "x-session-id": "ses_gone0001"})
    time.sleep(0.3)
    c.sock.close()
    time.sleep(2.5)
    assert not lv.fleet.waiting
    for n in lv.nodes:
        n.hold.set()
    for t in held:
        t.join(10)
    assert all(b.inflight == 0 for b in lv.fleet.backends.values())


def test_output_cap_is_passed_on_only_when_enabled(live):
    lv = live()
    lv.post("sub", text="no cap", session="ses_cap00001", extra={"max_completion_tokens": 123})
    assert "max_tokens" not in lv.seen_with("no cap")  # default: the request goes through unchanged
    lv.st["limits"]["enforce_output_cap"] = True
    lv.post("sub", text="with cap", session="ses_cap00002", extra={"max_completion_tokens": 123})
    assert lv.seen_with("with cap")["max_tokens"] == 123
    lv.post("sub", text="explicit", session="ses_cap00003", extra={"max_completion_tokens": 123, "max_tokens": 50})
    assert lv.seen_with("explicit")["max_tokens"] == 50  # an explicit max_tokens is left alone


def test_shared_lane_serves_with_its_tag_and_an_output_cap(live):
    lv = live()
    stub = lv.add_shared()
    r, data = lv.post("main", text="overflow", extra={"max_completion_tokens": 30000})
    assert (r.status, r.getheader("X-Router-Backend"), r.getheader("X-Router-Reason")) == (200, "shared", "shared")
    assert b"[DONE]" in data and stub.seen[0]["model"] == BIG_TAG and stub.seen[0]["max_tokens"] == 8000


def test_owner_needs_the_machine_before_the_first_byte_so_the_request_moves_unseen(live):
    lv = live()
    stub = lv.add_shared()
    stub.hold.clear()
    out = []
    t = threading.Thread(target=lambda: out.append(lv.post("main", text="moves", session="ses_move0001")))
    t.start()
    assert stub.arrived.wait(5)
    lv.fleet.big.inflight = lv.fleet.big.main_inflight = 0  # the big lane has room by now
    lv.fleet.set_state(lv.fleet.shared, "busy", ["1,2000,python x.py"])
    lv.fleet.preempt(lv.fleet.shared)
    t.join(10)
    r, data = out[0]
    assert (r.status, r.getheader("X-Router-Backend")) == (200, "big")
    assert b"[DONE]" in data and lv.fleet.shared.inflight == 0


def test_owner_needs_the_machine_mid_answer_so_the_client_sees_it_cut_off(live):
    lv = live()
    stub = lv.add_shared()
    stub.mid.clear()
    errs = []

    def go():
        try:
            lv.post("main", text="cut", session="ses_cut00001")
        except Exception as e:
            errs.append(type(e).__name__)

    t = threading.Thread(target=go)
    t.start()
    assert stub.arrived.wait(5)
    time.sleep(0.5)  # the first chunk is on its way to the client
    lv.fleet.set_state(lv.fleet.shared, "busy")
    lv.fleet.preempt(lv.fleet.shared)
    t.join(10)
    assert errs == ["IncompleteRead"]  # no clean end of stream
    time.sleep(0.3)
    assert lv.fleet.shared.inflight == 0
    assert lv.fleet.recent[-1]["status"] == "preempted"


# ------------------------------------------------------------------------------------------------ the shared machine's status check
def _poll_with(monkeypatch, stdout, returncode=0, stderr=""):
    import subprocess

    st = make_st(shared={**SHARED, "key": "/tmp/k"})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, returncode, stdout, stderr))
    return R.make_ssh_poll(st)


def test_poll_reads_the_status_script_output(monkeypatch):
    poll = _poll_with(monkeypatch, "flag=1\ngpu=37,40100\nforeign=123,12000,python job.py --video\n")
    assert poll() == {"flag": True, "util": 37, "free_mb": 40100, "foreign": ["123,12000,python job.py --video"]}
    assert _poll_with(monkeypatch, "flag=0\ngpu=0,45000\n")()["foreign"] == []


def test_poll_fails_loudly_on_garbage_or_ssh_errors(monkeypatch):
    with pytest.raises(RuntimeError, match="unexpected answer"):
        _poll_with(monkeypatch, "nvidia-smi: command not found")()
    with pytest.raises(RuntimeError, match="Permission denied"):
        _poll_with(monkeypatch, "", returncode=255, stderr="Permission denied (publickey)")()


def test_status_script_ignores_our_own_and_dead_processes(tmp_path):
    """Run the real script with stub nvidia-smi and ps: ours and <defunct> are skipped, a stranger is reported."""
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "nvidia-smi").write_text(
        '#!/bin/bash\ncase "$*" in\n*query-gpu*) echo "12, 40000";;\n*compute-apps*) printf "11, 500\\n22, 700\\n33, 9000\\n";;\nesac\n'
    )
    ps_stub = (
        "#!/bin/bash\n"
        'case "$*" in\n'
        '*"-p 11"*) echo "/home/x/llm/ollama runner";;\n'
        '*"-p 22"*) echo "[ollama] <defunct>";;\n'
        '*) echo "python reconstruct.py";;\n'
        "esac\n"
    )
    (bin_dir / "ps").write_text(ps_stub)
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    flag = tmp_path / "flag"
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), "MINIFLEET_OWN": "/home/x/llm/", "MINIFLEET_FLAG": str(flag)}
    script = os.path.join(os.path.dirname(R.__file__), "data", "gpu_status.sh")
    out = subprocess.run(["bash", script], capture_output=True, text=True, env=env).stdout.splitlines()
    assert out[0] == "flag=0" and out[1] == "gpu=12,40000"
    assert out[2:] == ["foreign=33,9000,python reconstruct.py"]
    flag.write_text("")
    assert subprocess.run(["bash", script], capture_output=True, text=True, env=env).stdout.splitlines()[0] == "flag=1"

