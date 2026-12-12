# Changelog

All notable changes to minifleet are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- **Router** (`minifleet router`, replacing the pool; `minifleet pool` is an alias): roles by path (`/main`, `/sub`), a waiting line
  the router owns (main before helpers), an optional **big lane** (`[router.big]`) for requests too big or too slow to read for a
  Mac, size estimates learned from the servers' token counts, helpers spilling to the big lane after a wait, small main requests
  using an idle Mac, a cold-cache check for a node that served another conversation in between, a live request log and
  `/router/status`. Requests are not refused on a size guess alone.
- `[router.shared]` (experimental): use a machine only while its owner's jobs leave it idle, and get out of the way within
  seconds when they start. `minifleet router script` prints the status check to install on that machine. See
  [shared-gpu](docs/shared-gpu.md).
- `[defaults] serve_env`: extra environment for the node servers, written into `serve.sh`.
- `enforce_output_cap`: copy `max_completion_tokens` into `max_tokens`, which Ollama honours.

- Monitor: a **ROUTER** sidebar (waiting line, running requests, where recent requests went and why, reason counts), fed by
  `/api/router`; demo mode shows made-up router data.

- `minifleet replay`: measure reading vs writing, prompt sizes, long answers and concurrency from Ollama server logs, with a pairing
  that survives lines that have no partner. See [replay](docs/replay.md).

### Changed
- Monitor: Macs have their own temperature limits (warning 105 °C, critical 110 °C); NVIDIA and others keep 80 and 88 °C.
- The background unit is `minifleet-router.service`; `services install` retires `minifleet-pool.service` on upgrade.
- The router's status is also at `/pool/status`, and replies still carry `X-Pool-Backend`, so the monitor and clients keep working.

### Fixed
- The router gave a node back after the client had already seen the end of the reply, so a request that
  followed at once could find the node busy. It is now released first.

### Documentation
- Field notes from a day of measuring the pool under load: Ollama ignores `max_completion_tokens`; how to pair
  a request with its timings in the server logs; reading is 4-16% of busy time; the agent's own prompt is about
  7,500 tokens.
- New FAQ: vLLM or Ollama, and splitting reading from writing across machines.

## [0.1.0] - 2026-12-11

First public release, extracted from a working five-Mac setup.

### Added
- `minifleet` command: `init`, `status`, `library`, `node-setup`, `install`, `stage`, `evict`, `restart`, `clean`,
  `tunnels`, `services install`, `pool`, `monitor`, `skill`, `new`.
- Router with sticky conversations keyed on the session header plus the first user message, least-busy and
  model-aware choice, and failover.
- Hash-checked model staging from an Ollama-format library, with a free-disk reserve and an optional rate cap.
- Node kit: pinned Ollama, start-at-boot and keep-alive cron jobs, nightly log trimming.
- One-time macOS settings script for always-on nodes.
- Fleet monitor with 30 days of history, cards and table views, phone layout, and a demo mode.
- Project template and `SKILL.md` generator for opencode.
