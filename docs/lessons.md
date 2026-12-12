# Field notes

Things that went wrong, or turned out differently than expected, while building the reference setup: one Linux
controller and five M4 Mac minis on a 10 GbE switch. Recorded in December 2026, in two rounds (the first release, then a day of measuring it under load).

## A cheap switch slowed the whole controller

Two Macs with 10 GbE ports were cabled through an old 100 Mb/s switch, whose one uplink went to the 10G switch.

- **The obvious cost:** staging a 13.8 GB model to those Macs took **1,533 s** each, against 30–33 s for the
  Macs on the 10G switch.
- **The surprising cost:** copying to four Macs at once dropped the *total* to about 23 MB/s. The round-trip
  time to the *fast* Macs rose from about 0.3 ms to 22–28 ms, with heavy retransmissions. The likely cause is
  Ethernet flow control: the overloaded 100 Mb path sent pause frames that stalled the controller's 10G port
  for everyone.
- **Workaround, before the cable swap:** a per-node copy rate cap (`max_mb_s = 9`) and one-at-a-time copies to
  those Macs. That's why `max_mb_s` exists.
- **After moving the cables:** about 1,040 MB/s over SSH to every Mac. Staging to those two took 34 s, and four
  Macs at once shared about 1,170 MB/s with no stalls.

**Lesson:** if a node negotiates 100 Mb/s, fix the cable or port first. A slow link can also slow down
everything else on the same switch.

## Subagents share their parent's session

The first gateway tried pinned conversations by the session header, and every parallel helper landed on the
same Mac. opencode gives subagents the parent's session ID. The fix, keying on the header plus the first user
message, is described in [routing.md](routing.md). Test parallel helpers early: with one helper, the problem
doesn't show.

## macOS "System Data" grows until a restart

A plain restart freed about 100 GB on one Mac and about 65 GB on another. A further 60–100 GB on some Macs sat in
places only an admin can read. Spotlight re-indexing model files, the hibernation sleep image (as large as RAM)
and downloaded updates were the main sources. The settings in [node-setup.md](node-setup.md) plus a weekly
restart stopped the creep.

## Ollama ignores `max_completion_tokens`

opencode sends its output limit as `max_completion_tokens`. Ollama 0.40.21's OpenAI-compatible endpoint does not
honour that field; it honours `max_tokens`. A direct test against both a Mac and the controller:

| Request | Result |
|---|---|
| `"max_tokens": 40` | stops after exactly 40 tokens, `finish_reason: length` |
| `"max_completion_tokens": 40` | keeps writing |

So **no `limit.output` in any `opencode.json` is enforced**. A reasoning model that gets stuck in a loop just runs.
In 24 hours of real traffic on the reference setup:

- 58 of 466 helper requests (12%) wrote more than the 8,000 tokens the config allows. Together they took about
  9 hours of Mac time, **about 45% of everything the Macs did**.
- The longest helper request wrote 41,543 tokens and ran 27 minutes. The longest request on the controller wrote
  101,742 tokens.

Some of those long answers are real work (a large file written in one go), so capping them blindly isn't free.
**Lesson:** check what your server really does with the limit before you rely on it, and count how much of your
busy time goes to answers longer than you meant to allow. A proxy in front of the servers can copy
`max_completion_tokens` into `max_tokens`.

## Pairing a request with its timings in the server log

Ollama logs one HTTP line per request (`[GIN] ... | 200 | 1m10s | ... POST "/v1/chat/completions"`) and its
`llama-server` runner logs the timings of the same request separately (`prompt eval time = ... / 8132 tokens`,
`eval time = ... / 233 tokens`, `stop processing: n_tokens = ...`). Reading both gives every request's size, speed
and queue wait, but three things go wrong:

- **A model preload is a POST too** (`/api/generate`), with a task and timings but no chat request. If you only
  match chat lines, every pair after the first preload is shifted by one and the numbers look plausible but
  are wrong. Pair on *every* POST, then keep the chat ones.
- **The HTTP line can come before the runner's own lines**, right after a model load, so don't assume one line follows the other.
- **One line with no partner shifts every pair after it.** A request cut off before it finished, or a log that starts in the
  middle of one, leaves a runner task with no HTTP line (or the reverse). Matching in order then pairs every later request with its
  neighbour's timings, and on one real log 39% of the pairs came out impossible. Align the two sequences instead, allowing
  unmatched entries on either side: that took it to 0.9%. `minifleet replay` does this ([replay.md](replay.md)).
- **Durations above a minute are rounded to 10 seconds** (`1m10s`). A request whose compute time is a few
  seconds longer than its logged duration is not an error. Check pairings with "compute time can't exceed the
  request's duration, give or take the rounding".

