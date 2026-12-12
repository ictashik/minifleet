# Measuring your own traffic: `minifleet replay`

Before you tune the router, measure what your servers really did. `minifleet replay` reads Ollama's server logs (no config
needed) and answers the questions that decide how to route:

```text
$ minifleet replay controller-serve.log --since 2026-12-11T06:00 --until 2026-12-12T06:00
controller-serve.log: 1633 chat requests
  busy time: reading prompts 0.9 h (4.1%), writing answers 20.2 h
  tokens: 4,143,074 read (fresh, not from the cache), 2,768,567 written
  prompt size: median 110,451, 90th percentile 188,202, largest 231,045 tokens
  answers over 8,000 tokens: 59 (443,541 tokens past the limit, 32% of busy time); the longest wrote 101,742
  at once: 1+ for 63.0% of the time, 2+ for 28.0% of the time, 3+ for 3.2% of the time, 4+ for 0.1% of the time (most: 6)
```

| Line | What it tells you |
|---|---|
| **busy time** | how much of the machine's work is reading prompts and how much is writing answers. A small reading share means moving *reading* elsewhere will not help, which is why [splitting prefill from decode](faq.md) does not pay at this scale |
| **tokens** | the fresh tokens read (not the ones reused from the cache) and the tokens written |
| **prompt size** | how close conversations get to the window of your smallest machine |
| **answers over N tokens** | how much of the busy time goes to answers longer than your limit, which Ollama does not enforce ([why](lessons.md#ollama-ignores-max_completion_tokens)); change N with `--output-limit` |
| **at once** | how often you used more than one slot, which is what decides whether more slots or a second machine would help |

Give each log its machine's UTC offset after `@` (a Mac's log is in that Mac's local time): `minifleet replay serve.log@+5.5`. Several
logs print one report each. `--since` and `--until` take UTC.

## How it reads a log

Ollama writes one HTTP line per request, and its `llama-server` runner writes the timings of the same request separately, without
timestamps. The command matches the two lists in completion order, and the matching is the delicate part: a model preload is a POST with no
chat request, the HTTP line can come before the runner's lines, durations above a minute are rounded to 10 seconds, and **one line without
a partner shifts every pair after it**. It aligns the two sequences allowing unmatched entries on either side, and a pair is
"impossible" when the compute time is longer than the request's duration. On the reference controller's whole log, 0.9% of pairs came
out impossible, against 39% when matching in plain order.

Limits: it reads only the lines llama-server writes at its default verbosity, "at once" is computed from each request's compute time
ending when the HTTP line was logged, so it can read a little above your slot count, and it does not see requests that were
cancelled before they finished.
