import datetime as dt

import pytest

from minifleet import cli, replay


def task(n, read_ms, read_tokens, write_ms, write_tokens, context):
    return [
        f"slot print_timing: id  0 | task {n} | prompt eval time = {read_ms:10.2f} ms / {read_tokens:5d} tokens (  1.00 ms per token)",
        f"slot print_timing: id  0 | task {n} |        eval time = {write_ms:10.2f} ms / {write_tokens:5d} tokens ( 40.00 ms per token)",
        f"slot      release: id  0 | task {n} | stop processing: n_tokens = {context}, truncated = 0",
    ]


def http(when, duration, path="/v1/chat/completions"):
    return f'[GIN] 2026/12/11 - {when} | 200 | {duration:>8} |       127.0.0.1 | POST     "{path}"'


def test_go_durations():
    assert replay.go_duration("22.58s") == pytest.approx(22.58)
    assert replay.go_duration("1m10s") == 70
    assert replay.go_duration("2m0s") == 120
    assert replay.go_duration("146.833µs") == pytest.approx(0.000146833)


def test_a_model_preload_does_not_shift_every_later_pair():
    lines = [*task(0, 540, 71, 1150, 32, 102), http("07:55:47", "3.07s", "/api/generate"),
             *task(34, 17383, 7166, 2857, 74, 7239), http("08:16:32", "20.31s"),
             *task(123, 1060, 349, 1477, 39, 7586), http("08:16:35", "2.61s")]  # fmt: skip
    recs = replay.parse_log(lines)
    assert [r["read_tokens"] for r in recs] == [7166, 349]  # the preload is dropped, nothing is paired with the wrong request
    assert [r["duration"] for r in recs] == [20.31, 2.61]


def test_the_http_line_may_come_before_the_runners_own_lines():
    lines = [http("06:22:12", "19.71s"), *task(0, 1424, 513, 5508, 84, 596),
             http("06:22:14", "21.9s"), *task(2, 4946, 8828, 3257, 198, 9025)]  # fmt: skip
    recs = replay.parse_log(lines)
    assert [r["read_tokens"] for r in recs] == [513, 8828]


def test_timezone_offset_is_applied():
    lines = [*task(1, 1000, 100, 2000, 50, 150), http("11:30:00", "3s")]
    assert replay.parse_log(lines, tz_hours=5.5)[0]["end"] == dt.datetime(2026, 12, 11, 6, 0, 0)


def test_summary_splits_busy_time_and_counts_long_answers():
    lines = [*task(1, 10_000, 1000, 90_000, 2000, 5000), http("06:01:40", "100s"),   # 10 s reading, 90 s writing
             *task(2, 5_000, 500, 195_000, 12000, 14000), http("06:05:00", "200s")]  # a 12,000-token answer  # fmt: skip
    s = replay.summarize(replay.parse_log(lines), output_limit=8000)
    assert s["requests"] == 2
    assert s["reading_share"] == pytest.approx(15 / 300)
    assert s["over_limit"] == 1 and s["over_limit_tokens"] == 4000 and s["longest_answer"] == 12000
    assert s["over_limit_share"] == pytest.approx(200 / 300)
    assert s["prompt_max"] == 3000 and s["max_concurrent"] == 1  # prompt = context at the end minus tokens written


def test_overlapping_requests_count_as_concurrent():
    lines = [*task(1, 1000, 100, 59_000, 800, 900), http("06:01:00", "60s"), *task(2, 1000, 100, 59_000, 800, 900), http("06:01:10", "60s")]
    s = replay.summarize(replay.parse_log(lines))
    assert s["max_concurrent"] == 2 and 0 < s["time_at_least"][2] < s["time_at_least"][1] <= 1


def test_the_window_filters_requests():
    lines = [*task(1, 1000, 100, 2000, 50, 150), http("06:00:30", "3s"), *task(2, 1000, 100, 2000, 50, 150), http("09:00:30", "3s")]
    recs = replay.parse_log(lines)
    assert replay.summarize(recs, since=dt.datetime(2026, 12, 11, 8), until=dt.datetime(2026, 12, 11, 10))["requests"] == 1
    assert replay.summarize(recs, since=dt.datetime(2027, 1, 1))["requests"] == 0


def test_the_command_prints_a_report(tmp_path, capsys):
    log = tmp_path / "serve.log"
    log.write_text("\n".join([*task(1, 10_000, 1000, 90_000, 2000, 5000), http("06:01:40", "100s")]) + "\n")
    assert cli.main(["replay", f"{log}@0", "--output-limit", "1000"]) == 0
    out = capsys.readouterr().out
    assert "1 chat requests" in out and "reading prompts 0.0 h (10.0%)" in out and "answers over 1,000 tokens: 1" in out
    assert cli.main(["replay", str(tmp_path / "missing.log")]) == 1


def test_one_unmatched_line_does_not_shift_every_pair_after_it():
    """A task with no HTTP line (a cut-off request) at the start used to pair every later request with its neighbour's timings."""
    lines = task(0, 90_000, 9000, 9_000, 90, 9100)  # orphan: 99 s of compute, and no HTTP line for it
    expected = []
    for i, (read_tokens, secs) in enumerate([(100, 3), (200, 5), (300, 4), (400, 6), (500, 2), (600, 7)], start=1):
        lines += [*task(i, 200, read_tokens, secs * 1000 - 400, 10, read_tokens + 10), http(f"06:00:{10 + i:02d}", f"{secs}s")]
        expected.append(read_tokens)
    assert [r["read_tokens"] for r in replay.parse_log(lines)] == expected

