import http.client
import json
import threading

import pytest

from minifleet.pool import Pool, Server, conversation_key


def chat(first_user_message, turn=0):
    msgs = [{"role": "system", "content": "you are a helper"}, {"role": "user", "content": first_user_message}]
    msgs += [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "go on"}] * turn
    return {"model": "gpt-oss:20b", "messages": msgs, "stream": True}


def test_key_uses_session_and_first_user_message():
    h = {"x-session-id": "ses_parent_1234abcd"}
    k1, model = conversation_key(h, json.dumps(chat("write tests for a.py")).encode())
    k2, _ = conversation_key(h, json.dumps(chat("write tests for b.py")).encode())
    k1_later, _ = conversation_key(h, json.dumps(chat("write tests for a.py", turn=3)).encode())
    assert model == "gpt-oss:20b"
    assert k1 != k2  # two helpers of one parent session are told apart by their briefs
    assert k1 == k1_later  # and each helper's key stays the same on later turns
    assert k1.startswith("1234abcd:")


def test_key_is_empty_without_session_or_messages():
    assert conversation_key({}, b"not json") == ("", "")


@pytest.fixture
def pool_server(fake_ollama):
    started = []

    def make(backends, **kw):
        pool = Pool({b.name: b.port for b in backends}, **kw)
        pool.check_all()
        srv = Server(("127.0.0.1", 0), pool)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        started.append(srv)
        return pool, srv.server_address[1]

    yield make
    for s in started:
        s.shutdown()
        s.server_close()


def post(port, body, session="ses_1"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json", "x-session-id": session})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, r.getheader("X-Pool-Backend"), data


def test_spreads_new_conversations_and_sticks(fake_ollama, pool_server):
    a, b = fake_ollama("a"), fake_ollama("b")
    pool, port = pool_server([a, b])
    _, first, data = post(port, chat("job one"))
    _, second, _ = post(port, chat("job two"))
    assert {first, second} == {"a", "b"}  # parallel helpers land on different nodes
    for turn in range(1, 4):
        assert post(port, chat("job one", turn))[1] == first  # each conversation stays on its node
        assert post(port, chat("job two", turn))[1] == second
    assert b"[DONE]" in data  # the streamed reply arrives whole
    st = pool.status()
    assert st["conversations"] == 2
    assert st["backends"]["a"]["served"] + st["backends"]["b"]["served"] == 8
    assert all(x["inflight"] == 0 for x in st["backends"].values())


def test_only_nodes_with_the_model(fake_ollama, pool_server):
    a, b = fake_ollama("a", models=["other:1b"]), fake_ollama("b")
    _, port = pool_server([a, b])
    for i in range(3):
        assert post(port, chat(f"job {i}"))[1] == "b"


def test_fails_over_when_a_node_is_gone(fake_ollama, pool_server):
    a, b = fake_ollama("a"), fake_ollama("b")
    pool, port = pool_server([a, b])
    _, node, _ = post(port, chat("long job"))
    gone, other = (a, b) if node == "a" else (b, a)
    gone.shutdown()
    gone.server_close()
    status, node2, data = post(port, chat("long job", 1))
    assert status == 200 and node2 == other.name and b"[DONE]" in data
    assert pool.status()["backends"][gone.name]["healthy"] is False


def test_503_when_no_node_has_the_model(fake_ollama, pool_server):
    _, port = pool_server([fake_ollama("a", models=["other:1b"])])
    status, _, data = post(port, chat("job"))
    assert status == 503 and b"no healthy node" in data


def test_status_and_models_endpoints(fake_ollama, pool_server):
    _, port = pool_server([fake_ollama("a")])
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", "/pool/status")
    st = json.loads(c.getresponse().read())
    assert st["backends"]["a"]["healthy"] and st["backends"]["a"]["models"] == ["gpt-oss:20b"]
    c.request("GET", "/v1/models")
    assert json.loads(c.getresponse().read())["data"][0]["id"] == "gpt-oss:20b"


def test_forgets_idle_conversations(fake_ollama, pool_server):
    pool, port = pool_server([fake_ollama("a")], ttl=0)
    post(port, chat("job"))
    pool.check_all()
    assert pool.status()["conversations"] == 0


def test_node_is_free_by_the_time_the_client_has_the_whole_reply(fake_ollama, pool_server):
    a = fake_ollama("a")
    pool, port = pool_server([a])
    for i in range(40):  # a race, so repeat: the count must already be zero when the reply has been read
        post(port, chat(f"job {i}"))
        assert pool.status()["backends"]["a"]["inflight"] == 0
