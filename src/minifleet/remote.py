"""SSH to the nodes, and the small scripts that `minifleet install` puts on each one."""

from __future__ import annotations

import shlex
import subprocess

from minifleet.config import Config

CRON_TAG = "# minifleet"


def ssh_opts(key: str) -> list[str]:
    return ["-i", key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "LogLevel=ERROR", "-o", "ServerAliveInterval=30"]


class Node:
    """One Mac in [nodes]. All remote commands run under bash (the macOS login shell is zsh,
    which treats an unmatched * as an error)."""

    def __init__(self, cfg: Config, name: str):
        self.cfg, self.name, self.spec = cfg, name, cfg.nodes[name]
        self.key = self.spec["key"]
        self.dir = cfg.remote_dir

    @property
    def target(self) -> str:
        return f'{self.spec["user"]}@{self.spec["host"]}'

    def scp_target(self, remote_path: str) -> str:
        host = self.spec["host"]
        host = f"[{host}]" if ":" in host else host
        return f'{self.spec["user"]}@{host}:{remote_path}'

    def run(self, cmd: str, data: str | bytes | None = None, timeout: int = 900) -> tuple[int, str, str]:
        binary = isinstance(data, bytes)
        p = subprocess.run(["ssh", *ssh_opts(self.key), self.target, "bash -c " + shlex.quote(cmd)], input=data,
                           capture_output=True, timeout=timeout, text=not binary)
        out = p.stdout.decode(errors="replace") if binary else p.stdout
        err = p.stderr.decode(errors="replace") if binary else p.stderr
        return p.returncode, out.strip(), err.strip()

    def copy(self, local: str, remote_path: str) -> None:
        p = subprocess.run(["scp", "-q", *ssh_opts(self.key), local, self.scp_target(remote_path)],
                           capture_output=True, text=True)
        if p.returncode:
            raise RuntimeError(f"copying {local} failed: {p.stderr.strip()[:200]}")


def fill(cfg: Config, script: str) -> str:
    return (script.replace("@PORT@", str(cfg.remote_port)).replace("@CTX@", str(cfg.context))
            .replace("@DIR@", cfg.remote_dir).replace("@PARALLEL@", str(cfg.num_parallel))
            .replace("@CLEAN_CACHES@", "1" if cfg.clean_caches else "0")
            .replace("@EXTRA_ENV@", "".join(f"export {k}={shlex.quote(v)}\n" for k, v in cfg.serve_env.items())))


SERVE = """#!/bin/bash
# Model server for minifleet. Written by `minifleet install`: change the controller's config instead of this file.
export OLLAMA_HOST=127.0.0.1:@PORT@
export OLLAMA_MODELS="$HOME/@DIR@/models"
export OLLAMA_CONTEXT_LENGTH=@CTX@
export OLLAMA_NUM_PARALLEL=@PARALLEL@
export OLLAMA_MAX_LOADED_MODELS=1
export OLLAMA_KEEP_ALIVE=-1
export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_NOPRUNE=1
export OLLAMA_NO_CLOUD=1
@EXTRA_ENV@exec "$HOME/@DIR@/bin/ollama" serve >> "$HOME/@DIR@/logs/serve.log" 2>&1
"""

ENSURE = """#!/bin/bash
# Starts the model server if it is not answering. Run by cron at boot and every 5 minutes.
ok() { /usr/bin/curl -s -m 3 http://127.0.0.1:@PORT@/api/version >/dev/null; }
ok && exit 0
if pgrep -f "$HOME/@DIR@/bin/ollama serve" >/dev/null; then sleep 20; ok && exit 0; pkill -f "$HOME/@DIR@/bin/ollama serve"; sleep 2; fi
nohup /bin/bash "$HOME/@DIR@/serve.sh" >/dev/null 2>&1 < /dev/null &
echo "$(date '+%F %T') started the server" >> "$HOME/@DIR@/logs/ensure.log"
"""

CLEAN = """#!/bin/bash
# Nightly upkeep, run by cron at 03:30: trim the server logs and record free disk.
# With clean_caches_and_trash = true in the controller's config, it also clears old caches and empties the Trash
# (meant for Macs that do nothing but serve models).
L="$HOME/@DIR@/logs"
for f in "$L/serve.log" "$L/ensure.log"; do
  [ -f "$f" ] && [ "$(stat -f %z "$f")" -gt 52428800 ] && cp "$f" "$f.1" && : > "$f"
done
if [ "@CLEAN_CACHES@" = 1 ]; then
  find "$HOME/Library/Caches" -mindepth 1 -maxdepth 1 -mtime +2 -exec rm -rf {} + 2>/dev/null
  find "$HOME/Library/Logs" -mindepth 1 -type f -mtime +7 -delete 2>/dev/null
  find "$HOME/.Trash" -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null
fi
echo "$(date '+%F %T') free $(df -h /System/Volumes/Data | awk 'NR==2{print $4}')" >> "$L/health.log"
tail -n 400 "$L/health.log" > "$L/health.tmp" && mv "$L/health.tmp" "$L/health.log"
"""

STATUS = """printf 'up=%s\\n' "$(uptime | sed 's/.*up //;s/,  *[0-9]* user.*//')"
printf 'free=%s\\n' "$(df -h /System/Volumes/Data | awk 'NR==2{print $4}')"
printf 'mem=%s\\n' "$(memory_pressure 2>/dev/null | awk '/free percentage/{print $5}')"
printf 'ver=%s\\n' "$(/usr/bin/curl -s -m 3 127.0.0.1:@PORT@/api/version)"
printf 'ps=%s\\n' "$(/usr/bin/curl -s -m 3 127.0.0.1:@PORT@/api/ps)"
printf 'staged=%s\\n' "$(/usr/bin/curl -s -m 3 127.0.0.1:@PORT@/api/tags | grep -o '"name":"[^"]*"' | cut -d'"' -f4 | tr '\\n' ' ')"
printf 'cron=%s\\n' "$(crontab -l 2>/dev/null | grep -c '# minifleet$')"
"""
