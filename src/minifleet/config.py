"""The inventory: one TOML file that every command reads.

Looked up in this order: the --config option, $MINIFLEET_CONFIG, ~/.config/minifleet/fleet.toml.
See src/minifleet/data/fleet.example.toml for every setting, with comments.
"""

from __future__ import annotations

import os
import re
import tomllib

ENV_VAR = "MINIFLEET_CONFIG"
DEFAULT_PATH = "~/.config/minifleet/fleet.toml"

ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
SAFE_USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
SAFE_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:%-]{0,252}")  # host name, IPv4 or IPv6 (no brackets)
KINDS = ("local", "linux", "mac")


class ConfigError(Exception):
    """The config file is missing or has a mistake. The message says which."""


def config_path(explicit: str | None = None) -> str:
    return os.path.abspath(os.path.expanduser(explicit or os.environ.get(ENV_VAR) or DEFAULT_PATH))


def _path(p: str | None) -> str | None:
    return os.path.abspath(os.path.expanduser(p)) if p else None


def _listen(value: str, what: str) -> tuple[str, int]:
    host, sep, port = str(value).rpartition(":")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise ConfigError(f"{what} must look like 127.0.0.1:11720, got {value!r}")
    return host, int(port)


def _ssh_target(value: str, what: str) -> str:
    user, sep, host = str(value).partition("@")
    if not sep or not SAFE_USER.fullmatch(user) or not SAFE_HOST.fullmatch(host):
        raise ConfigError(f"{what} must look like account@host, got {value!r}")
    return value


