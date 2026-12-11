"""What the controller does to the nodes: install the kit, stage and evict models, restart, clean, status."""

from __future__ import annotations

import concurrent.futures as cf
import json
import os
import shlex
import subprocess
import time
import urllib.request

from minifleet import library
from minifleet.config import Config
from minifleet.remote import CLEAN, CRON_TAG, ENSURE, SERVE, STATUS, Node, fill, ssh_opts


def each(cfg: Config, names: list[str], fn, *args) -> bool:
    """Run fn(node, *args) on all the named nodes at once and print each result as it finishes."""
    ok = True
    with cf.ThreadPoolExecutor(max(1, len(names))) as ex:
        futs = {ex.submit(fn, Node(cfg, n), *args): n for n in names}
        for f in cf.as_completed(futs):
            try:
                print(f"{futs[f]}: {f.result()}", flush=True)
            except Exception as e:  # report it and keep going with the other nodes
                ok = False
                print(f"{futs[f]}: FAILED: {e}", flush=True)
    return ok


def wait_server(node: Node, secs: int = 40) -> str:
    port = node.cfg.remote_port
    for _ in range(secs):
        rc, out, _ = node.run(f"/usr/bin/curl -s -m 2 127.0.0.1:{port}/api/version", timeout=20)
        if rc == 0 and '"version"' in out:
            return json.loads(out)["version"]
        time.sleep(1)
    raise RuntimeError(f"server did not come up (see ~/{node.dir}/logs/serve.log on the node)")


def restart_server(node: Node) -> None:
    node.run(f'pkill -f "$HOME/{node.dir}/bin/ollama serve"; sleep 2; bash ~/{node.dir}/ensure.sh')


# ---------------------------------------------------------------------------------------------- install
def install(node: Node) -> str:
    cfg, d, port = node.cfg, node.dir, node.cfg.remote_port
    if not cfg.kit or not os.path.exists(cfg.kit):
        raise RuntimeError(f"kit not found: {cfg.kit or '(defaults.kit is not set)'}")
    rc, out, err = node.run('printf "%s\\n%s\\n" "$HOME" "$(uname -s)"', timeout=60)
    if rc:
        raise RuntimeError(f"can't reach the node: {err[:200]}")
    home, system = (out.splitlines() + ["", ""])[:2]
    if system != "Darwin":
        raise RuntimeError(f"nodes must run macOS; this one reports {system or 'nothing'}")
    _, out, _ = node.run(f"ps -o command= -p $(lsof -nP -t -iTCP:{port} -sTCP:LISTEN 2>/dev/null | head -1) 2>/dev/null")
    if out and f"/{d}/bin/ollama" not in out:
        raise RuntimeError(f"port {port} is used by another program: {out.splitlines()[-1][:80]}. Stop it first.")
    node.run(f"mkdir -p ~/{d}/bin ~/{d}/models ~/{d}/logs")
    node.copy(cfg.kit, f"{d}/kit.tgz")
    rc, ver, err = node.run(f'pkill -f "$HOME/{d}/bin/ollama serve"; sleep 1; cd ~/{d} && rm -rf bin && mkdir bin && '
                            "tar -xzf kit.tgz -C bin && rm -f kit.tgz && bin/ollama --version 2>&1 | tail -1")
    if rc:
        raise RuntimeError(f"unpacking the kit failed: {err[:200]}")
    if cfg.macmon and os.path.exists(cfg.macmon):  # optional sensor reader for the monitor (no admin rights needed)
        node.copy(cfg.macmon, f"{d}/macmon.tgz")
        node.run(f"cd ~/{d} && tar -xzf macmon.tgz -C bin macmon 2>/dev/null; rm -f macmon.tgz")
    for name, body in (("serve.sh", SERVE), ("ensure.sh", ENSURE), ("clean.sh", CLEAN)):
        rc, _, err = node.run(f"cat > ~/{d}/{name} && chmod +x ~/{d}/{name}", data=fill(cfg, body))
        if rc:
            raise RuntimeError(f"writing {name} failed: {err[:200]}")
    lines = [f"@reboot /bin/bash {home}/{d}/ensure.sh {CRON_TAG}",
             f"*/5 * * * * /bin/bash {home}/{d}/ensure.sh {CRON_TAG}",
             f"30 3 * * * /bin/bash {home}/{d}/clean.sh {CRON_TAG}"]
    tag = shlex.quote(CRON_TAG + "$")
    rc, out, err = node.run(f"( crontab -l 2>/dev/null | grep -v {tag} ; printf '%s\\n' {shlex.quote(chr(10).join(lines))} )"
                            f" | crontab - && crontab -l | grep -c {tag}")
    if rc or out.strip() != "3":
        raise RuntimeError(f"installing the cron jobs failed: {err[:200]} {out[:80]}")
    node.run(f"bash ~/{d}/ensure.sh")
    return f"kit {ver.split()[-1] if ver else '?'} installed, cron jobs: 3, server {wait_server(node)} on 127.0.0.1:{port}"


