"""minifleet command line. Run `minifleet --help` for the list of commands."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.request

from minifleet import __version__
from minifleet.config import Config, ConfigError, config_path, load

DATA = os.path.join(os.path.dirname(__file__), "data")

EPILOG = """\
nodes: 'all' (the default), full names, or a number / suffix that matches one node (e.g. 3 for mini-03).
config: --config, else $MINIFLEET_CONFIG, else ~/.config/minifleet/fleet.toml.
docs: https://github.com/ictashik/minifleet
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="minifleet", epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
                                description="Run a few Apple Silicon Macs as a pool of local LLM helpers, from one Linux box.")
    p.add_argument("--config", metavar="PATH", help="the inventory file (fleet.toml)")
    p.add_argument("--version", action="version", version=f"minifleet {__version__}")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")

    sub.add_parser("init", help="write a commented example config to the config path (never overwrites)")
    sub.add_parser("status", help="health of every node: uptime, disk, memory, server, staged model, tunnel")
    sub.add_parser("library", help="models in the controller's library")
    for name, text in (("install", "install or update the kit on nodes: Ollama, start-at-boot and cleanup jobs"),
                       ("evict", "delete the staged models on nodes (the server keeps running, empty)"),
                       ("restart", "restart the model server on nodes"),
                       ("clean", "run the nightly cleanup now and show free disk"),
                       ("node-setup", "one-time macOS settings on nodes with sudo: never sleep, Spotlight off, "
                                      "no auto updates, weekly restart (asks for each node's admin password)")):
        sp = sub.add_parser(name, help=text)
        sp.add_argument("nodes", nargs="*", help="which nodes (default: all)")
    sp = sub.add_parser("stage", help="copy MODEL from the library to nodes, remove other models, verify, test")
    sp.add_argument("model")
    sp.add_argument("nodes", nargs="*", help="which nodes (default: all)")
    sub.add_parser("tunnels", help="start (or restart) one SSH tunnel service per node")
    sp = sub.add_parser("services", help="write the systemd user units (tunnels, router, monitor)")
    sp.add_argument("action", choices=["install"], nargs="?", default="install")
    for name, text in (("router", "the router: one OpenAI-compatible address for every machine, with a waiting line"),
                       ("pool", "alias of router (the name before 0.2)")):
        sp = sub.add_parser(name, help=text)
        sp.add_argument("action", choices=["status", "start", "stop", "restart", "serve", "script"], nargs="?", default="status",
                        help="script: print gpu_status.sh, the check the router runs on a [router.shared] machine")
    sp = sub.add_parser("replay", help="read server logs and measure reading vs writing, prompt sizes, long answers and concurrency")
    sp.add_argument("rest", nargs=argparse.REMAINDER)
    sp = sub.add_parser("monitor", help="the status page with history")
    sp.add_argument("action", choices=["status", "start", "stop", "restart", "serve", "demo"], nargs="?", default="status")
    sp.add_argument("--listen", metavar="HOST:PORT", help="override monitor.listen (serve and demo only)")
    sub.add_parser("skill", help="regenerate SKILL.md, the guide for coding agents, from the config and the nodes")
    sp = sub.add_parser("new", help="start a project wired to the pool, from the project template")
    sp.add_argument("name")
    return p


# ---------------------------------------------------------------------------------------------- commands
def cmd_init(args) -> int:
    path = config_path(args.config)
    if os.path.exists(path):
        print(f"{path} already exists; not touching it")
        return 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    shutil.copyfile(os.path.join(DATA, "fleet.example.toml"), path)
    print(f"wrote {path}\nedit it (nodes, kit, key), then: minifleet install")
    return 0


def cmd_library(cfg: Config) -> int:
    from minifleet import library

    found = library.models(cfg.library)
    if not found:
        print(f"no models in {cfg.library}\n"
              f"pull one with Ollama into it, e.g.: OLLAMA_MODELS={cfg.library} ollama serve, then ollama pull gpt-oss:20b")
        return 1
    for name, size, complete in found:
        print(f"{name:40} {size / 1e9:6.1f} GB{'' if complete else '  INCOMPLETE (blob files missing)'}")
    return 0


def cmd_node_setup(cfg: Config, names: list[str]) -> int:
    from minifleet.remote import Node, ssh_opts

    script, ok = os.path.join(DATA, "macos-node-setup.sh"), True
    for n in names:
        node = Node(cfg, n)
        print(f"== {n}: you will be asked for this Mac's admin password", flush=True)
        try:
            node.copy(script, "/tmp/minifleet-node-setup.sh")
        except RuntimeError as e:
            print(f"{n}: FAILED: {e}")
            ok = False
            continue
        r = subprocess.run(["ssh", "-t", *ssh_opts(node.key), node.target,
                            "sudo bash /tmp/minifleet-node-setup.sh; rc=$?; rm -f /tmp/minifleet-node-setup.sh; exit $rc"])
        ok = ok and r.returncode == 0
    return 0 if ok else 1


def router_status(cfg: Config) -> dict | None:
    host = "127.0.0.1" if cfg.pool_host in ("0.0.0.0", "::") else cfg.pool_host
    url = f"http://{host}:{cfg.pool_port}/router/status"
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return json.load(r)
    except (OSError, ValueError):
        return None


