# Routing

The router (`minifleet router serve`, source: [`router.py`](../src/minifleet/router.py)) gives every client one
OpenAI-compatible address, `http://127.0.0.1:11720/v1`, and decides which machine runs each request. It replaced the
simpler pool of 0.1; `minifleet pool` still works as an alias, and a client that calls plain `/v1/...` behaves as before.

It does five things: it keeps each conversation on one machine, it knows who is asking, it sends big requests to the
machine that can take them, it keeps the waiting line itself, and it fails over.

## The machines (lanes)

| Lane | What | Config |
|---|---|---|
| **nodes** | the Macs. Slow readers, a small window, **one request at a time**, many of them | `[nodes.*]` |
| **big** | optional. One faster machine with several slots and a large window, such as a GPU box on the controller | `[router.big]` |
| **shared** | optional and experimental: a machine whose owner's jobs come first, used only while it is idle ([how](shared-gpu.md)) | `[router.shared]` |

Without a big lane the router is a nodes-only router with a waiting line, and the rules that name the big lane do not apply.

## Who is asking: roles

A client says what it is by the path it calls:

| Path | Role |
|---|---|
| `/main/v1/chat/completions` | the main agent, and the built-in helpers that share its model |
| `/sub/v1/chat/completions` | subagents (also any plain `/v1/...` path) |

With opencode that is two providers pointing at the same router, one per path ([agents.md](agents.md)). The router
returns `X-Router-Backend` and `X-Router-Reason` on every reply (and `X-Pool-Backend`, as 0.1 did).

## Where a request runs

The first rule that applies. Every number is in `[router.limits]`.

1. **Main role** goes to the big lane, which keeps `reserve_main` of its slots free for it.
2. A conversation **already on the big lane** stays there (escalate only: moving back would cost a full re-read).
3. An estimated size over `size_tokens` (48,000) goes to the big lane: a node's window is too small.
4. More than `fresh_tokens` (15,000) **to read that the node doesn't already hold** goes to the big lane.
5. Otherwise the node the conversation is pinned to, or the least busy node.
6. A helper that has waited `spill_wait_s` (15 s) for a node goes to the big lane, if a helper slot is free. Helpers may
   hold at most `sub_cap` of its slots, so they can't crowd out the main agent.
7. A **small main request** (up to `main_spill_tokens`) may use an idle node while the big lane is full, once it has waited as
   long as that node needs to read its prompt (at least `main_spill_wait_s`, unless the read takes a few seconds). A session title
   goes at once; a 9k-token request after about a minute; a 25k one never.

Main requests go before helpers in the waiting line, then oldest first.

## Keeping each conversation on one machine

A node reads a prompt at a few hundred tokens per second, and a coding agent's conversation grows with every tool call. If
turn 12 lands on a different node from turn 11, that node has to read the whole conversation from scratch.

The hard part is knowing which requests belong together. opencode sends a session header (`x-session-id`) on every request,
but **subagents inherit the parent's session id**. So the key is the header plus the first user message, which is the
helper's brief and stays the same on every later turn:

```
<last 8 characters of the session header> : <first 8 hex digits of sha1(first user message)>
```

`x-session-affinity` and `x-opencode-session` are accepted too; without any header the first message alone is the key. Pins are
forgotten after 3 idle hours.

**A node keeps the cache of one conversation.** With one slot, a node holds the prompt cache of the conversation it served *last*.
If conversation B ran in between, A is read from the start when it returns. The router remembers which conversation each node
last served and treats a returning one as cold, so it counts as a big read (rule 4) instead of being assumed cheap.

## Estimating a request's size

The router can't count tokens before the model does, so it estimates. Before the first reply of a conversation it divides the
request's characters by a learned ratio (starting at `chars_per_token = 3.6`). From then on it uses the token count the server
reported for the previous turn plus the new characters. The ratio is corrected from every reply that carries a count; opencode
asks for one on every stream.

Two safety rules: a **guess never refuses a conversation** the big lane might hold (only a size the server really reported, or a
guess too big even at 5 characters per token, can rule it out), and the router is conservative about a node's small window.
Tool-heavy conversations run about 5 characters per token, plain code about 3.5, so a fresh guess can be 40% off.

## The waiting line

A node takes one request at a time, so the router queues instead of passing a second request to a node that is already busy.
The line is the router's, not each server's: it can reorder it (main first), move a request that has waited too long, and
see it in the monitor. A client that disconnects while waiting leaves the line and holds nothing. After `max_queue_wait_s`
(30 minutes) a request gets a `503`.

## Failover

If a machine can't be reached before the first byte of its reply, the router marks it unhealthy and tries the request on the
next best one. To make that possible it reads the first bytes of the reply before it tells the client anything. Once a reply is
streaming it can't be retried and the client sees the error. If no machine has the model, or none could ever hold the request,
the router answers `503` and says why.

## Models

Clients can send the router's own name (`[router] model`), which means "whatever this lane runs", and the router rewrites it to
each machine's tag. Or leave it unset and send the tag itself: only machines that have that model are used, as in 0.1. The
router also never lets Ollama's silent ignoring of `max_completion_tokens` through unnoticed: set `enforce_output_cap = true` to
copy it into `max_tokens` ([field notes](lessons.md#ollama-ignores-max_completion_tokens)).

## Configuration

```toml
[router]
model = "qwen4"                  # optional: one name clients can use for every lane

[router.big]                     # optional: the faster machine, reached on 127.0.0.1:<port>
name = "controller"              # shown in the monitor
port = 11434
model = "qwen4:35b-a3b"
slots = 4                        # OLLAMA_NUM_PARALLEL on that server
context = 262144                 # tokens per slot
reserve_main = 2                 # slots kept free for the main agent...
sub_cap = 2                      # ...so helpers may hold at most this many

[router.limits]                  # every one of these has a default
size_tokens = 48000
fresh_tokens = 15000
spill_wait_s = 15
```

## Endpoints

| Path | What |
|---|---|
| `POST /v1/...`, `/main/v1/...`, `/sub/v1/...` | routed, forwarded to the chosen machine and streamed back |
| `GET /v1/models` | the models of every machine that is up |
| `GET /router/status` (also `/pool/status`) | each machine's state, the waiting line, recent requests, and a count of every routing reason |

`minifleet router status` prints the same, and the log (`<state_dir>/logs/router.log`) has one line per placement and per finished
request. The monitor shows the counts on each node's card.
