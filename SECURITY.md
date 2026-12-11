# Security

## Reporting a problem

Please report security problems privately through GitHub: on this repository's **Security** tab, choose
**Report a vulnerability**. Don't open a public issue for them. You'll get a reply within a week.

## What minifleet does and doesn't protect

minifleet is LAN tooling for machines you own.

- **The router and the monitor have no authentication, TLS or rate limits.** They listen on `127.0.0.1` by
  default. Exposing them (for example `0.0.0.0`) lets anyone who can reach the port use your models or see your
  machines' names, load and addresses.
- **The model servers on the Macs listen on `127.0.0.1` only.** The controller reaches them through SSH tunnels.
- **The controller holds an SSH key that opens every Mac.** Restrict it on each Mac with `from="<controller IP>"`
  in `authorized_keys`, and use an account without admin rights for day-to-day running.
- **`minifleet node-setup` runs a script with sudo.** Read
  [`macos-node-setup.sh`](src/minifleet/data/macos-node-setup.sh) before running it.
- **Everything stays local.** minifleet sends nothing outside your network. Projects created with
  `minifleet new` limit opencode to your local providers.