# ---------------------------------------------------------------------------------------------- stage
def _sha_ok(line: str) -> str | None:
    """'<hex>  sha256-<hex>' -> the file name if the hash matches the name, else None."""
    parts = line.split()
    return parts[1] if len(parts) == 2 and "sha256-" + parts[0] == parts[1] else None


def stage(node: Node, model: str) -> str:
    """Copy one model from the library, remove every other model, restart and test.

    Safe against partial copies: files already on the node count only if their hash matches their name, new
    files land in a holding folder and are hash-checked before they move into place, and the model's manifest
    goes in last, so a half-staged model is never advertised by the server.
    """
    cfg, d, port = node.cfg, node.dir, node.cfg.remote_port
    rel, want = library.load(cfg.library, model)
    rc, out, err = node.run(f"mkdir -p ~/{d}/models/blobs ~/{d}/models/manifests; cd ~/{d}/models && "
                            "find manifests -type f; for f in blobs/sha256-*; do [ -e \"$f\" ] && stat -f 'BLOB %N %z' \"$f\"; done; "
                            "df -k /System/Volumes/Data | awk 'NR==2{print \"FREE\", $4}'")
    if rc:
        raise RuntimeError(err[:200])
    have, manifests, free_kb = {}, [], 0
    for line in out.splitlines():
        if line.startswith("BLOB "):
            _, path, size = line.split()
            have[os.path.basename(path)] = int(size)
        elif line.startswith("FREE "):
            free_kb = int(line.split()[1])
        elif line.startswith("manifests/"):
            manifests.append(line)
    # 1. files that look present are trusted only if their hash matches their name
    present = [b for b, s in want.items() if have.get(b) == s]
    if present:
        _, out, _ = node.run(f"cd ~/{d}/models/blobs && LC_ALL=C shasum -a 256 " + " ".join(present))
        good = {_sha_ok(line) for line in out.splitlines()}
        present = [b for b in present if b in good]
    missing = [b for b in want if b not in present]
    need = sum(want[b] for b in missing)
    extra_blobs = [b for b in have if b not in present]  # other models, and bad or partial copies
    extra_manifests = [m for m in manifests if m != rel]
    freed = sum(have[b] for b in extra_blobs)
    if (free_kb * 1024 + freed - need) / 1e9 < cfg.disk_reserve_gb:
        raise RuntimeError(f"not enough disk: {free_kb / 1e6:.0f} GB free, need {need / 1e9:.1f} GB "
                           f"plus the {cfg.disk_reserve_gb:.0f} GB reserve")
    # 2. remove other models and bad files (exact names only); if anything must be copied, also take this model's
    #    own manifest out, so it is not advertised while incomplete. It goes back in last.
    if missing and rel in manifests:
        extra_manifests.append(rel)
    if extra_blobs or extra_manifests:
        files = [f"blobs/{b}" for b in extra_blobs] + extra_manifests
        node.run(f"cd ~/{d}/models && rm -f -- " + " ".join(shlex.quote(f) for f in files))
    # 3. copy what is missing into a holding folder, as one tar stream (rate-capped if the node sets max_mb_s)
    t0 = time.time()
    node.run(f"rm -rf ~/{d}/models/.incoming && mkdir -p ~/{d}/models/.incoming")
    files = [rel] + [f"blobs/{b}" for b in missing]
    cap = node.spec.get("max_mb_s")
    tar = subprocess.Popen(["tar", "-C", cfg.library, "-cf", "-", *files], stdout=subprocess.PIPE)
    dst = subprocess.Popen(["ssh", *ssh_opts(node.key), node.target,
                            "bash -c " + shlex.quote(f"tar -C ~/{d}/models/.incoming -xf - 2>/dev/null")],
                           stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    sent, start = 0, time.time()
    try:
        while chunk := tar.stdout.read(1 << 20):
            dst.stdin.write(chunk)
            sent += len(chunk)
            if cap:
                ahead = sent / (float(cap) * 1e6) - (time.time() - start)
                if ahead > 0:
                    time.sleep(ahead)
    except BrokenPipeError:
        pass
    finally:
        dst.stdin.close()
        tar.wait()
        dst.wait()
    if dst.returncode or tar.returncode:
        raise RuntimeError("copy failed")
    secs = time.time() - t0
    # 4. check the new files' hashes, then move them into place, manifest last
    if missing:
        rc, out, _ = node.run(f"cd ~/{d}/models/.incoming/blobs && LC_ALL=C shasum -a 256 " + " ".join(missing))
        lines = out.splitlines()
        bad = [line for line in lines if not _sha_ok(line)]
        if rc or bad or len(lines) != len(missing):
            raise RuntimeError(f"verification of the copied files failed: {bad[:2] or out[:200]}")
    rc, _, err = node.run(f"cd ~/{d}/models && mkdir -p blobs " + shlex.quote(os.path.dirname(rel)) +
                          (" && mv .incoming/blobs/sha256-* blobs/" if missing else "") +
                          f" && mv .incoming/{shlex.quote(rel)} {shlex.quote(rel)} && rm -rf .incoming")
    if rc:
        raise RuntimeError(f"moving the files into place failed: {err[:200]}")
    # 5. restart the server and test the model
    restart_server(node)
    wait_server(node)
    t1 = time.time()
    body = json.dumps({"model": model, "prompt": "Reply with OK.", "stream": False, "options": {"num_predict": 60}})
    rc, out, _ = node.run(f"/usr/bin/curl -s -m 300 127.0.0.1:{port}/api/generate -d {shlex.quote(body)}", timeout=400)
    reply = json.loads(out).get("response", "").strip() if rc == 0 and out.startswith("{") else f"error: {out[:120]}"
    _, ps, _ = node.run(f"/usr/bin/curl -s -m 5 127.0.0.1:{port}/api/ps")
    try:
        m = (json.loads(ps).get("models") or [{}])[0]
    except ValueError:
        m = {}
    gpu = 100 * m.get("size_vram", 0) / max(m.get("size", 1), 1)
    copied = f"copied {need / 1e9:.1f} GB in {secs:.0f}s" if missing else "already present"
    return (f"{model} staged ({copied}, verified), loaded in {time.time() - t1:.0f}s, "
            f"{gpu:.0f}% on GPU, context {m.get('context_length')}, test reply {reply[:20]!r}")


# ---------------------------------------------------------------------------------------------- the rest
def evict(node: Node) -> str:
    d = node.dir
    node.run(f"rm -rf ~/{d}/models/manifests ~/{d}/models/blobs; mkdir -p ~/{d}/models/blobs ~/{d}/models/manifests")
    restart_server(node)
    wait_server(node)
    _, out, _ = node.run("df -h /System/Volumes/Data | awk 'NR==2{print $4}'")
    return f"no models staged, server running, {out} free"


def restart(node: Node) -> str:
    restart_server(node)
    return f"server {wait_server(node)} running"


def clean(node: Node) -> str:
    rc, out, err = node.run(f"bash ~/{node.dir}/clean.sh && tail -1 ~/{node.dir}/logs/health.log")
    if rc:
        raise RuntimeError(err[:200] or "clean.sh failed (was the kit installed?)")
    return out


def _local_answers(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/version", timeout=3) as r:
            return b"version" in r.read()
    except OSError:
        return False


def status_one(node: Node) -> dict:
    try:
        rc, out, err = node.run("bash -s", data=fill(node.cfg, STATUS), timeout=60)
    except subprocess.TimeoutExpired:
        return {"error": "timed out"}
    if rc:
        return {"error": (err or "unreachable")[:60]}
    kv = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    try:
        kv["ver"] = json.loads(kv.get("ver") or "{}").get("version", "down")
    except ValueError:
        kv["ver"] = "down"
    try:
        loaded = json.loads(kv.get("ps") or "{}").get("models") or []
        kv["loaded"] = ", ".join(f'{x["name"]} ({100 * x["size_vram"] / x["size"]:.0f}% GPU, ctx {x["context_length"]})'
                                 for x in loaded) or "none"
    except (ValueError, KeyError, ZeroDivisionError, TypeError):
        kv["loaded"] = "?"
    lp = node.spec["local_port"]
    kv["tunnel"] = f":{lp} ok" if _local_answers(lp) else f":{lp} DOWN"
    return kv


def status_all(cfg: Config) -> dict[str, dict]:
    names = list(cfg.nodes)
    with cf.ThreadPoolExecutor(max(1, len(names))) as ex:
        return dict(zip(names, ex.map(lambda n: status_one(Node(cfg, n)), names), strict=True))


def print_status(cfg: Config) -> bool:
    res = status_all(cfg)
    w = max([len(n) for n in res] + [4])
    print(f"{'node':{w}} {'up':16} {'free':>6} {'mem':>5} {'server':8} {'cron':4} {'tunnel':12} {'staged':16} loaded")
    ok = True
    for n, r in res.items():
        if "error" in r:
            ok = False
            print(f"{n:{w}} UNREACHABLE: {r['error']}")
            continue
        print(f"{n:{w}} {r.get('up', '?')[:16]:16} {r.get('free', '?'):>6} {r.get('mem', '?'):>5} {r['ver']:8} "
              f"{r.get('cron', '?'):4} {r['tunnel']:12} {r.get('staged', '').strip() or 'none':16} {r['loaded']}")
    return ok
