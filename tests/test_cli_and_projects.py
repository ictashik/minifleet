import json
import os

import pytest

from minifleet import cli
from minifleet.projects import new_project, write_skill
from minifleet.remote import CLEAN, ENSURE, SERVE, fill
from minifleet.services import unit_texts


def read(path):
    with open(path) as f:
        return f.read()


def test_help_and_version(capsys):
    assert cli.main([]) == 0
    assert "stage" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert "minifleet 0." in capsys.readouterr().out


def test_init_writes_once(tmp_path, capsys):
    path = str(tmp_path / "conf" / "fleet.toml")
    assert cli.main(["--config", path, "init"]) == 0
    assert os.path.exists(path)
    assert cli.main(["--config", path, "init"]) == 1  # never overwrites


def test_missing_config_is_a_clear_error(tmp_path, capsys):
    assert cli.main(["--config", str(tmp_path / "nope.toml"), "status"]) == 2
    assert "minifleet init" in capsys.readouterr().err


def test_new_project(cfg, monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(k, v)
    msg = new_project(cfg, "demo-app")
    dest = os.path.join(cfg.projects_dir, "demo-app")
    assert msg == f"created {dest}"
    oc = json.loads(read(os.path.join(dest, "opencode.json")))  # valid JSON after filling in
    assert oc["provider"]["macpool"]["options"]["baseURL"] == "http://127.0.0.1:11720/v1"
    assert oc["agent"]["mac-helper"]["model"] == "macpool/gpt-oss:20b"
    assert oc["provider"]["macpool"]["models"]["gpt-oss:20b"]["limit"]["context"] == 65536
    assert os.path.exists(os.path.join(dest, ".gitignore"))
    for root, _, files in os.walk(dest):
        if ".git" in root.split(os.sep):
            continue
        for f in files:
            assert "@" + "NAME@" not in read(os.path.join(root, f))
    with pytest.raises(FileExistsError):
        new_project(cfg, "demo-app")
    with pytest.raises(ValueError):
        new_project(cfg, "Bad Name")


def test_skill(cfg):
    msg = write_skill(cfg, {"mini-01": "gpt-oss:20b", "mini-02": "gpt-oss:20b", "mini-11": ""})
    assert "1 model(s)" in msg
    text = read(cfg.skill_path)
    assert "`gpt-oss:20b` on 2 node(s): mini-01, mini-02" in text
    assert "@" not in text.replace("@ai-sdk", "")


def test_node_scripts_are_filled(cfg):
    for script in (SERVE, ENSURE, CLEAN):
        out = fill(cfg, script)
        assert "@" not in out.replace("$@", "")
    assert "OLLAMA_HOST=127.0.0.1:11703" in fill(cfg, SERVE)
    assert '[ "0" = 1 ]' in fill(cfg, CLEAN)  # caches and Trash are left alone by default


def test_units_use_this_python_and_config(cfg):
    units = unit_texts(cfg)
    assert f"--config {cfg.path} router serve" in units["minifleet-router.service"]
    assert "${KEY}" in units["minifleet-tunnel@.service"] and "%i.env" in units["minifleet-tunnel@.service"]


def test_installing_units_retires_the_old_pool_unit(cfg, tmp_path, monkeypatch):
    from minifleet import services

    monkeypatch.setattr(services, "UNIT_DIR", str(tmp_path))
    calls = []
    monkeypatch.setattr(services, "systemctl", lambda *a, **k: calls.append(a))
    old = tmp_path / "minifleet-pool.service"
    old.write_text("[Unit]\nDescription=the 0.1 pool\n")
    services.install_units(cfg)
    assert not old.exists() and (tmp_path / "minifleet-router.service").exists()
    assert ("disable", "--now", "minifleet-pool.service") in calls


def test_router_script_prints_the_shared_machine_check(capsys):
    assert cli.main(["router", "script"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("#!/usr/bin/env bash") and "foreign=" in out and "<defunct>" in out

