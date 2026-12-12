# Agents

minifleet's agent side was built around [opencode](https://opencode.ai). The main agent runs on the controller's
model, and the Mac pool appears to it as a subagent called `mac-helper`. Nothing here is specific to opencode
except the config format: the router is plain OpenAI-compatible HTTP.

## A new project: `minifleet new NAME`

This creates `~/projects/NAME` (set `[projects] dir`) from the built-in template and makes a first git commit:

| File | Purpose |
|---|---|
| `opencode.json` | Only local providers: your main model (`[projects] main_url`, `main_model`) and the pool. Defines `mac-helper` |
| `AGENTS.md` | The agent's rules: stay local, take small verified steps, never loosen tests, and how and when to use helpers |
| `PROGRESS.md` | Now / plan / questions for the owner / done log. The agent keeps it current |
| `docs/BRIEF.md` | What you want built, written in the first session from a short interview |
| `docs/DECISIONS.md` | One dated line per decision |

Then:

```text
cd ~/projects/NAME && opencode
> Read AGENTS.md. I want to build <your idea in a few sentences>. Interview me first.
```

The agent asks up to five questions, writes the brief and a plan of 3 to 8 milestones, and waits for "go".
After that, each session starts with "Read AGENTS.md and PROGRESS.md and continue."

In the reference setup's smoke test, a fresh project went from `minifleet new` to an approved brief, a plan, two
kinds of helpers working at once, 8 passing tests and a commit in about five and a half minutes.

To use your own template, set `[projects] template = "~/my-template"`. Files are copied with `@NAME@`, `@DATE@`,
`@POOL_URL@`, `@POOL_MODEL@`, `@POOL_CONTEXT@`, `@MAIN_URL@`, `@MAIN_MODEL@`, `@MAIN_CONTEXT@`, `@NODES@` and
`@SKILL@` filled in. A file named `gitignore` becomes `.gitignore`.

## Main agent and subagents through the router

The router takes the **main agent's** requests too, so it can keep the big machine's slots for it and see the whole
load. That is two providers that point at the same router, one per path:

```json
{
  "model": "router-main/qwen4",
  "small_model": "router-main/qwen4",
  "provider": {
    "router-main": { "npm": "@ai-sdk/openai-compatible", "name": "Router: main agent",
      "options": { "baseURL": "http://127.0.0.1:11720/main/v1" },
      "models": { "qwen4": { "name": "Qwen4 (main)", "tool_call": true, "reasoning": true,
                             "limit": { "context": 262144, "output": 20000 } } } },
    "router-sub": { "npm": "@ai-sdk/openai-compatible", "name": "Router: helpers",
      "options": { "baseURL": "http://127.0.0.1:11720/sub/v1" },
      "models": { "qwen4": { "name": "Qwen4 (helpers)", "tool_call": true, "reasoning": true,
                             "limit": { "context": 131072, "output": 8000 } } } }
  },
  "agent": { "mac-helper": { "mode": "subagent", "model": "router-sub/qwen4", "description": "..." } }
}
```

`qwen4` is whatever you set as `[router] model`. Use a smaller context limit for the helper provider than for the main
one: a helper that grows past what a Mac can hold moves to the big lane, and a lower limit makes opencode compact it
before it holds a big slot for long. See [routing](routing.md) for what the router does with each role.

## An existing project

Add the pool provider and the subagent to its `opencode.json`:

```json
{
  "provider": {
    "macpool": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Mac mini pool (minifleet router)",
      "options": { "baseURL": "http://127.0.0.1:11720/v1" },
      "models": {
        "gpt-oss:20b": { "name": "gpt-oss 20B (Mac pool)", "tool_call": true, "reasoning": true,
                         "limit": { "context": 65536, "output": 8000 } }
      }
    }
  },
  "agent": {
    "mac-helper": {
      "mode": "subagent",
      "model": "macpool/gpt-oss:20b",
      "description": "Slower helpers on a pool of Mac minis (one job per Mac, about 45k tokens each, reads slowly). Small, checkable jobs with under about 20 KB of reading."
    }
  }
}
```

Then add a line to its `AGENTS.md`: "Before delegating, read `~/.local/share/minifleet/SKILL.md`."

## SKILL.md: `minifleet skill`

This writes `<state_dir>/SKILL.md` from [a template](../src/minifleet/data/SKILL.template.md), the config and
what is staged on each Mac right now. It tells agents:
- which machines and helpers exist, how fast they are, and how much they can read;
- which jobs suit a helper (small and checkable, with a clear finish line) and which don't;
- what every brief must contain: the goal, the exact files to edit and read, a command that proves the job is
  done, a limit of 40 tool calls, and a report of 15 lines or fewer;
- that **a helper's report is a claim, not a result**: re-run its proving command, and redo the job smaller if
  the report reads like a plan;
- never to SSH into the nodes or run `minifleet` commands, except read-only status.

Run it again after staging a different model. To change the wording, copy the template and set
`[skill] template`.

## What the rules are based on

These came out of watching a 20B helper model work for a larger agent:

- **Small briefs win.** A Mac reads about 300 tokens/s, so a 30k-token brief takes about two minutes before the
  first word is written. Keep a job's reading under about 20 KB of source.
- **Helpers run out of room quietly.** When a helper's context fills up, its final message often looks like a
  plan ("Draft…", "Next move…") instead of a result, and the files it describes may not exist. Hence:
  verify, never trust the report alone.
- **Dispatch first.** A main agent that says "the helper is working on it" before making the subagent call
  sometimes never makes it. Sending helper jobs out early, then doing its own part, avoids that.
- **One writer per file.** Two agents editing one file at the same time lose work.
