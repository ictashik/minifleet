"""`minifleet replay`: measure what your servers actually did, from their own logs.

Ollama logs one HTTP line per request and its llama-server runner logs the timings of the same request separately. Reading
both gives every request's size, speed and queue wait, and from those the numbers that decide how to route: how much of the
busy time is reading prompts and how much is writing answers, how big the prompts are, how many answers run past the limit
you meant to allow, and how many requests ran at once.

Traps the pairing avoids (see docs/lessons.md): a model preload is a POST too, the HTTP line can come before the runner's own
lines, durations above a minute are rounded to 10 seconds, and one unmatched line must not shift every pair after it.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import re
import sys

PROMPT_EVAL = re.compile(r"print_timing: id +\d+ \| task (\d+) \| prompt eval time = +([\d.]+) ms / +(\d+) tokens")
EVAL = re.compile(r"print_timing: id +\d+ \| task (\d+) \| +eval time = +([\d.]+) ms / +(\d+) tokens")
RELEASE = re.compile(r"release: id +\d+ \| task (\d+) \| stop processing: n_tokens = (\d+)")
GIN = re.compile(r'\[GIN\] (\d{4})/(\d\d)/(\d\d) - (\d\d):(\d\d):(\d\d) \| (\d+) \| +([^|]+?) \| +[^|]+ \| (\w+) +"([^"]+)"')
UNITS = {"µs": 1e-6, "ms": 1e-3, "s": 1, "m": 60, "h": 3600}


def go_duration(text: str) -> float:
    """Seconds in a Go duration such as '34.687µs', '22.58s', '1m10s'."""
    return sum(float(v) * UNITS[u] for v, u in re.findall(r"([\d.]+)(µs|ms|h|m|s)", text))


def _consistent(task: dict, http: dict) -> bool:
    """A request cannot have computed for longer than it lasted (Go rounds long durations to 10 s, hence the slack)."""
    if "read_ms" not in task or "write_ms" not in task:
        return True  # nothing to check against
    busy = (task["read_ms"] + task["write_ms"]) / 1000
    return busy <= http["duration"] + (6 if http["duration"] >= 59 else 1.5) + 0.03 * http["duration"]


def align(tasks: list[dict], https: list[dict], band: int = 60) -> list[tuple[dict, dict]]:
    """Match the runner's finished tasks with the HTTP lines, both in completion order, allowing unmatched entries on either side.

    One line that has no partner (a request cut off before it finished, a log that starts mid-request) would otherwise shift every
    pair after it. This finds the matching with the fewest impossible pairs by dynamic programming over a band around the diagonal.
    """
    n, m, skip, inf = len(tasks), len(https), 1.5, float("inf")
    cost = [{} for _ in range(n + 1)]  # cost[i][j]: best total for the first i tasks and first j http lines
    back = [{} for _ in range(n + 1)]
    cost[0][0] = 0.0
    for i in range(n + 1):
        lo, hi = max(0, i - band), min(m, i + band)
        for j in range(lo, hi + 1):
            if i == 0 and j == 0:
                continue
            best, how = inf, ""
            if i and j and (j - 1) in cost[i - 1]:
                c = cost[i - 1][j - 1] + (0.0 if _consistent(tasks[i - 1], https[j - 1]) else 1.0)
                best, how = c, "pair"
            if i and j in cost[i - 1] and cost[i - 1][j] + skip < best:
                best, how = cost[i - 1][j] + skip, "skip_task"
            if j and (j - 1) in cost[i] and cost[i][j - 1] + skip < best:
                best, how = cost[i][j - 1] + skip, "skip_http"
            if how:
                cost[i][j], back[i][j] = best, how
    if m not in cost[n]:  # the sequences differ by more than the band: fall back to pairing in order
        return list(zip(tasks, https, strict=False))
    pairs, i, j = [], n, m
    while i or j:
        how = back[i][j]
        if how == "pair":
            pairs.append((tasks[i - 1], https[j - 1]))
            i, j = i - 1, j - 1
        elif how == "skip_task":
            i -= 1
        else:
            j -= 1
    return pairs[::-1]


def parse_log(lines, tz_hours: float = 0.0) -> list[dict]:
    """Chat requests with their timings, in completion order. tz_hours is the log's offset from UTC."""
    shift = dt.timedelta(hours=tz_hours)
    pending: dict[int, dict] = collections.defaultdict(dict)
    tasks: list[dict] = []
    https: list[dict] = []
    for line in lines:
        if m := PROMPT_EVAL.search(line):
            pending[int(m.group(1))].update(read_ms=float(m.group(2)), read_tokens=int(m.group(3)))
        elif m := EVAL.search(line):
            pending[int(m.group(1))].update(write_ms=float(m.group(2)), write_tokens=int(m.group(3)))
        elif m := RELEASE.search(line):
            task = pending.pop(int(m.group(1)), {})
            task["context"] = int(m.group(2))
            tasks.append(task)
        elif m := GIN.search(line):
            if m.group(9) != "POST":
                continue  # a preload is a POST too, so match on every POST and filter afterwards
            y, mo, d, h, mi, s = (int(x) for x in m.group(1, 2, 3, 4, 5, 6))
            https.append({"end": dt.datetime(y, mo, d, h, mi, s) - shift, "duration": go_duration(m.group(8)), "path": m.group(10)})
    out = [{"end": g["end"], "duration": g["duration"], "path": g["path"], **t} for t, g in align(tasks, https)]
    return [r for r in out if "chat/completions" in r["path"] and "read_ms" in r and "write_ms" in r]


