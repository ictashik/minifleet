# Skill: using the local helper models

Generated @DATE@ by `minifleet skill` from `@CONFIG@`. Don't edit this file by hand: it is rewritten every
time. To change the wording, copy the template, point `[skill] template` at your copy, and run `minifleet skill`.

## What exists

Machines:
@MACHINES@

Helpers your coding agent can call as **subagents** (opencode, in projects created with `minifleet new`):

| Helper | Where | Speed (gpt-oss 20B on an M4 Mac mini, 24 GB) | Working room | At once |
|---|---|---|---|---|
| `mac-helper` | the Mac pool, one job per Mac | writes ~25 tokens/s, reads ~300 tokens/s | ~45k tokens | up to @NODES@ jobs |

Models staged on the Macs right now:
@MODELS@

A `mac-helper` job runs on one Mac from start to finish (the router pins each conversation to a Mac).
Several jobs started together are spread over different Macs.

## When to use a helper

Use one for **small, checkable jobs with a clear finish line**:
- write tests for one module;
- fix one function;
- write a small script or tool;
- summarise a few files;
- run a test suite and report the result.

Don't use one for:
- work that needs judgement across many files;
- anything involving secrets, credentials, or personal data. Never send such data to any helper.

Size: keep a job's total reading under about **20 KB of source**. A Mac reads a 30k-token prompt in about
2 minutes, so a big brief costs more time than it saves.

## How to brief a helper

Every brief contains:
1. the goal, in one or two sentences;
2. the exact files it may edit, and the files it should read;
3. the command that proves the job is done;
4. a timebox: at most 40 tool calls;
5. the report format: 15 lines or fewer, numbers first.

Never let two agents edit the same file.

**Dispatch first:** send helper jobs out in your first ten steps, then do your own part. Only say a helper
"is working" once the subagent call exists.

## Checking their work

**A helper's report is a claim, not a result.**
- Re-run its proving command yourself, and check that the files exist and contain what it says.
- If a report reads like a plan ("Draft", "Next move", a table of objectives), the helper ran out of room and
  its work may not exist. Redo the job with a smaller brief.
- Never commit on the strength of a report alone.

## Limits

- Up to @NODES@ `mac-helper` jobs at once.
- If a helper can't be reached, carry on yourself (or with a subagent on your own model) and tell the owner.
- Agents never SSH into the nodes, stage or remove models, restart servers, or run `minifleet` commands,
  except the read-only `minifleet status` and `minifleet router status`.

## Wiring a project by hand (owner)

`minifleet new NAME` does this for you. For an existing project, add the pool to its `opencode.json`:

```json
{
  "provider": {
    "macpool": { "npm": "@ai-sdk/openai-compatible", "name": "Mac mini pool",
      "options": { "baseURL": "@POOL_URL@" },
      "models": { "gpt-oss:20b": { "name": "gpt-oss 20B (Mac pool)", "tool_call": true, "reasoning": true,
        "limit": { "context": 65536, "output": 8000 } } } }
  },
  "agent": {
    "mac-helper": { "mode": "subagent", "model": "macpool/gpt-oss:20b",
      "description": "Slower helpers on a pool of Mac minis (one job per Mac, about 45k tokens each, reads slowly). Small, checkable jobs with under about 20 KB of reading." }
  }
}
```

Then add a line to the project's `AGENTS.md`: "Before delegating, read this skill file."
