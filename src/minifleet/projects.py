"""New projects wired to the pool (`minifleet new`), and the skill file for coding agents (`minifleet skill`)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time

from minifleet.config import Config

DATA = os.path.join(os.path.dirname(__file__), "data")
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,48}")


def substitutions(cfg: Config, name: str) -> dict[str, str]:
    return {
        "@NAME@": name,
        "@DATE@": time.strftime("%Y-%m-%d"),
        "@POOL_URL@": cfg.pool_url,
        "@POOL_MODEL@": cfg.pool_model,
        "@POOL_CONTEXT@": str(cfg.context),
        "@MAIN_URL@": cfg.main_url,
        "@MAIN_MODEL@": cfg.main_model,
        "@MAIN_CONTEXT@": str(cfg.main_context),
        "@NODES@": str(max(1, len(cfg.nodes))),
        "@SKILL@": cfg.skill_path,
    }


def render(text: str, subs: dict[str, str], json_file: bool = False) -> str:
    for k, v in subs.items():
        text = text.replace(k, json.dumps(v)[1:-1] if json_file else v)
    return text


def new_project(cfg: Config, name: str) -> str:
    if not NAME.fullmatch(name):
        raise ValueError("project names use lowercase letters, digits, '-' and '_' (up to 49 characters)")
    dest = os.path.join(cfg.projects_dir, name)
    if os.path.exists(dest):
        raise FileExistsError(f"{dest} already exists; pick another name")
    src = cfg.project_template or os.path.join(DATA, "project")
    subs = substitutions(cfg, name)
    for root, _, files in os.walk(src):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), src)
            out = os.path.join(dest, ".gitignore" if rel == "gitignore" else rel)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(os.path.join(root, f)) as fh:
                text = render(fh.read(), subs, json_file=f.endswith(".json"))
            with open(out, "w") as fh:
                fh.write(text)
    git = ["git", "-C", dest]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    r = subprocess.run([*git, "commit", "-q", "-m", f"Project {name} created from the minifleet template"],
                       capture_output=True, text=True)
    if r.returncode:
        return f"created {dest} (files are staged but not committed: {r.stderr.strip()[:160]})"
    return f"created {dest}"


def write_skill(cfg: Config, staged: dict[str, str]) -> str:
    """Fill the skill template from the config and what is staged on each node ({node: 'model model ...'})."""
    models = sorted({m for s in staged.values() for m in s.split()})
    lines = []
    for m in models:
        on = [n for n, s in staged.items() if m in s.split()]
        note = (cfg.models.get(m) or {}).get("notes", "")
        lines.append(f"- `{m}` on {len(on)} node(s): {', '.join(on)}. {note}".rstrip())
    machines = [f"- **{h['name']}**: {h['hw']}{' · ' + h['role'] if h.get('role') else ''}"
                for h in cfg.monitor_hosts if h["group"] != "macs"]
    machines.append(f"- **Mac pool**: {len(cfg.nodes)} node(s) ({', '.join(cfg.nodes) or 'none yet'}), "
                    f"one job per node, behind the router at {cfg.pool_url}")
    path = cfg.skill_template or os.path.join(DATA, "SKILL.template.md")
    with open(path) as f:
        text = f.read()
    text = (text.replace("@MODELS@", "\n".join(lines) or "- (no model staged right now)")
            .replace("@MACHINES@", "\n".join(machines))
            .replace("@NODES@", str(len(cfg.nodes)))
            .replace("@POOL_URL@", cfg.pool_url)
            .replace("@CONFIG@", cfg.path)
            .replace("@DATE@", time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())))
    os.makedirs(cfg.state_dir, exist_ok=True)
    with open(cfg.skill_path, "w") as f:
        f.write(text)
    return f"wrote {cfg.skill_path} ({len(models)} model(s) staged)"
