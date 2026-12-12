# minifleet

**Run a few Apple Silicon Mac minis as a pool of local LLM helpers for your coding agents, managed from one Linux box.**

[![CI](https://github.com/ictashik/minifleet/actions/workflows/ci.yml/badge.svg)](https://github.com/ictashik/minifleet/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![No dependencies](https://img.shields.io/badge/dependencies-none-brightgreen.svg)

![The minifleet monitor (demo data): KPI strip, three servers and five Mac minis with GPU, temperature, power and memory history](docs/images/dashboard.png)

The setup minifleet is built for looks like this. One Linux machine runs your main coding agent. A handful of
Macs each run one copy of a smaller model, such as `gpt-oss:20b`, and the agent hands them small jobs as
subagents. minifleet does the parts that no off-the-shelf tool covered for this setup:

- **A router that understands subagents.** One OpenAI-compatible address for all the Macs, and optionally a faster
  machine for big requests. Each conversation stays on one machine, so its prompt cache stays warm. The router knows
  who is asking (main agent or subagent), keeps the waiting line itself, sends requests too big for a Mac to the big
  machine, and fails over when one disappears. Parallel subagents are told apart even when the agent gives them all
  the parent's session ID. [How it works →](docs/routing.md)
- **Model staging from one library.** Pull a model once, then copy it to every Mac over the LAN. Each file is
  hash-checked, a free-disk reserve is kept, and a half-copied model is never served.
- **A node kit.** A fixed Ollama version that starts at boot and restarts if it stops, and nightly log trimming.
  An optional one-time script keeps each Mac awake, keeps Spotlight and auto-updates off, and restarts it weekly.
- **A monitor.** One status page for the whole fleet, with 30 days of history: GPU, temperature, power, memory,
  disk, loaded model and helper jobs. Try it now with `minifleet monitor demo`.
- **Agent wiring.** `minifleet new` creates a project whose opencode config uses only your local models, with
  the Mac pool as a subagent and written rules for briefing helpers and checking their work.

minifleet uses only the Python standard library: no dependencies, about 3,000 lines.

## Is this for you?

You need:
- **a Linux controller** with Python 3.11+, SSH, and systemd user services (for running the tunnels, router and
  monitor in the background);
- **Apple Silicon Macs** with Remote Login turned on and enough memory for your model. A 24 GB M4 Mac mini runs
  `gpt-oss:20b` with a 64k context;
- **[Ollama](https://github.com/ollama/ollama)'s macOS build**. minifleet installs it on the Macs for you;
- optionally **[opencode](https://opencode.ai)** on the agent side. The router speaks plain OpenAI-compatible
  HTTP, so any client works. Keeping subagents apart only needs a session header.

**Tested on:** an NVIDIA DGX Spark as the controller and five M4 Mac minis (24 GB) on 10 GbE, running
Ollama 0.40.21, `gpt-oss:20b` and opencode. Other setups should work but haven't been tried yet. Reports are welcome.

## How it fits together

```mermaid
flowchart LR
  subgraph controller["Linux controller"]
    agent["Coding agent<br/>(opencode + main model)"]
    pool["minifleet router<br/>127.0.0.1:11720"]
    lib[("Model library<br/>Ollama store")]
    mon["Monitor<br/>status page"]
    agent -- "helper jobs<br/>(OpenAI API)" --> pool
  end
  subgraph macs["Mac minis: model server only"]
    m1["mini-01<br/>Ollama · gpt-oss:20b"]
    m2["mini-02<br/>Ollama · gpt-oss:20b"]
    m3["mini-03<br/>Ollama · gpt-oss:20b"]
  end
  pool -- "SSH tunnel" --> m1
  pool -- "SSH tunnel" --> m2
  pool -- "SSH tunnel" --> m3
  lib -. "minifleet stage<br/>tar over SSH, hash-checked" .-> macs
  mon -. "polls over SSH" .-> macs
```

The Macs' model servers listen on `127.0.0.1` only. The controller reaches each one through an SSH tunnel, so
nothing on the Macs is open to the network. Everything minifleet puts on a Mac lives in one folder, `~/llm`,
plus three cron lines. [Architecture →](docs/architecture.md)

## Quick start

On the controller:

```bash
# 1. Install
pipx install git+https://github.com/ictashik/minifleet

# 2. Write the config, then edit it: your Macs, the SSH key, the Ollama archive
minifleet init                     # -> ~/.config/minifleet/fleet.toml

# 3. Give the controller a key for the Macs (once per Mac, then ssh in once to accept its host key)
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_minifleet
ssh-copy-id -i ~/.ssh/id_ed25519_minifleet.pub llm@192.168.1.101
```

Download Ollama's macOS archive (`ollama-darwin.tgz`) for the version you want from the
[Ollama releases](https://github.com/ollama/ollama/releases) and set `kit` in the config to its path. Then fill
the model library. Any Ollama store works, so either point `library` at one you already have
(`~/.ollama/models`), or pull into a fresh one:

```bash
OLLAMA_MODELS=~/.local/share/minifleet/library OLLAMA_HOST=127.0.0.1:11799 ollama serve &
OLLAMA_HOST=127.0.0.1:11799 ollama pull gpt-oss:20b && kill %1
```

Set up the Macs:

```bash
minifleet node-setup               # optional, once: macOS settings for an always-on server (asks for each admin password)
minifleet install                  # Ollama, start-at-boot and cleanup jobs on every Mac
minifleet stage gpt-oss:20b        # copy, verify, load and test the model on every Mac
minifleet status
```

Start the background services:

```bash
minifleet services install         # writes the systemd user units
minifleet tunnels                  # one SSH tunnel per Mac
minifleet router start             # the router on 127.0.0.1:11720
minifleet monitor start            # the status page on 127.0.0.1:8099
loginctl enable-linger $USER       # so they start at boot without a login
```

Use it from your agents:

```bash
minifleet skill                    # writes SKILL.md: what the helpers are, how to brief them, how to check them
minifleet new my-project           # a project wired to your local models and the pool
cd ~/projects/my-project && opencode
```

To use an existing project instead, add the provider and the `mac-helper` subagent from
[docs/agents.md](docs/agents.md) to its `opencode.json`.

## Commands

| Command | What it does |
|---|---|
| `minifleet init` | Write a commented example config (never overwrites) |
| `minifleet status` | Every Mac: uptime, free disk, memory, server version, cron jobs, tunnel, staged and loaded model |
| `minifleet library` | Models in the controller's library, and whether all their files are there |
| `minifleet node-setup [nodes]` | One-time macOS settings, run with sudo ([what it changes](docs/node-setup.md)) |
| `minifleet install [nodes]` | Install or update the kit: Ollama, `serve.sh`, `ensure.sh`, `clean.sh`, three cron jobs |
| `minifleet stage MODEL [nodes]` | Copy a model from the library, remove other models, hash-check, restart, load and test |
| `minifleet evict [nodes]` | Delete the staged models (the server keeps running, empty) |
| `minifleet restart [nodes]` | Restart the model server |
| `minifleet clean [nodes]` | Run the nightly cleanup now and show free disk |
| `minifleet tunnels` | Start one SSH tunnel service per Mac, and stop tunnels to removed Macs |
| `minifleet services install` | Write the systemd user units with this install's Python and config path |
| `minifleet router status\|start\|stop\|restart\|serve` | The router (`serve` runs it in the foreground). `pool` is an alias |
| `minifleet monitor status\|start\|stop\|restart\|serve\|demo` | The status page (`demo` shows made-up data, no fleet needed) |
| `minifleet replay LOG...` | Read Ollama server logs and report reading vs writing, prompt sizes, answers over a limit, and concurrency ([how](docs/replay.md)) |
| `minifleet skill` | Regenerate `SKILL.md` for coding agents from the config and what is staged |
| `minifleet new NAME` | Start a project from the template, with a first git commit |

`[nodes]` is `all` (the default), full names, or a number or suffix that matches exactly one Mac: `3` picks
`mini-03`.

## The monitor

![The monitor's table view (demo data)](docs/images/dashboard-table.png)

It reads every Mac and any Linux GPU boxes you list, every 30 seconds over SSH, using tools that need no admin
rights. On Linux that's `nvidia-smi` and `/proc`. On macOS it's the built-in tools plus
[macmon](https://github.com/vladkens/macmon) if you install it, which adds temperatures, power and fans. The
history goes to SQLite. A **ROUTER** sidebar shows the waiting line, what is running and where each request went and why.
Every status carries an icon and a word as well as a color. The page is dark, meant to be
left open on a spare screen, and also works on a phone. [Design and data →](docs/monitor.md)

## Numbers from the reference setup

| | |
|---|---|
| `gpt-oss:20b` on an M4 Mac mini, 24 GB | writes 21–26 tokens/s, reads 170–400 tokens/s; tool calling works; 64k context, of which opencode can use about 45k |
| An idle Mac with the model loaded | about 4 W and 36 °C |
| A 35B-parameter MoE model on the same 24 GB Mac, with the memory settings in the [field notes](docs/lessons.md) | writes 22-24 tokens/s, reads 145-190 tokens/s up to 41k-token prompts; five Macs write 118 tokens/s together |
| A 35B-parameter MoE model (3B active, 4-bit) on the controller, an NVIDIA DGX Spark with 4 slots | reads 1,600-1,860 tokens/s; writes 53 tokens/s with one request running, 21 each (about 85 in total) with four |
| Staging the 13.8 GB model over 10 GbE | about 34 s per Mac; four Macs at once share about 1,170 MB/s |
| The same copy to a Mac behind a 100 Mb/s switch | 1,533 s, and it slowed the controller's other traffic ([field notes](docs/lessons.md)) |

Because a Mac reads prompts at a few hundred tokens a second, sending a 30k-token conversation to a Mac that
hasn't seen it costs about two minutes. That's why the router keeps each conversation on one Mac.

## Security

- **The router and the monitor have no authentication.** Both listen on `127.0.0.1` by default. If you set them
  to `0.0.0.0`, anyone on your network can use your models or see your machines.
- The Macs' model servers listen on `127.0.0.1` only and are reached through SSH tunnels. Restrict the
  controller's key on each Mac to the controller's address: `from="192.168.1.10" ssh-ed25519 AAAA...` in
  `~/.ssh/authorized_keys`.
- `node-setup` runs a short script with sudo. Read it first:
  [`macos-node-setup.sh`](src/minifleet/data/macos-node-setup.sh).
- By default, the nightly cleanup only trims minifleet's own logs. Emptying caches and the Trash is opt-in
  (`clean_caches_and_trash`), for Macs that do nothing else.

See [SECURITY.md](SECURITY.md) to report a problem.

## Limitations

- The nodes must run macOS. A Linux GPU box can be added as the router's big lane (`[router.big]`), but minifleet does not install or stage models on it.
- The background services use systemd. On other systems, run `minifleet router serve` and
  `minifleet monitor serve` under whatever supervisor you use.
- Staging relies on Ollama's on-disk model layout (`manifests/` + `blobs/`), which Ollama could change.
  Keep the kit's version fixed.
- One model per Mac at a time, by design: a 24 GB Mac has room for one.
- Stickiness needs a session header (`x-session-id`, `x-session-affinity` or `x-opencode-session`), or at least
  a stable first user message.

## Docs

- [Architecture](docs/architecture.md): the pieces, ports and files, how staging stays safe, and why minifleet
  combines existing tools rather than adopting a single platform
- [Routing](docs/routing.md): stickiness, choosing a Mac, failover
- [Setting up the Macs](docs/node-setup.md)
- [Agents](docs/agents.md): opencode wiring, `SKILL.md`, rules for delegating
- [Monitor](docs/monitor.md): what it shows and its design
- [A shared GPU machine](docs/shared-gpu.md): use someone else's GPU only while it is idle (experimental)
- [Field notes](docs/lessons.md): what went wrong, and what the measurements showed, while building the reference setup
- [Measuring your traffic](docs/replay.md): `minifleet replay` reads server logs and shows reading vs writing, prompt sizes, long answers and concurrency
- [FAQ](docs/faq.md): vLLM or Ollama? Should reading and writing run on different machines?

## License

[MIT](LICENSE) © ictashik
