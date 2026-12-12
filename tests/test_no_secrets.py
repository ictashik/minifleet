"""A guard against committing secrets: private keys, access tokens, and real-looking SSH public keys."""

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache", "dist", "build"}
SKIP_SUFFIX = (".png", ".jpg", ".gif", ".ico", ".pyc", ".db", ".whl", ".gz")
PATTERNS = {
    "a private key": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "a GitHub token": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}\b"),
    "an API key": re.compile(r"\bsk-[A-Za-z0-9]{32,}\b|\bAKIA[0-9A-Z]{16}\b|\bxox[bpas]-[A-Za-z0-9-]{20,}\b"),
    "an SSH public key (use a placeholder such as AAAA...)": re.compile(r"ssh-(?:ed25519|rsa) AAAA[0-9A-Za-z+/]{40,}"),
    "a password": re.compile(r"(?i)\bpassword\s*[:=]\s*['\"][^'\"<>{}$]{6,}['\"]"),
}


def tracked_files():
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if not name.endswith(SKIP_SUFFIX) and name != "test_no_secrets.py":
                yield os.path.join(base, name)


def test_no_secrets_in_the_tree():
    found = []
    for path in tracked_files():
        try:
            with open(path, errors="strict") as f:
                text = f.read()
        except (UnicodeDecodeError, OSError):
            continue
        for what, rx in PATTERNS.items():
            if rx.search(text):
                found.append(f"{os.path.relpath(path, ROOT)}: looks like {what}")
    assert not found, "\n".join(found)


def test_every_example_project_has_a_brief_and_a_six_step_plan():
    base = os.path.join(ROOT, "examples", "projects")
    for name in sorted(os.listdir(base)):
        with open(os.path.join(base, name, "BRIEF.md")) as f:
            brief = f.read()
        with open(os.path.join(base, name, "PROGRESS.md")) as f:
            plan = f.read()
        assert "## Done when" in brief and "## Must have" in brief, name
        assert plan.count("- [ ] M") == 6 and "- [x]" not in plan, name
