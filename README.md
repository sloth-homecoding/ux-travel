# ux-travel

Turns a **UniFi Express (UX)** into a travel router: it joins an existing
Wi-Fi network (hotel, café, phone hotspot) as its internet uplink, and adds a
**Travel** panel to the UniFi OS web interface to control it.

Unofficial and not supported by Ubiquiti. It runs as root next to UniFi's own
services; use at your own risk.

Tested on UniFi Express firmware UEX 4.0.26 (UniFi OS 4.0.204, Network 9.0.122).

![The Travel panel in the UniFi OS web interface](docs/panel.jpg)

<img src="docs/join.jpg" alt="Joining a network from the scan list" width="440">

*Network names, addresses and the provider are placeholders.*

## Features

**Wi-Fi uplink**
- Scan, join (WPA2, WPA2/WPA3 mixed, open, hidden), remember and forget networks
  from the GUI. WPA3-only networks can't be joined: the UX's Wi-Fi driver doesn't
  support WPA3 (SAE) as a client, so mixed networks are joined over WPA2.
- 2.4 or 5 GHz uplink. Switching bands asks first and switches back by itself
  if nothing connects within 60 s.
- Saved networks remember their band. With no internet at all (no Ethernet,
  Wi-Fi not connected) for 30 s, the router scans the other band from a
  temporary second interface, without touching the current uplink, and
  switches bands if a saved network is there (band auto-switch; on by default).
- The router's own access points stay on the air while the uplink searches
  (the Qualcomm driver otherwise holds them off until the uplink associates).
- Roams between access points of the same network, and can move to a much
  stronger saved network when the signal stays weak (auto-switch).
- Login-page (captive portal) detection, with a banner on every GUI page and
  an optional keep-alive so portals don't sign the router out.

**Ethernet + Wi-Fi**
- When both are up, Ethernet is used and Wi-Fi waits as a hot standby (or the
  other way round, your choice). Fails over in either direction.
- Works even when both uplinks land on the same network (ARP fixes included).

**Tools and stats**
- Speed test from the router itself (download via Ubiquiti's `ui-speed`,
  upload via Cloudflare, since `ui-speed`'s upload reads far too low on the UX).
- Data usage per Wi-Fi network, with an optional limit and warning.
- Connection quality for the last hour: signal, gateway latency, packet loss.

**Front screen**
- The UX's little screen (160×80) shows the uplink in use (the Wi-Fi
  network's name, or Ethernet) with its status (online, login needed, no
  internet…), and the network it broadcasts, whenever UniFi has nothing to
  report. UniFi's own
  messages (setup, locate, updates, errors) still take over, its night mode
  still turns the screen off (22:00–08:00), and its "No Internet" screen is
  skipped while the Wi-Fi uplink is online. Can be switched back to UniFi's
  default in the panel.

<img src="docs/screen.png" alt="The front screen: Wi-Fi uplink and broadcast network" width="320">

**Privacy**
- Encrypted DNS (DNS-over-HTTPS to Cloudflare or Quad9) for every device,
  using the `dnscrypt-proxy` that ships with the firmware. Pauses itself while
  a login page needs the hotel's DNS.
- Blocks the web interface's Sentry, Mixpanel and Google Analytics requests.
- Turns off Ubiquiti's daily system report and its hourly upload.
- Internet checks go to Cloudflare (`cp.cloudflare.com`), every 5 minutes.

**Speed-ups**
- 512 MB zram (lz4) swap ahead of the flash swap file, which makes the GUI
  noticeably faster on the UX's 1 GB of RAM.
- `vm.swappiness=60` (UniFi ships 1), so idle memory is compressed into zram
  instead of dropping file cache that has to be re-read from the slow flash.
- `networkd-dispatcher` is masked: it has no hook scripts on the UX.
- The agent talks to `wpa_supplicant` over its control socket and re-checks
  routes and firewall only when something changes (or every 30–60 s), so it
  stays at a few percent of one core.

**Not working yet:** using a different MAC address for the uplink (to reuse a
device's hotel login). The driver accepts the address but then hears no scan
replies, so the option is hidden.

## How it works

| Piece | What it does |
| --- | --- |
| `agent.py` | Python service (`travel-agent`) that creates the `sta0` client interface, runs `wpa_supplicant` and `udhcpc`, sets up policy routing (table 202), NAT and firewall, DNS, and serves a JSON API on `127.0.0.1:8099`. Everything is reconciled every 3 s, so UniFi re-provisioning doesn't undo it. Restarting the agent keeps the uplink up. |
| `udhcpc.sh` | DHCP hook; only records the lease for the agent. |
| `nginx/shared-runnable-travel.conf` | Hooks into UniFi OS's nginx: injects the two scripts into the GUI, serves them, and puts the API behind the UniFi OS login. |
| `www/inject.js` | The Travel panel (floating button on every GUI page). |
| `www/shield.js` | Telemetry blocker; loaded first in `<head>`. |
| `lcd/screen.py` | Draws the front-screen picture in plain Python (the UX has no Pillow): a small TrueType reader and anti-aliased rasterizer using the Lato fonts that ship with UniFi's web apps. The agent shows it through UniFi's own screen program, `udr-ui`, using its built-in `test.image` command. |
| `zram/zram-swap.sh` | Compressed RAM swap. |
| `install.sh` | Installs the systemd units and the nginx hook; safe to run again after a firmware update. |

The Wi-Fi uplink is firewalled like a WAN: nothing from it can reach the
router or the LAN except replies. The API answers only logged-in UniFi OS
users and needs a custom header on every change (no cross-site requests).

## Install

You need SSH enabled on the UX (UniFi OS → Settings → Control Plane → Console → SSH).

```bash
scp -r agent.py udhcpc.sh install.sh nginx www lcd zram root@<ux-ip>:/data/travel/
ssh root@<ux-ip> sh /data/travel/install.sh
```

Then open the UniFi OS web interface and click **Travel** in the bottom-right corner.

Everything lives in `/data`, which survives firmware updates. After an
update, run `sh /data/travel/install.sh` again to restore the systemd units.

Saved networks, including Wi-Fi passwords, are stored on the router in
`/data/travel/config.json` (mode 0600). They are never in this repository.

## Uninstall

```bash
systemctl disable --now travel-agent
python3 /data/travel/agent.py --teardown
rm -rf /data/unifi-core/config/http/colocated/travel && systemctl reload nginx
systemctl unmask analytic-report-monitor networkd-dispatcher
rm /etc/sysctl.d/99_zz_travel.conf
cp /data/travel/backup/ubnt-report.cron /etc/cron.d/ubnt-report
systemctl disable --now zram-swap && rm /etc/systemd/system/zram-swap.service /etc/systemd/system/travel-agent.service
rm -rf /data/travel /data/zram
```