def cmd_router(cfg: Config, action: str) -> int:
    from minifleet import router, services

    if action == "serve":
        router.serve(cfg)
        return 0
    if action in ("start", "stop", "restart"):
        if not services.control(services.ROUTER, action):
            return 1
        if action == "stop":
            return 0
        import time

        for _ in range(20):
            if router_status(cfg):
                break
            time.sleep(0.5)
    st = router_status(cfg)
    if not st:
        print(f"the router is not answering on {cfg.pool_host}:{cfg.pool_port} (start it with: minifleet router start)")
        return 1
    running = len(st["active"]) - len(st["waiting"])
    print(f"router on {cfg.pool_url}: {len(st['waiting'])} waiting, {running} running, {st['conversations']} conversation(s) remembered")
    for n, b in st["backends"].items():
        state = f" [{b['state']}]" if b.get("state") else ""
        print(f"  {n:14} {'up' if b['up'] else 'DOWN':5}{state} server {b['version'] or '-':8} in progress {b['inflight']}/{b['slots']}, "
              f"served {b['served']}, pinned {b['pinned']}, models: {', '.join(b.get('models', [])) or 'none'}")
    if st["counts"]:
        print("  why requests went where: " + ", ".join(f"{k} {v}" for k, v in sorted(st["counts"].items())))
    return 0


def cmd_monitor(cfg: Config | None, action: str, listen: str | None) -> int:
    from minifleet import monitor, services
    from minifleet.config import _listen

    if action in ("serve", "demo"):
        if listen:
            host, port = _listen(listen, "--listen")
        elif cfg:
            host, port = cfg.monitor_host, cfg.monitor_port
        else:
            host, port = "127.0.0.1", 8099
        if action == "demo":
            from minifleet.demo import DemoSource

            monitor.serve(DemoSource(), host, port)
        else:
            monitor.serve(monitor.LiveSource(cfg), host, port)
        return 0
    if action in ("start", "stop", "restart") and not services.control(services.MONITOR, action):
        return 1
    shown = "127.0.0.1" if cfg.monitor_host in ("0.0.0.0", "::") else cfg.monitor_host
    print(f"monitor service: {services.is_active(services.MONITOR)}, page: http://{shown}:{cfg.monitor_port}/")
    return 0


def run(args) -> int:
    if args.cmd == "init":
        return cmd_init(args)
    if args.cmd in ("router", "pool") and args.action == "script":  # needs no config: pipe it to the shared machine
        with open(os.path.join(DATA, "gpu_status.sh")) as f:
            print(f.read(), end="")
        return 0
    if args.cmd == "replay":  # reads logs only: no config needed
        from minifleet import replay

        return replay.main(args.rest)
    if args.cmd == "monitor" and args.action == "demo":
        cfg = None
        try:
            cfg = load(args.config)
        except ConfigError:
            pass  # the demo needs no config
        return cmd_monitor(cfg, "demo", args.listen)

    cfg = load(args.config)
    if args.cmd == "status":
        from minifleet.nodes import print_status

        return 0 if print_status(cfg) else 1
    if args.cmd == "library":
        return cmd_library(cfg)
    if args.cmd in ("install", "evict", "restart", "clean", "stage"):
        from minifleet import nodes

        names = cfg.resolve_nodes(args.nodes)
        if not names:
            print("no nodes in the config ([nodes] section)")
            return 1
        if args.cmd == "stage":
            return 0 if nodes.each(cfg, names, nodes.stage, args.model) else 1
        return 0 if nodes.each(cfg, names, getattr(nodes, args.cmd)) else 1
    if args.cmd == "node-setup":
        return cmd_node_setup(cfg, cfg.resolve_nodes(args.nodes))
    if args.cmd == "tunnels":
        from minifleet import services

        return 0 if services.tunnels(cfg) else 1
    if args.cmd == "services":
        from minifleet import services

        for path in services.install_units(cfg):
            print(f"wrote {path}")
        print("next: minifleet tunnels && minifleet router start && minifleet monitor start\n"
              "so they also start at boot without a login: loginctl enable-linger $USER")
        return 0
    if args.cmd in ("router", "pool"):
        return cmd_router(cfg, args.action)
    if args.cmd == "monitor":
        return cmd_monitor(cfg, args.action, args.listen)
    if args.cmd == "skill":
        from minifleet.nodes import status_all
        from minifleet.projects import write_skill

        res = status_all(cfg)
        staged = {n: (r.get("staged") or "").strip() for n, r in res.items() if "error" not in r}
        print(write_skill(cfg, staged))
        return 0
    if args.cmd == "new":
        from minifleet.projects import new_project

        print(new_project(cfg, args.name))
        print(f"\nnext:\n  cd {os.path.join(cfg.projects_dir, args.name)} && opencode\n\nthen say:\n"
              "  Read AGENTS.md. I want to build <your idea in a few sentences>. Interview me first.")
        return 0
    raise AssertionError(args.cmd)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_help()
        return 0
    try:
        return run(args)
    except (ConfigError, ValueError, FileNotFoundError, FileExistsError) as e:
        print(f"minifleet: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
