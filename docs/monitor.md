# Monitor

`minifleet monitor serve` (or the `minifleet-monitor` service) polls every machine, keeps the history and serves
one status page. `minifleet monitor demo` serves the same page with made-up data, so you can try it without a
fleet. The screenshots here come from it.

<p>
  <img src="images/dashboard-table.png" alt="Table view (demo data)" width="640">
  <img src="images/dashboard-phone.png" alt="Phone layout (demo data)" width="180">
</p>

## What it reads

| | Linux machines (NVIDIA) | Macs |
|---|---|---|
| GPU use | `nvidia-smi` | GPU active time (macmon), else the GPU's own utilization counter |
| Temperature | GPU temperature, plus the hottest CPU sensor | GPU temperature, plus CPU temperature (macmon) |
| Power | GPU power draw | **the whole Mac's** draw from the mains (macmon) |
| Memory | used % from `/proc/meminfo` | used % as Activity Monitor counts it |
| Fans | GPU fan %, board fans if exposed | rpm and its maximum (macmon) |
| Also | CPU, load, disk, uptime, loaded model | CPU, load, swap, GPU memory reserved by the model, disk, thermal warnings, uptime, loaded model |

Without [macmon](https://github.com/vladkens/macmon), Mac cards show no temperature, power or fan. Set
`macmon` in the config and run `minifleet install` to add it. It needs no admin rights.

Machines are polled over SSH every `interval_seconds` (30), and the readings are kept for `retention_days` (30)
in SQLite (`<state_dir>/monitor.db`). The page also shows the router's per-Mac job counts.

**Note:** "Power" means GPU power on Linux and whole-machine power on Macs. The KPI tile says so and is labelled
"power reported".

## Status rules

| Level | When |
|---|---|
| Critical ✕ | unreachable; under 20 GB or 3% of disk free; 88 °C or hotter |
| Serious ◆ | the machine's model server is down |
| Warning ! | under 40 GB or 10% of disk free; 80 °C or hotter; memory 95% used or more; a macOS thermal warning |

## JSON

- `GET /api/latest`: every machine's latest reading, its level and status text, plus the poll interval.
- `GET /api/history?range=1h|6h|24h|7d|30d`: about 120 averaged points per machine for GPU, temperature, power
  and memory.

The page takes `?range=` and `?view=cards|table` in its URL, which is handy for a wall screen.

## Design

The page is an always-on status board. It should answer "is everything healthy, and what is the fleet doing?" at
a glance from across the room, and in detail up close.

1. **Dark, always.** Near-black background and no pure white, for a screen left on all day.
2. **Health first, in red, amber and green.** Status colours mean status and nothing else. Every status carries
   an icon and a word, never colour alone.
3. **Colour as data.** Each *metric* has one fixed hue, the same on every card: GPU blue `#3987e5`,
   temperature orange `#d95926`, power aqua `#199e70`, memory yellow `#c98500`. The hues were checked for
   contrast (at least 3:1 on the card surface `#0d1014`) and for colour-blind separation.
4. **Techy, not noisy.** Monospace for labels and names, hairline grids, a thin glowing status edge on each card,
   and one pulsing LIVE dot (none under `prefers-reduced-motion`). Numbers are in the UI sans, large and calm.
5. **Every value is readable without hovering.** Values are printed, tooltips add history, and the table view
   holds everything.

**Layout:** a filter row (range and view), a KPI strip (online, GPU busy, hottest, power reported, models loaded,
helper jobs, alerts), then a Servers section and a Mac pool section. Laid out for 1920×1080; it reflows to
1440 wide and to a phone.

**Cards:** name and hardware line, a status chip with the reason ("Disk low (36 GB free, 96% used)"), four metric
tiles with sparklines, a disk meter (steel grey, turning amber or red at the thresholds), and a row of facts:
model, GPU memory, fan, CPU, uptime and router jobs.

**Charts:** 2 px lines in the metric hue with a 12% area wash. Gaps in the data break the line rather than being
drawn across. Fixed scales for % (0–100) and temperature (20–100 °C). A crosshair tooltip shows the value, the
machine and the time. Sparklines can be focused with the keyboard.

**Behaviour:** latest readings every 15 s, history every 60 s and on any range change. LIVE turns into STALE
(amber) when the newest reading is older than three poll intervals, and into OFFLINE (red) when the page can't
reach the monitor. All names are inserted with `textContent`. The page makes no external requests.

## Router sidebar

![The monitor with the router sidebar open (demo data)](images/router-sidebar.png)

The **ROUTER** button (top right) opens a panel fed by the router's `/router/status`, through the monitor's own `/api/router`
so the page makes no cross-origin request. It refreshes every second while it is open.

- **Places:** the big lane's slots in use (main and helper), how many nodes are busy, and the state of a shared machine.
- **Waiting:** requests in the router's line, with how long each has waited. It turns amber with "!" once a request has waited
  longer than `spill_wait_s`.
- **Running:** requests being served now, on which machine, and why it went there.
- **Routed recently:** the last 60 requests with role, machine, the reason in words, queue and run time, tokens and an average
  speed, and a short conversation id.
- **Why requests went where:** a count of every routing reason since the router started.

Outcome carries an icon and a word, never colour alone: done (green check), left the line (amber), failed or rejected (red). If
the router does not answer, the panel says so instead of showing stale rows. It is closed by default on a narrow screen and
remembers whether you opened it. The monitor finds the router at `[monitor] router_status_url` (default: the router's own address).

## Temperature limits

The warning and critical temperatures are **80 and 88 °C for NVIDIA GPUs and 105 and 110 °C for Macs**. Apple silicon GPUs run
at 95-103 °C under full model load with no throttling and no thermal warning from macOS, so one set of limits would report a
healthy Mac as critical all the time ([field notes](lessons.md#apple-silicon-runs-hot-and-thats-normal)).

