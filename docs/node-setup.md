# Setting up the Macs

minifleet assumes each Mac does one job: serve a model. Anything else you run on a node competes with the model
for memory and disk. That isn't a strict requirement, but it's what minifleet was built and tested for.

## 1. Before minifleet (once, at the Mac)

1. Create a standard user account for the model server, for example `llm`. It doesn't need admin rights for
   day-to-day running. Only `node-setup` needs an admin password, once.
2. Turn on **System Settings → General → Sharing → Remote Login** for that account.
3. From the controller, copy the key across and connect once to accept the Mac's host key:

   ```bash
   ssh-copy-id -i ~/.ssh/id_ed25519_minifleet.pub llm@192.168.1.101
   ssh -i ~/.ssh/id_ed25519_minifleet llm@192.168.1.101 true
   ```

4. Recommended: on the Mac, restrict that key to the controller's address. Put `from="<controller IP>"` at the
   start of its line in `~/.ssh/authorized_keys`.
5. If the Ollama app is installed, quit it, or make sure it isn't using the port in `remote_port`.
   `minifleet install` refuses to take over a port that another program is using.

## 2. One-time macOS settings: `minifleet node-setup`

This copies [`macos-node-setup.sh`](../src/minifleet/data/macos-node-setup.sh) to each Mac and runs it with sudo.
You type each Mac's admin password. It changes:

| Setting | Why |
|---|---|
| Spotlight indexing off | it re-reads multi-gigabyte model files and grows "System Data" |
| Never sleep, no display or disk sleep, no Power Nap | a sleeping Mac drops out of the pool |
| No hibernation file (and the old sleep image deleted) | it takes as much disk as the Mac has RAM |
| Restart automatically after a power cut, wake on LAN | the Mac comes back on its own |
| No automatic macOS update downloads or installs | they fill the disk and restart the Mac in the middle of a job |
| Weekly restart, Sunday 04:30 (skip it with `--no-weekly-restart`) | clears the temporary system data macOS lets grow over time |

The script's header lists the commands that undo each change.

## 3. The kit: `minifleet install`

For every node, this:
1. checks that it is macOS, and that `remote_port` is free or already used by minifleet's own Ollama;
2. copies the Ollama archive from `kit` to `~/llm/bin` (and macmon, if configured);
3. writes `serve.sh`, `ensure.sh` and `clean.sh`;
4. installs three cron jobs tagged `# minifleet`: start at boot, check every 5 minutes, clean at 03:30;
5. starts the server and waits for it to answer.

Run it again whenever you change the kit version, `context`, `num_parallel` or `remote_port`.

## 4. A model: `minifleet stage gpt-oss:20b`

See [architecture.md](architecture.md#staging-a-model-safely) for the steps. On 10 GbE, a 13.8 GB model takes
about half a minute per Mac.

## Keeping disks under control

macOS lets temporary system data grow until a restart. Without the settings above, the reference Macs lost tens
of gigabytes over a few weeks. Spotlight, the sleep image and update downloads were the main culprits.
`minifleet status` shows each Mac's free disk, the monitor warns below 40 GB, and `stage` keeps a 40 GB reserve.

With `clean_caches_and_trash = true` in the config, the nightly job also deletes caches older than two days and
empties the Trash of the node's account. Only turn this on for Macs that are used for nothing else.

## Removing minifleet from a Mac

```bash
crontab -l | grep -v '# minifleet$' | crontab -
pkill -f "$HOME/llm/bin/ollama serve"; rm -rf ~/llm
```

Then undo the macOS settings with the commands in the script's header, if you ran it.
