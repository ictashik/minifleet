"""The model library on the controller: an Ollama model store (manifests + blobs).

A model is pulled from the internet once, into the library, and copied over the LAN to the nodes from there.
The library can be a store of its own, or an existing Ollama store such as ~/.ollama/models.
"""

from __future__ import annotations

import json
import os
import re

DEFAULT_HOST, DEFAULT_NAMESPACE = "registry.ollama.ai", "library"
_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*(:[0-9]+)?")  # a registry may have a port
_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def manifest_rel(model: str) -> str:
    """'gpt-oss:20b' -> 'manifests/registry.ollama.ai/library/gpt-oss/20b' (Ollama's on-disk layout).

    Also handles 'namespace/model:tag' and 'host/namespace/model:tag' (for example hf.co/org/repo:Q4_K_M).
    """
    parts = model.split("/")
    last, sep, tag = parts[-1].partition(":")
    parts[-1], tag = last, (tag if sep else "latest")
    if len(parts) == 1:
        parts = [DEFAULT_HOST, DEFAULT_NAMESPACE, *parts]
    elif len(parts) == 2:
        parts = [DEFAULT_HOST, *parts]
    ok = (len(parts) == 3 and _HOST.fullmatch(parts[0]) and all(_PART.fullmatch(p) for p in parts[1:])
          and not any(p in (".", "..") for p in parts) and _TAG.fullmatch(tag))
    if not ok:
        raise ValueError(f"not a model name Ollama would accept: {model!r}")
    return "manifests/" + "/".join([*parts, tag])


def display_name(rel: str) -> str:
    """The inverse of manifest_rel: the short name Ollama shows for a manifest path."""
    host, ns, name, tag = rel.split("/")[-4:]
    if host == DEFAULT_HOST:
        return f"{name}:{tag}" if ns == DEFAULT_NAMESPACE else f"{ns}/{name}:{tag}"
    return f"{host}/{ns}/{name}:{tag}"


def blobs(manifest: dict) -> dict[str, int]:
    """{blob file name: size} for every layer and the config of a manifest."""
    return {layer["digest"].replace(":", "-"): int(layer["size"]) for layer in [*manifest["layers"], manifest["config"]]}


def load(library: str, model: str) -> tuple[str, dict[str, int]]:
    rel = manifest_rel(model)
    path = os.path.join(library, rel)
    if not os.path.exists(path):
        raise FileNotFoundError(f"{model} is not in the library ({library}). See: minifleet library")
    with open(path) as f:
        return rel, blobs(json.load(f))


def models(library: str) -> list[tuple[str, int, bool]]:
    """Every model in the library: (name, total bytes, all blob files present)."""
    root = os.path.join(library, "manifests")
    out = []
    for dirpath, _, files in os.walk(root):
        for f in files:
            path = os.path.join(dirpath, f)
            try:
                with open(path) as fh:
                    b = blobs(json.load(fh))
            except (OSError, ValueError, KeyError, TypeError):
                continue
            rel = os.path.relpath(path, library)
            complete = all(os.path.getsize(os.path.join(library, "blobs", n)) == s
                           if os.path.exists(os.path.join(library, "blobs", n)) else False for n, s in b.items())
            out.append((display_name(rel), sum(b.values()), complete))
    return sorted(out)
