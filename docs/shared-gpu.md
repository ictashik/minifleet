# A shared GPU machine (experimental)

Some GPU machines belong to someone else's jobs: a workstation that runs a reconstruction pipeline all day, a lab server.
They are often idle for hours, and they are far faster than a Mac. `[router.shared]` lets the router use such a machine **only
while it is idle**, and get out of the way within seconds when its owner's work starts.

This is the least-tested part of minifleet. It has run on one NVIDIA L40S. Read [what can go wrong](#what-can-go-wrong) first.

## What "idle" means

The router asks the machine every second (one `ssh` call to `gpu_status.sh`) and uses it only while **all** of these hold:

1. **The owner's switch is on.** A file (`~/.minifleet-ok` by default) exists on the machine. `rm` it to stop the lane at any time.
2. **No process but ours holds the GPU.** Any live CUDA process that is not under the model server's folder counts, including a
   container's. Utilization alone is not enough: a job can sit at 25% between bursts while holding its memory.
3. **Nothing else has for `cooldown_s`** (default 5 minutes), so a pipeline that starts and stops several scripts doesn't make the
   lane flap.
4. **The check works.** Three failed checks in a row mean "unknown", and unknown is not used.

## When the owner's job starts

| Time | What happens |
|---|---|
| 0 s | the job opens its GPU context; it shows up in the next check |
| 0-1 s | the router sees it and stops sending new requests there |
| `grace_s` (1 s) | requests still running there are cut |
| about 2 s later | the model is unloaded and the GPU's memory is back with its owner |

A request that had **not produced its first token** moves to another machine and the client never notices: the router holds
back the reply until the first bytes arrive, so it can still retry. A request **cut mid-answer** looks like a dropped connection;
opencode retries it by itself. The retry re-reads its prompt on the next machine, which costs seconds. On the reference machine
the foreign process was noticed 0.1 s after its context appeared.

While it runs there, an answer is capped at `max_output` tokens so nothing holds the machine for long.

## Why it must get out of the way

The GPU time-slices between processes, so an LLM that is generating starves a job that issues many small kernels. A saturating
load beside a 3D reconstruction job took its throughput from about 1.1-1.5 frames/s to 0.13, roughly **90% slower**, and it
recovered the moment the load stopped. Memory is a second risk: the model held 25-33 GB of the 46 GB, so a job that needs more than
the rest can run out of memory in the seconds before the model is unloaded. Keep the footprint small enough that the owner's
usual job fits beside it.

## Setup

On the shared machine (as the account the controller logs in with):

```bash
# 1. a private Ollama, so nothing of the machine's own setup is touched. Same version as the rest of the fleet.
mkdir -p ~/llm/ollama ~/llm/models ~/llm/logs
tar --zstd -xf ollama-linux-amd64.tar.zst -C ~/llm/ollama          # from the Ollama releases page

# 2. its start script, on a port nothing else uses
cat > ~/llm/serve.sh <<'EOS'
#!/usr/bin/env bash
export OLLAMA_HOST=127.0.0.1:11705 OLLAMA_MODELS="$HOME/llm/models"
export OLLAMA_NUM_PARALLEL=2 OLLAMA_CONTEXT_LENGTH=262144 OLLAMA_KV_CACHE_TYPE=q8_0
export OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_KEEP_ALIVE=5m OLLAMA_NO_CLOUD=1
exec "$HOME/llm/ollama/bin/ollama" serve >>"$HOME/llm/logs/serve.log" 2>&1
EOS
chmod +x ~/llm/serve.sh
# 3. run it as a user service (add `loginctl enable-linger $USER`, with sudo, to start it at boot)
mkdir -p ~/.config/systemd/user && cat > ~/.config/systemd/user/llm-ollama.service <<'EOS'
[Service]
ExecStart=%h/llm/serve.sh
Restart=always
[Install]
WantedBy=default.target
EOS
systemctl --user daemon-reload && systemctl --user enable --now llm-ollama
```

Copy the model into `~/llm/models` (the same `manifests/` + `blobs/` layout as the library; `rsync -a` works). From the controller,
put the status check on the machine and turn the lane on:

```bash
minifleet router script | ssh shared-box 'cat > ~/llm/gpu_status.sh && chmod +x ~/llm/gpu_status.sh'
ssh shared-box 'touch ~/.minifleet-ok'
```

Then a tunnel from the controller to the machine's model server (the same kind `minifleet tunnels` writes for the Macs), and
the config:

```toml
[router.shared]
name = "lab-gpu"
port = 11716                     # the tunnel's port on the controller
model = "qwen4:35b-a3b"
slots = 2
context = 262144
ssh = "me@lab-gpu"
key = "~/.ssh/id_ed25519_shared"
first = false                    # true: first choice for big work whenever it is free; false: only overflow
```

`minifleet router status` shows its state: `free`, `busy`, `cooldown`, `off` or `unknown`.

## What can go wrong

- **An `authorized_keys` line with `restrict` blocks the tunnel.** `restrict` turns off port forwarding, and the symptom is
  `administratively prohibited` in the tunnel's log. Allow it for the one port only:
  `from="CONTROLLER_IP",restrict,port-forwarding,permitopen="127.0.0.1:11705" ssh-ed25519 AAAA...`. An established tunnel keeps the old
  rules, so restart it after the change.
- **A stopped model server can show up as a stranger.** A runner that was just killed stays in the GPU's process list as
  `[ollama] <defunct>` for a moment. `gpu_status.sh` ignores defunct processes; a check that doesn't will put the lane into a
  5-minute cooldown for no reason.
- **Memory headroom is yours to size.** The router can't know what the owner's next job needs. Measure the job's peak, and leave that
  much free beside the model.
- **The status check needs `nvidia-smi` and `ps` for the account it logs in as.** It reports only that account's view of other users'
  processes if the system hides them (`hidepid`).
- **Nothing is encrypted or authenticated beyond SSH.** The model server listens on `127.0.0.1` of the shared machine only.
