# Field notes

Things that went wrong, or turned out differently than expected, while building the reference setup: one Linux
controller and five M4 Mac minis on a 10 GbE switch. Recorded in December 2026.

## A cheap switch slowed the whole controller

Two Macs with 10 GbE ports were cabled through an old 100 Mb/s switch, whose one uplink went to the 10G switch.

- **The obvious cost:** staging a 13.8 GB model to those Macs took **1,533 s** each, against 30–33 s for the
  Macs on the 10G switch.
- **The surprising cost:** copying to four Macs at once dropped the *total* to about 23 MB/s. The round-trip
  time to the *fast* Macs rose from about 0.3 ms to 22–28 ms, with heavy retransmissions. The likely cause is
  Ethernet flow control: the overloaded 100 Mb path sent pause frames that stalled the controller's 10G port
  for everyone.
- **Workaround, before the cable swap:** a per-node copy rate cap (`max_mb_s = 9`) and one-at-a-time copies to
  those Macs. That's why `max_mb_s` exists.
- **After moving the cables:** about 1,040 MB/s over SSH to every Mac. Staging to those two took 34 s, and four
  Macs at once shared about 1,170 MB/s with no stalls.

**Lesson:** if a node negotiates 100 Mb/s, fix the cable or port first. A slow link can also slow down
everything else on the same switch.

## Subagents share their parent's session

The first gateway tried pinned conversations by the session header, and every parallel helper landed on the
same Mac. opencode gives subagents the parent's session ID. The fix, keying on the header plus the first user
message, is described in [routing.md](routing.md). Test parallel helpers early: with one helper, the problem
doesn't show.

## macOS "System Data" grows until a restart

A plain restart freed about 100 GB on one Mac and about 65 GB on another. A further 60–100 GB on some Macs sat in
places only an admin can read. Spotlight re-indexing model files, the hibernation sleep image (as large as RAM)
and downloaded updates were the main sources. The settings in [node-setup.md](node-setup.md) plus a weekly
restart stopped the creep.

## Small things that cost time

- **zsh is the macOS login shell, and it fails on an unmatched glob** (`no matches found: blobs/sha256-*`).
  minifleet runs every remote command under `bash -c`.
- **`du` over-counts APFS clones.** A copied model store showed as 28 GB in `du` but used no extra space.
  Check free space with `df`, not by adding up `du`.
- **Unix sockets have a ~104-byte path limit.** SSH connection sharing (`ControlPath`) fails with a long path,
  so the monitor keeps its sockets in `~/.ssh` and turns sharing off if even that is too long.
- **A Mac reading 30k tokens takes about 2 minutes.** Long briefs to small helpers cost more time than they save.
  See [agents.md](agents.md).
- **Reasoning models spend the output budget thinking.** A test request with `max_tokens: 40` to gpt-oss can
  come back with empty content. Give helpers a few thousand output tokens.
