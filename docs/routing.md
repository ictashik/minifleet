# Routing

The router (`minifleet pool serve`, source: [`pool.py`](../src/minifleet/pool.py)) gives every client one
OpenAI-compatible address, `http://127.0.0.1:11720/v1`, and spreads requests over the Macs. It does three things.

## 1. Keep each conversation on one Mac

A Mac mini reads a prompt at a few hundred tokens per second. A subagent's conversation grows with every tool
call. If turn 12 lands on a different Mac from turn 11, that Mac has to read the whole conversation from scratch,
which can take minutes. If it lands on the same Mac, Ollama's prompt cache means only the new part is read.

So the router pins each conversation to the Mac that served its first request. The hard part is knowing which
requests belong to the same conversation:

- opencode sends a session header (`x-session-id`) with every request. But **subagents inherit the parent's
  session ID**. A router that keys on the header alone pins every helper of one task to one Mac, and five
  parallel helpers queue on a single machine while four sit idle.
- Each helper's conversation does start with its own **first user message** (the brief the parent wrote), and
  that message stays the same on every later turn of that helper.

The key is therefore:

```
<last 8 characters of the session header> : <first 8 hex digits of sha1(first user message)>
```

Five helpers started by one parent get five different keys, and each helper keeps its key for its whole life.
The router also accepts `x-session-affinity` and `x-opencode-session` as the session header. Without any header,
the first message alone is the key.

Pins are forgotten after 3 idle hours.

## 2. Choose a Mac for a new conversation

Candidates are Macs that are healthy **and** have the requested model. The router checks each one every
5 seconds with `/api/version` and `/api/tags`. The router picks the one with, in order:

1. the fewest requests in progress;
2. the fewest pinned conversations;
3. the fewest requests served so far.

With `OLLAMA_NUM_PARALLEL=1` on the Macs, this means one helper per Mac until every Mac is busy.

## 3. Fail over

If a Mac can't be reached before any reply was sent, the router marks it unhealthy and retries the request on
the next best Mac. The conversation is re-pinned there. Once a reply has started streaming, the request can't be
retried, so the client sees the error.

If no healthy Mac has the model, the router answers `503` with a message that says so.

## Endpoints

| Path | What |
|---|---|
| `POST /v1/...` (chat completions and others) | forwarded to the chosen Mac and streamed back. The response carries `X-Pool-Backend: <node>` |
| `GET /v1/models` | from the first healthy Mac |
| `GET /pool/status` | each Mac's health, version, models, requests in progress, served and pinned counts |

`minifleet pool status` prints the same thing, and the monitor shows the counts on each Mac's card.
Every request is logged as one line in `<state_dir>/logs/pool.log`:

```
2026-12-11 06:44:45 REQ eet_test:426d1048 mini-01 new 200 1.7s 545B
```

## Using it from other clients

Any OpenAI-compatible client works. Point it at the router's `/v1`. For stickiness, send a stable session header
per conversation, or rely on the first user message being stable.

```bash
curl -s 127.0.0.1:11720/v1/chat/completions -H 'Content-Type: application/json' -H 'x-session-id: my-run-1' \
  -d '{"model": "gpt-oss:20b", "messages": [{"role": "user", "content": "Say hello."}]}'
```
