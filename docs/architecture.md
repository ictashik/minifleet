# Architecture

## Roles

| Machine | Runs | Holds |
|---|---|---|
| **Controller** (Linux) | your main coding agent, the minifleet router, the SSH tunnels, the monitor | the config, the model library, logs, monitor history |
| **Nodes** (Apple Silicon Macs) | one Ollama server with one model loaded, nothing else | `~/llm` only |
| **Other servers** (optional) | whatever they run today | shown on the monitor if listed under `[[monitor.host]]` |

The controller is the only place you run `minifleet`. Agents never touch the nodes directly. They talk to the
router, and the generated `SKILL.md` tells them not to run fleet commands.

## Ports

| Where | Port (default) | What |
|---|---|---|
| each node | `127.0.0.1:11703` | Ollama (`remote_port`), never exposed to the network |
| controller | `127.0.0.1:11711…` | one SSH tunnel per node (`local_port`, numbered from `tunnel_base_port` in config order) |
| controller | `127.0.0.1:11720` | the router (`pool_listen`), OpenAI-compatible: `/v1/...` plus `/pool/status` |
| controller | `127.0.0.1:8099` | the monitor (`monitor.listen`): `/`, `/api/latest`, `/api/history?range=` |

## On each node

```
~/llm/
├── bin/ollama          the pinned build from `kit` (and macmon, if configured)
├── models/             an Ollama store with exactly the staged model
├── logs/               serve.log, ensure.log, health.log (trimmed nightly)
├── serve.sh            starts Ollama with the fleet's settings
├── ensure.sh           starts serve.sh if the server is not answering
└── clean.sh            nightly upkeep
```

Cron runs `ensure.sh` at boot and every 5 minutes, and `clean.sh` at 03:30. These are the only lines minifleet
adds to the crontab, each tagged `# minifleet`, so `install` can replace them without touching yours.

`serve.sh` sets `OLLAMA_KEEP_ALIVE=-1` so the model stays loaded, `OLLAMA_MAX_LOADED_MODELS=1`,
`OLLAMA_NUM_PARALLEL` (1 by default: one job per Mac), the context length, flash attention, and
`OLLAMA_NOPRUNE`. The last one stops Ollama from deleting blobs it doesn't recognise while a copy is in progress.

## Staging a model safely

`minifleet stage MODEL` runs in parallel on every node:

1. **Inventory.** It lists the manifests and blobs on the node and its free disk.
2. **Trust nothing by size.** A blob that is already there counts only if its SHA-256 matches its file name.
3. **Disk check.** It refuses if the copy would leave less than `disk_reserve_gb` free, counting the space that
   removing other models frees.
4. **Remove other models and bad files**, by exact file name only. If anything has to be copied, the model's own
   manifest is removed too, so the server never lists a model that is half there.
5. **Copy** the missing blobs and the manifest as one `tar` stream over SSH into a holding folder,
   `models/.incoming`. It can be rate-capped per node with `max_mb_s`.
6. **Verify** every new blob's hash, then move the blobs into place, and the manifest last.
7. **Restart and test.** It restarts the server, loads the model, asks it to reply "OK", and reports the share
   on GPU and the context length.

The library is simply an Ollama store (`manifests/registry.ollama.ai/...` plus `blobs/sha256-...`). Names like
`gpt-oss:20b`, `namespace/model:tag` and `hf.co/org/repo:tag` all map onto it.

## Services on the controller

`minifleet services install` writes three systemd user units with the absolute paths of this installation:

| Unit | Runs |
|---|---|
| `minifleet-tunnel@<node>.service` | `ssh -N -L 127.0.0.1:<local_port>:127.0.0.1:<remote_port> <node>`, settings in `<state_dir>/tunnels/<node>.env` |
| `minifleet-router.service` | `python -m minifleet --config <path> router serve` |
| `minifleet-monitor.service` | `python -m minifleet --config <path> monitor serve` |

All three restart themselves if they stop. With `loginctl enable-linger $USER` they also start at boot.

## Files on the controller

| Path | What |
|---|---|
| `~/.config/minifleet/fleet.toml` | the config (`--config` or `$MINIFLEET_CONFIG` to move it) |
| `~/.local/share/minifleet/` (`state_dir`) | `library/`, `logs/router.log`, `tunnels/*.env`, `monitor.db`, `SKILL.md` |
| `~/.ssh/cm-minifleet-*` | shared SSH connections the monitor reuses between polls |

## Why minifleet combines existing tools

When this was built (December 2026), no single open-source tool covered a mixed fleet of Linux GPUs and small
Macs with small disks. The gaps were one endpoint for all the Macs, a central library with staging and eviction,
and keeping the Macs healthy over time. The tools evaluated:

| Tool | What it does | Why it wasn't enough here |
|---|---|---|
| GPUStack | GPU cluster manager that deploys models to workers | Linux workers only; its README says macOS isn't supported for workers |
| LocalAI | full platform: Apple Silicon and NVIDIA, distributed mode, P2P | closest all-in-one, but heavy, replaces everything, and manages models its own way |
| exo | splits one large model across several Macs | a different problem, and it needs fast links between the Macs |
| llama-swap | swaps models in and out on one machine | useful on a single node; has no view of the whole cluster |
| Olla | load balancer for Ollama / LM Studio nodes, with sticky sessions | its stickiness couldn't be keyed on opencode's session header, so parallel subagents piled onto one node |
| LiteLLM | large gateway with routing and fallbacks | a reasonable fallback gateway, but it doesn't solve staging or node upkeep |
| Ollama | per-node model server | kept as the runtime on every node |

So minifleet uses Ollama on each node and adds a small, dependency-free tool around it for the parts nobody
provided: staging from a central library, eviction, health, cleanup, a router that tells subagents apart, a
monitor, and the agent instructions. Check these tools again before you choose: they move quickly.