class Config:
    """Every setting, with defaults filled in. Build it with load(), or Config(dict) in tests."""

    def __init__(self, data: dict, path: str = "<memory>"):
        self.path = path
        self.raw = data
        d = data.get("defaults", {})
        self.key = _path(d.get("key", "~/.ssh/id_ed25519"))
        self.state_dir = _path(d.get("state_dir", "~/.local/share/minifleet"))
        self.library = _path(d.get("library") or os.path.join(self.state_dir, "library"))
        self.kit = _path(d.get("kit"))
        self.macmon = _path(d.get("macmon"))
        self.remote_dir = str(d.get("remote_dir", "llm"))
        if not SAFE_NAME.fullmatch(self.remote_dir):
            raise ConfigError("defaults.remote_dir must be a plain folder name such as 'llm'")
        self.remote_port = int(d.get("remote_port", 11703))
        self.context = int(d.get("context", 65536))
        self.num_parallel = int(d.get("num_parallel", 1))
        self.disk_reserve_gb = float(d.get("disk_reserve_gb", 40))
        self.clean_caches = bool(d.get("clean_caches_and_trash", False))
        self.serve_env: dict[str, str] = {}
        for k, v in (d.get("serve_env") or {}).items():
            if not ENV_NAME.fullmatch(str(k)):
                raise ConfigError(f"defaults.serve_env: {k!r} is not an environment variable name")
            self.serve_env[str(k)] = str(v)
        self.pool_host, self.pool_port = _listen(d.get("pool_listen", "127.0.0.1:11720"), "defaults.pool_listen")

        base = int(d.get("tunnel_base_port", 11711))
        self.nodes: dict[str, dict] = {}
        for i, (name, n) in enumerate((data.get("nodes") or {}).items()):
            if not SAFE_NAME.fullmatch(name):
                raise ConfigError(f"node name {name!r}: use letters, digits, '.', '_' and '-'")
            for field in ("host", "user"):
                if not n.get(field):
                    raise ConfigError(f"nodes.{name} needs a {field}")
            if not SAFE_HOST.fullmatch(str(n["host"])) or not SAFE_USER.fullmatch(str(n["user"])):
                raise ConfigError(f"nodes.{name}: host or user has characters that are not allowed")
            self.nodes[name] = {
                "host": str(n["host"]),
                "user": str(n["user"]),
                "local_port": int(n.get("local_port", base + i)),
                "key": _path(n.get("key")) or self.key,
                "hw": n.get("hw", "Mac"),
                "role": n.get("role", "helper pool"),
                "link": n.get("link"),
                "max_mb_s": n.get("max_mb_s"),
            }
        ports = [n["local_port"] for n in self.nodes.values()] + [self.pool_port]
        if len(ports) != len(set(ports)):
            raise ConfigError("two nodes (or a node and the pool) use the same local port; set local_port explicitly")

        self.models: dict[str, dict] = data.get("models") or {}
        self.router_raw: dict = data.get("router") or {}  # read by router.settings(), which says what is wrong with it

        m = data.get("monitor") or {}
        self.monitor_host, self.monitor_port = _listen(m.get("listen", "127.0.0.1:8099"), "monitor.listen")
        self.monitor_interval = max(5, int(m.get("interval_seconds", 30)))
        self.monitor_retention_days = max(1, int(m.get("retention_days", 30)))
        self.monitor_db = _path(m.get("db") or os.path.join(self.state_dir, "monitor.db"))
        pool_addr = "127.0.0.1" if self.pool_host in ("0.0.0.0", "::", "") else self.pool_host
        self.pool_status_url = m.get("pool_status_url", f"http://{pool_addr}:{self.pool_port}/pool/status")
        self.router_status_url = m.get("router_status_url", f"http://{pool_addr}:{self.pool_port}/router/status?recent=60")
        self.monitor_hosts: list[dict] = []
        for i, h in enumerate(m.get("host") or []):
            name, kind = h.get("name"), h.get("kind", "linux")
            if not name or not SAFE_NAME.fullmatch(str(name)):
                raise ConfigError(f"monitor.host #{i + 1} needs a name made of letters, digits, '.', '_' and '-'")
            if kind not in KINDS:
                raise ConfigError(f"monitor.host {name}: kind must be one of {', '.join(KINDS)}")
            entry = {"name": name, "group": h.get("group", "servers"), "hw": h.get("hw", ""), "role": h.get("role", ""),
                     "kind": kind, "model_port": int(h.get("model_port", 0))}
            if kind != "local":
                entry["ssh"] = _ssh_target(h.get("ssh", ""), f"monitor.host {name}: ssh")
                entry["key"] = _path(h.get("key")) or self.key
            self.monitor_hosts.append(entry)
        for name, n in self.nodes.items():
            self.monitor_hosts.append({"name": name, "group": "macs", "hw": n["hw"], "role": n["role"], "kind": "mac",
                                       "ssh": f'{n["user"]}@{n["host"]}', "key": n["key"],
                                       "model_port": self.remote_port})
        names = [h["name"] for h in self.monitor_hosts]
        if len(names) != len(set(names)):
            raise ConfigError("a monitor.host has the same name as a node or another host")

        p = data.get("projects") or {}
        self.projects_dir = _path(p.get("dir", "~/projects"))
        self.project_template = _path(p.get("template"))
        self.main_url = p.get("main_url", "http://127.0.0.1:11434/v1")
        self.main_model = p.get("main_model", "qwen3-coder:30b")
        self.main_context = int(p.get("main_context", 131072))
        self.pool_model = p.get("pool_model", "gpt-oss:20b")
        self.skill_template = _path((data.get("skill") or {}).get("template"))

    # ------------------------------------------------------------------ derived values
    @property
    def pool_url(self) -> str:
        addr = "127.0.0.1" if self.pool_host in ("0.0.0.0", "::", "") else self.pool_host
        return f"http://{addr}:{self.pool_port}/v1"

    @property
    def log_dir(self) -> str:
        return os.path.join(self.state_dir, "logs")

    @property
    def skill_path(self) -> str:
        return os.path.join(self.state_dir, "SKILL.md")

    def resolve_nodes(self, names: list[str] | None) -> list[str]:
        """'all' or nothing means every node. Otherwise full names, or a number/suffix that picks exactly one node."""
        if not names or names == ["all"]:
            return list(self.nodes)
        out = []
        for x in names:
            if x in self.nodes:
                hits = [x]
            elif x.isdigit():
                hits = [n for n in self.nodes if (m := re.search(r"(\d+)$", n)) and int(m.group(1)) == int(x)]
            else:
                hits = [n for n in self.nodes if n.endswith(x)]
            if not hits:
                raise ConfigError(f"unknown node {x!r}. Known: {', '.join(self.nodes) or '(none)'}")
            if len(hits) > 1:
                raise ConfigError(f"{x!r} matches several nodes ({', '.join(hits)}); use the full name")
            if hits[0] not in out:
                out.append(hits[0])
        return out


def load(explicit: str | None = None) -> Config:
    path = config_path(explicit)
    if not os.path.exists(path):
        raise ConfigError(f"no config file at {path}. Create one with `minifleet init`, or point ${ENV_VAR} at yours.")
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None
    return Config(data, path)