def summarize(records: list[dict], since: dt.datetime | None = None, until: dt.datetime | None = None, output_limit: int = 8000) -> dict:
    recs = [r for r in records if (not since or r["end"] >= since) and (not until or r["end"] < until)]
    if not recs:
        return {"requests": 0}
    for r in recs:
        r["busy_s"] = (r["read_ms"] + r["write_ms"]) / 1000
        r["prompt"] = max(r["context"] - r["write_tokens"], r["read_tokens"])
    reading = sum(r["read_ms"] for r in recs) / 1000
    writing = sum(r["write_ms"] for r in recs) / 1000
    busy_total = reading + writing
    prompts = sorted(r["prompt"] for r in recs)
    pick = lambda p: prompts[min(len(prompts) - 1, int(p * len(prompts)))]  # noqa: E731
    long_ones = [r for r in recs if r["write_tokens"] > output_limit]
    t0 = min(r["end"] - dt.timedelta(seconds=r["busy_s"]) for r in recs)
    t1 = max(r["end"] for r in recs)
    span = max(1, int((t1 - t0).total_seconds()) + 1)
    busy = [0] * (span + 1)
    for r in recs:
        a = int((r["end"] - dt.timedelta(seconds=r["busy_s"]) - t0).total_seconds())
        b = int((r["end"] - t0).total_seconds())
        for s in range(max(0, a), min(span, max(a + 1, b))):  # half-open: back-to-back requests are not "at once"
            busy[s] += 1
    top = max(busy)
    return {
        "requests": len(recs), "reading_h": reading / 3600, "writing_h": writing / 3600,
        "reading_share": reading / busy_total if busy_total else 0.0,
        "read_tokens": sum(r["read_tokens"] for r in recs), "write_tokens": sum(r["write_tokens"] for r in recs),
        "prompt_p50": pick(0.5), "prompt_p90": pick(0.9), "prompt_max": prompts[-1],
        "over_limit": len(long_ones), "over_limit_tokens": sum(r["write_tokens"] - output_limit for r in long_ones),
        "over_limit_share": sum(r["busy_s"] for r in long_ones) / busy_total if busy_total else 0.0,
        "longest_answer": max(r["write_tokens"] for r in recs), "output_limit": output_limit,
        "max_concurrent": top, "time_at_least": {k: sum(1 for x in busy if x >= k) / len(busy) for k in range(1, top + 1)},
    }  # fmt: skip


def render(name: str, s: dict) -> str:
    if not s["requests"]:
        return f"{name}: no chat requests in the window"
    lines = [
        f"{name}: {s['requests']} chat requests",
        f"  busy time: reading prompts {s['reading_h']:.1f} h ({100 * s['reading_share']:.1f}%), writing answers {s['writing_h']:.1f} h",
        f"  tokens: {s['read_tokens']:,} read (fresh, not from the cache), {s['write_tokens']:,} written",
        f"  prompt size: median {s['prompt_p50']:,}, 90th percentile {s['prompt_p90']:,}, largest {s['prompt_max']:,} tokens",
        f"  answers over {s['output_limit']:,} tokens: {s['over_limit']} ({s['over_limit_tokens']:,} tokens past the limit, "
        f"{100 * s['over_limit_share']:.0f}% of busy time); the longest wrote {s['longest_answer']:,}",
        "  at once: " + ", ".join(f"{k}+ for {100 * v:.1f}% of the time" for k, v in s["time_at_least"].items())
        + f" (most: {s['max_concurrent']})",
    ]  # fmt: skip
    return "\n".join(lines)


def parse_when(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    return dt.datetime.fromisoformat(text)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="minifleet replay", description=__doc__.split("\n\n")[0])
    p.add_argument("logs", nargs="+", metavar="LOG[@TZ]", help="an Ollama server log; add its UTC offset in hours after @ (serve.log@+5.5)")
    p.add_argument("--since", metavar="ISO", help="start of the window, UTC, e.g. 2026-12-11T06:00")
    p.add_argument("--until", metavar="ISO", help="end of the window, UTC")
    p.add_argument("--output-limit", type=int, default=8000, metavar="N", help="count answers longer than this many tokens (default 8000)")
    args = p.parse_args(argv)
    since, until = parse_when(args.since), parse_when(args.until)
    for spec in args.logs:
        path, _, tz = spec.partition("@")
        try:
            with open(path, errors="replace") as f:
                records = parse_log(f, float(tz) if tz else 0.0)
        except OSError as e:
            print(f"{path}: {e.strerror}", file=sys.stderr)
            return 1
        print(render(path, summarize(records, since, until, args.output_limit)))
    return 0
