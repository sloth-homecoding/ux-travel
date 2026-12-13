# ux-travel

> [!WARNING]
> **Use at your own risk.** This is an unofficial project, not made, endorsed
> or supported by Ubiquiti. It runs as root and changes parts of UniFi OS that
> Ubiquiti doesn't expect anyone to change. A bug or a firmware update could
> leave the UX misbehaving or without internet, possibly while you are
> travelling, and recovering may take a factory reset, which erases your UniFi
> setup. It comes with no warranty of any kind (see [License](#license)), and
> the authors are not responsible for any damage, data loss, downtime or costs
> that follow from using it. Keep a UniFi backup, know how to factory reset
> your UX, and try it at home before you rely on it on a trip.

Add-ons for the **UniFi Express (UX)**, to give an old one a second life.

Ubiquiti has stopped the UX at UniFi Network 9.0: it still gets security fixes,
but new versions of Network need the UniFi Express 7. If yours was replaced
because UniFi OS and the Network app had grown too slow on its 1 GB of memory,
and now sits in a drawer, this project makes it faster again and can turn it
into a travel router for hotels, cafés and holiday rentals.

There are two ways to use this repository:

| | What you get | Install |
| --- | --- | --- |
| **1. Speed-up only** | A faster UniFi OS and Network app on the UX's 1 GB of RAM: compressed RAM swap (zram) and memory tuning. Nothing else changes. | [Path 1](#path-1-speed-up-only) |
| **2. Travel router** | Everything in path 1, plus: the UX joins hotel, café or hotspot Wi-Fi as its internet uplink, with a **Travel** panel in the UniFi OS web interface. | [Path 2](#path-2-travel-router) |

For how a UX set up this way compares with Ubiquiti's own travel router, see
[UniFi Express vs UniFi Travel Router](#unifi-express-vs-unifi-travel-router).

Tested on UniFi Express firmware UEX 4.0.26 and 4.0.27 (UniFi OS 4.0.204,
Network 9.0.122).

**Both paths need SSH** enabled on the UX (UniFi OS → Settings → Control Plane →
Console → SSH). Everything is kept in `/data`, which survives firmware updates.
An update can still remove settings kept elsewhere (4.0.27 deleted the memory
tuning, for example): the travel router puts them back by itself (see
[Staying installed](#staying-installed)); for the speed-up alone, run its
install command again after an update.

Both start from a copy of this repository on your computer:

```bash
git clone https://github.com/sloth-homecoding/ux-travel.git
cd ux-travel
```

---

## Path 1: Speed-up only

- **512 MB zram swap** (lz4), used ahead of the swap file on the slow flash.
  Idle memory gets compressed (about 3× on a UX) instead of written to flash,
  which makes the web interface noticeably faster.
- **`vm.swappiness=60`** (UniFi ships 1), so idle memory is compressed into
  zram instead of dropping file cache that then has to be re-read from flash.
- **`networkd-dispatcher` masked**: it has no hook scripts on the UX, so it
  only uses RAM.

### Install the speed-up

From the `ux-travel` folder on your computer:

```bash
scp -r zram root@<ux-ip>:/data/
ssh root@<ux-ip> sh /data/zram/install.sh
```

It takes effect right away; no reboot needed. Check it with
`ssh root@<ux-ip> cat /proc/swaps` (look for `/dev/zram0`).

### Remove the speed-up

```bash
ssh root@<ux-ip> 'sh /data/zram/install.sh uninstall && rm -rf /data/zram'
```

---

## Path 2: Travel router

Turns the UX into a travel router: it joins an existing Wi-Fi network (hotel,
café, phone hotspot) as its internet uplink, and adds a **Travel** panel to the
UniFi OS web interface to control it. Includes everything in path 1.

![The Travel panel in the UniFi OS web interface](docs/panel.jpg)

<img src="docs/join.jpg" alt="The scan list, and saved networks with the band each was set up on" width="440">

*Network names, addresses and the provider are placeholders.*

### Features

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
- Connection quality for the last hour: signal, gateway latency, packet loss,
  and download and upload traffic on the Wi-Fi uplink.

**Front screen**
- The UX's little screen (160×80) shows the uplink in use ("UPL": the Wi-Fi
  network's name, or Ethernet) with its live speed (download and upload
  together, from the router's own counters, updated every few seconds) or its
  status (login needed, no internet…), and the router's own Wi-Fi network with
  the number of connected devices, whenever UniFi has nothing to report.
- The speed is drawn straight onto the screen. Sending each update through
  UniFi's screen program would add lines to its log every few seconds, on a
  flash partition that is never cleaned up.
- UniFi's own messages (setup, locate, updates, errors) still take over, its
  night mode still turns the screen off (22:00–08:00), and its "No Internet"
  screen is skipped while the Wi-Fi uplink is online. Can be switched back to
  UniFi's default in the panel.

<img src="docs/screen.png" alt="The front screen: the uplink with its live speed, and the router's Wi-Fi with its device count" width="320">

**Privacy**
- Encrypted DNS (DNS-over-HTTPS to Cloudflare or Quad9) for every device,
  using the `dnscrypt-proxy` that ships with the firmware. Pauses itself while
  a login page needs the hotel's DNS.
- Blocks the web interface's Sentry, Mixpanel and Google Analytics requests.
- Turns off Ubiquiti's daily system report and its hourly upload.
- Internet checks go to Cloudflare (`cp.cloudflare.com`), every 5 minutes.

**Speed-ups**
- Everything in [path 1](#path-1-speed-up-only).
- The agent talks to `wpa_supplicant` over its control socket and re-checks
  routes and firewall only when something changes (or every 30–60 s), so it
  stays at a few percent of one core.

**Self-repair**
- Every 5 minutes the agent checks everything the installer set up outside
  `/data` (its own service, the speed-up, the privacy changes) and puts back
  whatever a firmware update or UniFi has overwritten, without dropping the
  uplink. The GUI hook is checked every 10 s. Repairs show under Device →
  Recent events in the panel.

See also [Known issues and compromises](#known-issues-and-compromises).

### Install the travel router

From the `ux-travel` folder on your computer:

```bash
ssh root@<ux-ip> mkdir -p /data/travel
scp -r agent.py udhcpc.sh install.sh nginx www lcd zram root@<ux-ip>:/data/travel/
ssh root@<ux-ip> sh /data/travel/install.sh
```

Then open the UniFi OS web interface and click **Travel** in the bottom-right corner.

Saved networks, including Wi-Fi passwords, are stored on the router in
`/data/travel/config.json` (mode 0600). They are never in this repository.

UniFi OS will report the internet as down while the Wi-Fi uplink is in use;
see [Known issues and compromises](#known-issues-and-compromises).

### Staying installed

The agent repairs its setup by itself (see Self-repair above). The one thing it
can't fix is its own service being gone after a reboot, since then it doesn't
start. The **Travel** button turns red and the panel says so; without the agent
there's no Wi-Fi uplink, but the router's own network and SSH still work.
Restore everything from a computer on that network (no internet needed, the
files are all on the router):

```bash
ssh root@<ux-ip> sh /data/travel/install.sh
```

### Back up your settings

Saved networks (with their Wi-Fi passwords), data usage and speed-test history
live only on the router, and a factory reset erases `/data`. To keep a copy on
your computer (keep it private; it contains your Wi-Fi passwords):

```bash
ssh root@<ux-ip> 'cd /data/travel && tar czf - config.json usage.json speedtests.json backup' > travel-settings.tar.gz
```

To restore it after reinstalling:

```bash
ssh root@<ux-ip> 'cd /data/travel && tar xzf - && systemctl restart travel-agent' < travel-settings.tar.gz
```

### Remove the travel router

This removes the travel add-ons and keeps the speed-up. Run these on the UX
(`ssh root@<ux-ip>`):

```bash
systemctl disable --now travel-agent
python3 /data/travel/agent.py --teardown
rm -rf /data/unifi-core/config/http/colocated/travel && systemctl reload nginx
systemctl unmask analytic-report-monitor
cp /data/travel/backup/ubnt-report.cron /etc/cron.d/ubnt-report
rm /etc/systemd/system/travel-agent.service && systemctl daemon-reload
rm -rf /data/travel
```

To remove the speed-up too, see [Remove the speed-up](#remove-the-speed-up).

### Known issues and compromises

**UniFi says the internet is down while the Wi-Fi uplink is in use.**
UniFi OS only watches its Ethernet WAN port. While the router is on Wi-Fi, its
Internet panel shows 0% uptime, a broken line between ISP and Express and
"Internet Disconnected", and it may send "Primary Internet service down"
alerts. This is cosmetic: devices on the router have internet as normal, and so
does UniFi itself (remote access, the UniFi app, firmware updates). The Travel panel and
the front screen show the real state.

<img src="docs/unifi-internet-down.jpg" alt="UniFi's Internet panel showing 0% uptime and Internet Disconnected while the Wi-Fi uplink is working" width="320">

**WPA3-only networks can't be joined.** The UX's Wi-Fi driver doesn't support
WPA3 (SAE) as a client. Mixed WPA2/WPA3 networks work (over WPA2); WPA3-only
networks are greyed out in the scan list.

**The router's Wi-Fi shares the uplink's channel.** On the band used for the
uplink, the router's own access point has to sit on the same channel as the
network it joined. It moves when the uplink does, and your devices on that
band may drop for a moment. On 5 GHz that can be a DFS (radar) channel that
some older devices don't use.

**The uplink can't use a different MAC address yet** (to reuse a device's
hotel login). The driver accepts the address but then hears no scan replies,
so the option is hidden.

**UniFi updates itself over your uplink.** With automatic updates on, UniFi
downloads firmware (about 940 MB for 4.0.27) over whatever uplink is in use,
a phone hotspot included, and reboots on its own, dropping the internet for a
few minutes. Consider turning automatic updates off while travelling (in the
UniFi OS settings, under Updates) and updating when it suits you.

**Only tested on UEX 4.0.26 and 4.0.27.** Other firmware may change the services
this relies on. Self-repair puts back what an update removes, as long as the
agent's own service survives; if it doesn't, see
[Staying installed](#staying-installed).

### How it works

| Piece | What it does |
| --- | --- |
| `agent.py` | Python service (`travel-agent`) that creates the `sta0` client interface, runs `wpa_supplicant` and `udhcpc`, sets up policy routing (table 202), NAT and firewall, DNS, and serves a JSON API on `127.0.0.1:8099`. Everything is reconciled every 3 s, so UniFi re-provisioning doesn't undo it. Restarting the agent keeps the uplink up. |
| `udhcpc.sh` | DHCP hook; only records the lease for the agent. |
| `nginx/shared-runnable-travel.conf` | Hooks into UniFi OS's nginx: injects the two scripts into the GUI, serves them, and puts the API behind the UniFi OS login. |
| `www/inject.js` | The Travel panel (floating button on every GUI page). |
| `www/shield.js` | Telemetry blocker; loaded first in `<head>`. |
| `lcd/screen.py` | Draws the front-screen picture in plain Python (the UX has no Pillow): a small TrueType reader and anti-aliased rasterizer using the Lato fonts that ship with UniFi's web apps. The agent shows it through UniFi's own screen program, `udr-ui`, using its built-in `test.image` command. |
| `zram/install.sh`, `zram/zram-swap.sh` | The speed-up (path 1); the travel install runs it too. |
| `install.sh` | Installs the travel add-ons (systemd unit, nginx hook, privacy changes) and runs the speed-up installer; safe to run again. `install.sh repair` rewrites only what differs and doesn't restart the agent; the agent runs it when its check finds something overwritten. |

The Wi-Fi uplink is firewalled like a WAN: nothing from it can reach the
router or the LAN except replies. The API answers only logged-in UniFi OS
users and needs a custom header on every change (no cross-site requests).

## UniFi Express vs UniFi Travel Router

Ubiquiti's UniFi Travel Router (UTR) is built for this job. This project is
for a UX you already have: as a travel router it's a bigger, stronger radio
that does more, but it is unofficial and less portable.

| | UniFi Express (UX) | UniFi Travel Router (UTR) |
| --- | --- | --- |
| Processor | Qualcomm IPQ5018: 2 × Cortex-A53 at 1 GHz | Qualcomm IPQ4018: 4 × Cortex-A7 at 717 MHz ¹ |
| Memory | 1 GB | 256 MB ¹ |
| Wi-Fi | Wi-Fi 6, 2×2, up to 2.4 Gbps (5 GHz, 160 MHz) and 573.5 Mbps (2.4 GHz) | Wi-Fi 5, 2×2, up to 866.7 Mbps (5 GHz, 80 MHz) and 300 Mbps (2.4 GHz) |
| Maximum transmit power | 25 dBm (5 GHz), 22 dBm (2.4 GHz) | 15 dBm (5 GHz), 13 dBm (2.4 GHz) |
| Ethernet (same on both) | 2 × 1 GbE (WAN, LAN) | 2 × 1 GbE (WAN, LAN) |
| Internet from | Ethernet, or Wi-Fi with this project | Ethernet, Wi-Fi, or a phone over USB (iOS, Android) |
| Power consumption | Up to 10 W (USB-C) | Up to 5 W (USB-C) |
| Size and weight | 98 × 98 × 30 mm, 302 g | 96 × 65 × 12.5 mm, 89 g |
| Status screen | 0.96" | 1.14" |
| Software | Full UniFi OS and UniFi Network, stopped at Network 9.0 | Ubiquiti's travel router firmware, managed in the UniFi app |

¹ Not published by Ubiquiti; from
[TechInfoDepot](https://techinfodepot.shoutwiki.com/wiki/Ubiquiti_Networks_UniFi_Travel_Router).
The UX's processor and memory are Ubiquiti's figures, and the UX itself
reports an IPQ5018. Everything else is from Ubiquiti's tech specs for the
[UX](https://techspecs.ui.com/unifi/cloud-gateways/ux) and the
[UTR](https://techspecs.ui.com/unifi/cloud-gateways/utr).

**What the differences mean in practice**

- **Range.** The UX's maximum transmit power is 9 to 10 dB higher on both
  bands (roughly eight to ten times the power), with Wi-Fi 6 on top. That
  helps both links: reaching a weak hotel network, and covering your room. Range is the
  UTR's weak point: [RTINGS](https://www.rtings.com/router/reviews/unifi/travel-router)
  found it unusable beyond about 70 feet in their test.
- **Speed.** In most hotels and cafés the network you join, not the router,
  sets your speed. Where the uplink is fast, the UX's Wi-Fi 6 radio (with
  160 MHz channels) has the higher ceiling.
- **Memory and processor.** The UX has four times the memory and newer
  64-bit cores, but it also runs all of UniFi OS and the Network app, which is
  why 1 GB gets tight (and why the speed-up in path 1 exists). The UTR runs
  much lighter firmware.
- **Power consumption.** The UX draws up to 10 W, twice the UTR's 5 W, so
  on the same power bank it runs for about half as long at full load. Both
  run from USB-C.
- **Portability.** The UTR is under a third of the UX's weight and about
  1.2 cm thick.
- **What only the UTR does.** USB tethering from a phone; captive portal
  logins passed to your phone by the UniFi app; one-tap Teleport back to your
  home UniFi network; and it's supported by Ubiquiti. (The UX has WireGuard
  and OpenVPN clients in UniFi Network, but they haven't been tested over the
  Wi-Fi uplink.)
- **What only the UX does.** It is a complete UniFi gateway: firewall rules,
  VLANs, adopting up to four other UniFi devices, and the rest of UniFi
  Network. With this project it adds the Travel panel's tools: a speed test
  from the router, connection quality and traffic graphs, data usage limits,
  encrypted DNS and automatic network switching.
- **Software.** The UX is at a dead end: Ubiquiti keeps it on UniFi Network
  9.0 with security fixes, and Network 9.1 and later need the UniFi Express 7.
  That matters less for a travel router, which mostly needs to keep working
  as it is.

## License

GNU General Public License v3.0; see [LICENSE](LICENSE). You may use, change
and share this code; if you share a changed version, it must be under the GPL
too, with its source.

It is provided "as is", without warranty of any kind, to the extent the law
allows (sections 15 and 16 of the license). You use it at your own risk.
