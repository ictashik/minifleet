# Contributing

Thanks for your interest. minifleet is small on purpose, and these notes help keep it that way.

## Ground rules

- **No runtime dependencies.** Everything uses the Python standard library (3.11+). Development tools (pytest,
  ruff) are fine.
- **Nothing on the nodes beyond `~/<remote_dir>` and the tagged cron lines.** Anything that needs admin rights
  belongs in `macos-node-setup.sh`, which the owner reads and runs once.
- **Fail safe.** Commands that delete things act on exact names, check first, and say what they did.
- **Keep the controller's services bound to 127.0.0.1 by default.** They have no authentication.

## Development

```bash
git clone https://github.com/ictashik/minifleet && cd minifleet
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
ruff check .
pytest
minifleet monitor demo        # the dashboard with made-up data, at http://127.0.0.1:8099
```

The tests need no Macs. The router is tested against fake Ollama servers, and the monitor against recorded
readings and its demo data. If you change code that runs on the nodes (`remote.py`, `nodes.py`, the scripts in
`monitor.py`), say in the pull request which macOS and Ollama versions you tried it on.

## Pull requests

- One topic per pull request, with tests for behaviour changes.
- Update `CHANGELOG.md` under an "Unreleased" heading.
- For the dashboard, include a screenshot from `minifleet monitor demo`. Never use a screenshot of your own
  fleet: it shows host names and addresses.
