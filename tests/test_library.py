import json
import os

import pytest

from minifleet import library


@pytest.mark.parametrize("model,rel", [
    ("gpt-oss:20b", "manifests/registry.ollama.ai/library/gpt-oss/20b"),
    ("qwen3", "manifests/registry.ollama.ai/library/qwen3/latest"),
    ("someone/coder:7b-q4", "manifests/registry.ollama.ai/someone/coder/7b-q4"),
    ("hf.co/org/repo-GGUF:Q4_K_M", "manifests/hf.co/org/repo-GGUF/Q4_K_M"),
    ("localhost:5000/team/model:v1", "manifests/localhost:5000/team/model/v1"),
])
def test_manifest_rel(model, rel):
    assert library.manifest_rel(model) == rel
    assert library.display_name(rel) == (model if ":" in model else model + ":latest")


@pytest.mark.parametrize("bad", ["", "a/b/c/d", "../x", "x:..", "x:a/b", "x:", "./y"])
def test_manifest_rel_rejects(bad):
    with pytest.raises(ValueError):
        library.manifest_rel(bad)


def make_library(root, model="gpt-oss:20b", complete=True):
    layers = [{"digest": "sha256:" + "a" * 64, "size": 5}, {"digest": "sha256:" + "b" * 64, "size": 3}]
    manifest = {"config": {"digest": "sha256:" + "c" * 64, "size": 2}, "layers": layers}
    rel = library.manifest_rel(model)
    os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
    with open(os.path.join(root, rel), "w") as f:
        json.dump(manifest, f)
    os.makedirs(os.path.join(root, "blobs"), exist_ok=True)
    for digest, size in (("a", 5), ("b", 3), ("c", 2)):
        if complete or digest != "b":
            with open(os.path.join(root, "blobs", "sha256-" + digest * 64), "wb") as f:
                f.write(b"x" * size)
    return rel


def test_load_and_list(tmp_path):
    rel = make_library(str(tmp_path))
    got_rel, blobs = library.load(str(tmp_path), "gpt-oss:20b")
    assert got_rel == rel
    assert blobs == {"sha256-" + "a" * 64: 5, "sha256-" + "b" * 64: 3, "sha256-" + "c" * 64: 2}
    assert library.models(str(tmp_path)) == [("gpt-oss:20b", 10, True)]


def test_list_flags_incomplete(tmp_path):
    make_library(str(tmp_path), complete=False)
    assert library.models(str(tmp_path)) == [("gpt-oss:20b", 10, False)]


def test_load_missing_model(tmp_path):
    with pytest.raises(FileNotFoundError, match="not in the library"):
        library.load(str(tmp_path), "nothing:here")
