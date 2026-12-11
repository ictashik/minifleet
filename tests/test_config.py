import os

import pytest

from minifleet.config import Config, ConfigError, load


def test_defaults_and_port_numbering(cfg):
    assert cfg.remote_port == 11703
    assert cfg.pool_port == 11720
    assert cfg.nodes["mini-01"]["local_port"] == 11711
    assert cfg.nodes["mini-02"]["local_port"] == 11712
    assert cfg.nodes["mini-11"]["local_port"] == 12011  # explicit wins
    assert cfg.nodes["mini-01"]["key"] == os.path.expanduser("~/.ssh/test_key")
    assert cfg.pool_url == "http://127.0.0.1:11720/v1"
    assert cfg.library.endswith(os.path.join("state", "library"))


def test_monitor_hosts_include_every_node(cfg):
    names = [h["name"] for h in cfg.monitor_hosts]
    assert names == ["controller", "mini-01", "mini-02", "mini-11"]
    mac = cfg.monitor_hosts[1]
    assert mac["kind"] == "mac" and mac["ssh"] == "llm@192.0.2.1" and mac["model_port"] == 11703


@pytest.mark.parametrize("given,expected", [
    (None, ["mini-01", "mini-02", "mini-11"]),
    (["all"], ["mini-01", "mini-02", "mini-11"]),
    (["1"], ["mini-01"]),
    (["01", "mini-02"], ["mini-01", "mini-02"]),
    (["11"], ["mini-11"]),
    (["-02"], ["mini-02"]),
])
def test_resolve_nodes(cfg, given, expected):
    assert cfg.resolve_nodes(given) == expected


@pytest.mark.parametrize("bad", [["7"], ["nope"], ["mini-0"]])
def test_resolve_nodes_rejects_unknown_or_ambiguous(cfg, bad):
    with pytest.raises(ConfigError):
        cfg.resolve_nodes(bad)


@pytest.mark.parametrize("patch", [
    {"nodes": {"bad name": {"host": "h", "user": "u"}}},
    {"nodes": {"a": {"host": "h; rm -rf /", "user": "u"}}},
    {"nodes": {"a": {"user": "u"}}},
    {"defaults": {"remote_dir": "../escape"}},
    {"defaults": {"pool_listen": "11720"}},
    {"nodes": {"a": {"host": "h", "user": "u", "local_port": 11720}}},
    {"monitor": {"host": [{"name": "x", "kind": "windows"}]}},
    {"monitor": {"host": [{"name": "x", "kind": "linux", "ssh": "no-at-sign"}]}},
    {"monitor": {"host": [{"name": "a", "kind": "local"}]}, "nodes": {"a": {"host": "h", "user": "u"}}},
])
def test_rejects_mistakes(patch):
    with pytest.raises(ConfigError):
        Config(patch)


def test_example_config_loads():
    example = os.path.join(os.path.dirname(__file__), "..", "src", "minifleet", "data", "fleet.example.toml")
    cfg = load(example)
    assert list(cfg.nodes) == ["mini-01", "mini-02", "mini-03"]
    assert cfg.monitor_hosts[0]["name"] == "controller"


def test_missing_config_says_what_to_do(tmp_path):
    with pytest.raises(ConfigError, match="minifleet init"):
        load(str(tmp_path / "absent.toml"))
