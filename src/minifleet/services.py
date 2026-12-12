"""systemd user services on the controller: one SSH tunnel per node, the router, the monitor.

`minifleet services install` writes the unit files with this installation's Python and config path, so
nothing in them is hard-coded. Run `loginctl enable-linger $USER` once so they start at boot without a login.
"""

from __future__ import annotations

import glob
import os
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request

from minifleet.config import Config

UNIT_DIR = os.path.expanduser("~/.config/systemd/user")
TUNNEL = "minifleet-tunnel@{}.service"
ROUTER = "minifleet-router.service"
POOL = ROUTER  # the router replaced the pool (0.2); the old name still works in code
OLD_POOL = "minifleet-pool.service"
MONITOR = "minifleet-monitor.service"


def systemctl(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, check=check)


def unit_texts(cfg: Config) -> dict[str, str]:
    ssh = shutil.which("ssh") or "/usr/bin/ssh"
    py = shlex.quote(sys.executable)
    conf = shlex.quote(cfg.path)
    tunnels = os.path.join(cfg.state_dir, "tunnels")
    return {
        "minifleet-tunnel@.service": f"""[Unit]
Description=minifleet: SSH tunnel to the model server on node %i (settings in {tunnels}/%i.env)
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile={tunnels}/%i.env
ExecStart={ssh} -i ${{KEY}} -o IdentitiesOnly=yes -o BatchMode=yes -o ExitOnForwardFailure=yes \\
  -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -N -L 127.0.0.1:${{LPORT}}:127.0.0.1:${{RPORT}} ${{TARGET}}
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
""",
        ROUTER: f"""[Unit]
Description=minifleet: router, one OpenAI-compatible address for every machine
After=network-online.target

[Service]
ExecStart={py} -m minifleet --config {conf} router serve
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
""",
        MONITOR: f"""[Unit]
Description=minifleet: fleet monitor (status page and history)
After=network-online.target

[Service]
ExecStart={py} -m minifleet --config {conf} monitor serve
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
""",
    }


def install_units(cfg: Config) -> list[str]:
    os.makedirs(UNIT_DIR, exist_ok=True)
    written = []
    for name, text in unit_texts(cfg).items():
        path = os.path.join(UNIT_DIR, name)
        with open(path, "w") as f:
            f.write(text)
        written.append(path)
    old = os.path.join(UNIT_DIR, OLD_POOL)
    if os.path.exists(old):  # 0.1 installs: the router took over the pool's address, so retire the old unit
        systemctl("disable", "--now", OLD_POOL)
        os.remove(old)
    systemctl("daemon-reload")
    return written


def _answers(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/version", timeout=2) as r:
            return b"version" in r.read()
    except OSError:
        return False


def tunnels(cfg: Config) -> bool:
    """Write one env file per node, (re)start its tunnel service, and stop tunnels for nodes no longer listed."""
    tdir = os.path.join(cfg.state_dir, "tunnels")
    os.makedirs(tdir, exist_ok=True)
    if not os.path.exists(os.path.join(UNIT_DIR, "minifleet-tunnel@.service")):
        install_units(cfg)
    for old in glob.glob(os.path.join(tdir, "*.env")):
        name = os.path.basename(old)[:-4]
        if name not in cfg.nodes:
            systemctl("disable", "--now", TUNNEL.format(name))
            os.remove(old)
            print(f"{name}: no longer in the config, tunnel stopped")
    ok = True
    for name, n in cfg.nodes.items():
        with open(os.path.join(tdir, f"{name}.env"), "w") as f:
            f.write(f'KEY={n["key"]}\nTARGET={n["user"]}@{n["host"]}\nLPORT={n["local_port"]}\nRPORT={cfg.remote_port}\n')
        unit = TUNNEL.format(name)
        systemctl("enable", unit)
        r = systemctl("restart", unit)
        if r.returncode:
            ok = False
            print(f"{name}: could not start {unit}: {r.stderr.strip()[:200]}")
            continue
        up = False
        for _ in range(15):
            if _answers(n["local_port"]):
                up = True
                break
            time.sleep(1)
        ok = ok and up
        print(f"{name}: 127.0.0.1:{n['local_port']} -> {name}:{cfg.remote_port} {'answers' if up else 'NOT answering'}")
    return ok


def control(unit: str, action: str) -> bool:
    """start / stop / restart a service (start and restart also enable it at boot)."""
    if not os.path.exists(os.path.join(UNIT_DIR, unit)):
        print(f"{unit} is not installed yet: run `minifleet services install` first")
        return False
    if action == "stop":
        systemctl("stop", unit)
        print(f"{unit} stopped (it starts again at boot; `systemctl --user disable {unit}` to prevent that)")
        return True
    systemctl("enable", unit)
    r = systemctl("restart", unit)
    if r.returncode:
        print(f"{unit} failed to start: {r.stderr.strip()[:300]}\nsee: journalctl --user -u {unit} -n 50")
        return False
    return True


def is_active(unit: str) -> str:
    return systemctl("is-active", unit).stdout.strip() or "unknown"