The prompt size is `n_tokens` at `stop processing` minus the tokens written. The `prompt eval` count is only what
was *not* already cached.

## Reading is a small part of the busy time

Splitting 24 hours of busy time into reading prompts and writing answers:

| Machine | Reading | Writing |
|---|---|---|
| Controller (DGX Spark, 4 slots) | 0.9 h, **4%** | 20.2 h |
| Five Mac minis | 3.2 h, **16%** | 17.2 h |

Even the largest requests (20k+ fresh tokens on the controller) spent about two thirds of their time writing.
Writing is limited by memory bandwidth and is shared between the slots: on the controller, one request wrote
**52.9 tokens/s** when it was the only one running, and **21.3 tokens/s each** with four running, about 85
tokens/s in total. That is why work moves to a faster machine for its *writing*, not only its reading. See the
[FAQ](faq.md) on why this also rules out splitting prefill and decode across machines.

## The agent's own prompt is about 7,500 tokens

A new opencode conversation sends about 7,500 tokens (the system prompt and the tool list) before it says
anything. On a Mac that reads 150 tokens/s, **every new helper conversation starts with a read of about 50
seconds**. Later turns are cheap because the Mac keeps the cache, but only for the conversation it served last.
Two things follow: don't start a helper for a ten-second job, and keep a helper's conversation on one Mac (the
router does).

## One Mac keeps the cache of one conversation

With one slot, a Mac holds the prompt cache of the conversation it served last. If conversation B runs in
between, conversation A is read again from the start when it returns. So "stays on its Mac" is not enough: a
Mac that serves two conversations alternately re-reads both. The router counts which conversation each Mac last
served and treats a returning one as cold.

## A big MoE model on a 24 GB Mac

Running Qwen4 35B-A3B (a 36 GB file at 4-bit) on 24 GB M4 Mac minis took four changes before reading speed was
steady. Without them reading fell from about 170 to about 50 tokens/s after a few long prompts.

- **Keep the weights memory-mapped.** About 14 GB of the file is a lookup table that is read a few rows at a
  time. Ollama turns mmap off when a model only partly fits the GPU (`disabling mmap ... reason=metal_partial_offload`
  in its log), which reads the whole table into RAM. A derived model with `PARAMETER use_mmap true` fixes it.
- **`LLAMA_ARG_REPACK=false`.** The default copies the CPU-side experts into a repacked buffer in ordinary RAM
  (about 4.8 GB) that can't be dropped, only swapped.
- **`LLAMA_ARG_CACHE_RAM=0` and `LLAMA_ARG_CTX_CHECKPOINTS=4`.** llama-server keeps an 8 GiB host prompt cache and
  up to 32 context checkpoints of 63 MB each. On a Mac with no spare RAM they push the model out of memory, and
  the GPU sits 75-90% idle while the SSD pages the weights in at 300-500 MB/s.
- **No speculative (MTP) draft on the Mac.** It accepted 29% of drafted tokens and the draft layer's extra
  memory pushed experts out of RAM: writing fell from 26.5 to 19.8 tokens/s.

Result on a 24 GB M4 with a 64k context: writes **22-24 tokens/s** and reads **145-190 tokens/s**, up to 41k-token
prompts included. Five Macs at once wrote 118 tokens/s in total. Set the three environment variables in
`[defaults] serve_env` (see the example config).

## Apple Silicon runs hot, and that's normal

Under full model load the M4 GPUs sit at **95-103 °C** with the fans around 1,000 of 4,900 rpm and no thermal or
performance warning from macOS; writing speed did not drop during the run. NVIDIA cards you may also monitor
are fine at 80 °C. A monitor that uses one temperature limit for both reports a healthy Mac as critical all the
time, so the monitor has separate limits for Macs (warning at 105 °C, critical at 110 °C).

## Small things that cost time

- **zsh is the macOS login shell, and it fails on an unmatched glob** (`no matches found: blobs/sha256-*`).
  minifleet runs every remote command under `bash -c`.
- **`du` over-counts APFS clones.** A copied model store showed as 28 GB in `du` but used no extra space.
  Check free space with `df`, not by adding up `du`.
- **Unix sockets have a ~104-byte path limit.** SSH connection sharing (`ControlPath`) fails with a long path,
  so the monitor keeps its sockets in `~/.ssh` and turns sharing off if even that is too long.
- **A Mac reading 30k tokens takes about 2 minutes.** Long briefs to small helpers cost more time than they save.
  See [agents.md](agents.md).
- **Reasoning models spend the output budget thinking.** A test request with `max_tokens: 40` to gpt-oss can
  come back with empty content. Give helpers a few thousand output tokens.
