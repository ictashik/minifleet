# Changelog

All notable changes to minifleet are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed
- The router gave a node back after the client had already seen the end of the reply, so a request that
  followed at once could find the node busy. It is now released first.

### Documentation
- Field notes from a day of measuring the pool under load: Ollama ignores `max_completion_tokens`; how to pair
  a request with its timings in the server logs; reading is 4-16% of busy time; the agent's own prompt is about
  7,500 tokens.
- New FAQ: vLLM or Ollama, and splitting reading from writing across machines.

## [0.1.0] - 2026-12-11

First public release, extracted from a working five-Mac setup.

### Added
- `minifleet` command: `init`, `status`, `library`, `node-setup`, `install`, `stage`, `evict`, `restart`, `clean`,
  `tunnels`, `services install`, `pool`, `monitor`, `skill`, `new`.
- Router with sticky conversations keyed on the session header plus the first user message, least-busy and
  model-aware choice, and failover.
- Hash-checked model staging from an Ollama-format library, with a free-disk reserve and an optional rate cap.
- Node kit: pinned Ollama, start-at-boot and keep-alive cron jobs, nightly log trimming.
- One-time macOS settings script for always-on nodes.
- Fleet monitor with 30 days of history, cards and table views, phone layout, and a demo mode.
- Project template and `SKILL.md` generator for opencode.
