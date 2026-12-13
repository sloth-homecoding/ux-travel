#!/usr/bin/env python3
"""Travel agent for the UniFi Express.

Adds a Wi-Fi client uplink ("WWAN") next to the normal eth1 WAN and serves a
small JSON API on 127.0.0.1:8099. nginx puts that API behind the UniFi OS login
at /travel/api/. Everything is reconciled in a loop, so if UniFi rewrites the
firewall or the controller re-provisions Wi-Fi, the agent puts its pieces back.

Routing when the uplink has a DHCP lease (table 202):
  pref 31990  from <sta ip> to <sta subnet>  ahead of main, so ARP on sta0 passes
                                          UniFi's arp_filter=1 when eth1 shares the subnet
  pref 32400  from <sta ip>  lookup 202   replies leave via the uplink
  pref 32402  oif sta0       lookup 202   anything bound to sta0 (checks, tests)
and, only while Wi-Fi is the active WAN (Ethernet down, or "prefer Wi-Fi"):
  pref 32401  iif br0        lookup 202   LAN clients use the uplink (ahead of
                                          UniFi's eth1 fwmark rule at 32500)
  pref 32503  all            lookup 202   the UX's own traffic (after UniFi's
                                          "from <eth1 ip>" rule at 32502)
While Ethernet is active, Wi-Fi stays associated as a standby. With no lease
the table is empty and the rules are removed, so traffic falls back to eth1
exactly as before.
"""
import base64
import collections
import glob
import hashlib
import importlib
import ipaddress
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = "/data/travel"
CONF = BASE + "/config.json"
RUN = "/run/travel"
WPA_CONF = RUN + "/wpa.conf"
WPA_CTRL = "/run/wpa_supplicant"
LEASE = RUN + "/lease.json"
DHCP_SCRIPT = BASE + "/udhcpc.sh"
RESOLV = "/etc/resolv.dnsmasq"
DNS_BEGIN, DNS_END = "# travel-wwan begin", "# travel-wwan end"
IFACE = "sta0"
TABLE = "202"
RULE_PREFS = ("31990", "32400", "32401", "32402", "32503")
RADIOS = {"2g": "wifi0", "5g": "wifi1"}
PHY = {"wifi0": "0", "wifi1": "1"}
API_ADDR = ("127.0.0.1", 8099)

LOCK = threading.RLock()
STATE = {
    "wpa": None, "dhcp": None, "wpa_state": "", "bssid": "",
    "scan_hold_until": 0.0, "internet": "unknown", "portal_url": "",
    "last_check": 0.0, "events": [],
    "radio_trial": None,          # {"from","to","until"} while a band switch is on probation
    "disc_since": 0.0, "scan_interval": 0,
    "ap_check": 0.0, "ap_dark": {}, "ap_bounced": {},
    "due": {}, "net_sig": None, "eth_cache": (0.0, None),
    "primary": "",                # "wifi" / "ethernet" / "none": who carries LAN traffic
    "doh": None, "doh_state": "off", "doh_fail": 0, "doh_check": 0.0,
    "garp": 0.0, "usage": None, "usage_ctr": None, "usage_saved": 0.0, "usage_dirty": False,
    "auto": {"phase": "idle", "t": 0.0, "last": 0.0, "enable_at": 0.0},
    "lcd": None,                  # None: check the front screen now; False: handed back to UniFi
    "lcd_shown": None,            # what the front screen shows now (lcd_content, speed left out)
    "lcd_live": None, "lcd_fb": None,     # the last speed drawn, and the panel's pixels after it
    "rate": [],                   # (device, time, rx+tx bytes) samples for the uplink speed
    "probe": None, "probe_busy": False,   # last scan of the other band (probe_band)
    "offline_since": 0.0, "band_cooldown": {},
}
RADIO_TRIAL_SECS = 60             # switch back if nothing connects on the new band
AP_DARK_SECS = 15                 # an AP held off-air this long gets restarted
NAMES = {"2g": "2.4 GHz", "5g": "5 GHz"}


# ---------------------------------------------------------------- helpers
def run(args, timeout=15):
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout, universal_newlines=True)
        return p.returncode, p.stdout
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    STATE["events"] = (STATE["events"] + [line])[-30:]


def load_cfg():
    try:
        with open(CONF) as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    cfg.setdefault("enabled", False)
    cfg.setdefault("radio", "2g")
    cfg.setdefault("networks", [])
    cfg.setdefault("prefer", "ethernet")     # which WAN wins when both are up
    cfg.setdefault("mac", {"mode": "default", "addr": ""})
    cfg.setdefault("keepalive", False)
    cfg.setdefault("autoswitch", True)
    cfg.setdefault("autoband", True)         # switch bands to reach a saved network
    cfg.setdefault("doh", "off")             # off / cloudflare / quad9
    if cfg.get("lcd") not in ("status", "off"):
        cfg["lcd"] = "status"                # status / off: the front screen
    return cfg


def save_cfg(cfg):
    tmp = CONF + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=1)
    os.replace(tmp, CONF)


def wpa_cli(*args, timeout=10, ctrl=None):
    """Send a command to wpa_supplicant's control socket, like `wpa_cli` but
    without starting a process for every query. Returns (rc, reply)."""
    cmd = " ".join([str(args[0]).upper()] + [str(a) for a in args[1:]])
    local = "%s/.ctl-%d-%d" % (RUN, os.getpid(), threading.get_ident())
    sk = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        try:
            os.unlink(local)
        except OSError:
            pass
        sk.bind(local)
        sk.settimeout(timeout)
        sk.connect(ctrl or os.path.join(WPA_CTRL, IFACE))
        sk.send(cmd.encode())
        while True:
            reply = sk.recv(65536).decode(errors="replace")
            if not reply.startswith("<"):        # skip unsolicited events
                break
        return (1 if reply.startswith("FAIL") else 0), reply
    except OSError as e:
        return 1, str(e)
    finally:
        sk.close()
        try:
            os.unlink(local)
        except OSError:
            pass


def due(key, every):
    """True at most once per `every` seconds for `key` (and on first use)."""
    now = time.time()
    if now - STATE["due"].get(key, 0) >= every:
        STATE["due"][key] = now
        return True
    return False


def kv(text):
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def iface_exists():
    return os.path.exists("/sys/class/net/" + IFACE)


def iface_phy():
    try:
        with open("/sys/class/net/%s/phy80211/index" % IFACE) as f:
            return f.read().strip()
    except OSError:
        rc, out = run(["iw", "dev", IFACE, "info"])
        for line in out.splitlines():
            if "wiphy" in line:
                return line.split()[-1]
    return ""


# ---------------------------------------------------------------- local APs
def ap_vaps(dev):
    """UniFi's access-point interfaces on radio dev (e.g. wifi1ap1)."""
    out = []
    for name in sorted(os.listdir("/sys/class/net")):
        if re.match(r"^wifi\dap\d+$", name):
            try:
                with open("/sys/class/net/%s/phy80211/index" % name) as f:
                    if f.read().strip() == PHY[dev]:
                        out.append(name)
            except OSError:
                pass
    return out


def set_independent(dev):
    """Let the APs on dev run whether or not the uplink is associated."""
    for v in [IFACE] + ap_vaps(dev):
        rc, out = run(["iwpriv", v, "get_athnewind"], 5)
        if rc == 0 and out.strip().endswith(":0"):
            run(["iwpriv", v, "athnewind", "1"], 5)


def keep_aps_up(dev, associated):
    """Every 30 s: re-assert the flag (UniFi re-provisioning resets it) and
    restart any AP that the uplink's scanning still holds off the air."""
    now = time.time()
    if now - STATE["ap_check"] < 30:
        return
    STATE["ap_check"] = now
    set_independent(dev)
    for v in ap_vaps(dev):
        rc, out = run(["iwconfig", v], 5)
        dark = "Not-Associated" in out and not associated
        if not dark:
            STATE["ap_dark"].pop(v, None)
            continue
        since = STATE["ap_dark"].setdefault(v, now)
        if now - since >= AP_DARK_SECS and now - STATE["ap_bounced"].get(v, 0) > 120:
            run(["ip", "link", "set", v, "down"])
            run(["ip", "link", "set", v, "up"])
            STATE["ap_bounced"][v] = now
            STATE["ap_dark"].pop(v, None)
            log("%s was off the air while the uplink searched; restarted it" % v)


# ---------------------------------------------------------------- uplink MAC
# Hotel portals remember a device by MAC. The uplink can use its own address,
# a random one, a typed one, or a copy of a device that has already logged in
# (that device then has to stay off the hotel Wi-Fi itself).
MAC_FILE = RUN + "/mac"           # the MAC sta0 was created with ("" = driver default)
MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
LEASES = "/data/udapi-config/dnsmasq.lease"


def valid_mac(m):
    m = (m or "").strip().lower().replace("-", ":")
    if not MAC_RE.match(m) or int(m[:2], 16) & 1 or m == "00:00:00:00:00:00":
        return ""
    return m


def random_mac():
    b = bytearray(os.urandom(6))
    b[0] = (b[0] & 0xFC) | 0x02           # unicast, locally administered
    return ":".join("%02x" % x for x in b)


def wanted_mac(cfg):
    m = cfg.get("mac") or {}
    return valid_mac(m.get("addr")) if m.get("mode") in ("random", "custom") else ""


def created_mac():
    try:
        with open(MAC_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""                          # older agent: created with the default


def lan_clients():
    out = []
    try:
        with open(LEASES) as f:
            for line in f:
                p = line.split()
                if len(p) >= 4 and valid_mac(p[1]):
                    out.append({"mac": p[1].lower(), "ip": p[2], "name": "" if p[3] == "*" else p[3]})
    except OSError:
        pass
    return out


# ---------------------------------------------------------------- interface
def ensure_iface(cfg):
    dev = RADIOS.get(cfg["radio"], "wifi0")
    mac = wanted_mac(cfg)
    if iface_exists() and iface_phy() not in ("", PHY[dev]):
        log("radio changed, recreating %s on %s" % (IFACE, dev))
        destroy_iface()
    if iface_exists() and created_mac() != mac:
        log("uplink MAC changed, recreating %s" % IFACE)
        destroy_iface()
    if not iface_exists():
        args = ["wlanconfig", IFACE, "create", "wlandev", dev, "wlanmode", "sta", "nosbeacon"]
        if mac:
            args += ["wlanaddr", mac]
        rc, out = run(args)
        if rc != 0:
            log("wlanconfig create failed: " + out.strip())
            return False
        with open(MAC_FILE, "w") as f:
            f.write(mac)
        log("created %s on %s%s" % (IFACE, dev, " with MAC " + mac if mac else ""))
        STATE["due"].pop("iface", None)
        # The QCA driver otherwise keeps every AP on this radio off the air until
        # the uplink associates, so a missing upstream network kills local Wi-Fi.
        set_independent(dev)
    if due("iface", 60):
        # never let the hotel network hand the UX an IPv6 address
        run(["sysctl", "-q", "-w", "net.ipv6.conf.%s.disable_ipv6=1" % IFACE])
        run(["ip", "link", "set", IFACE, "up"])
    return True


class PidProc:
    """A wpa_supplicant/udhcpc left running by a previous agent (systemd uses
    KillMode=process, so restarting the agent doesn't drop the uplink).
    Same interface as the bits of subprocess.Popen the agent uses."""

    def __init__(self, pid):
        self.pid = pid

    def poll(self):
        try:
            with open("/proc/%d/stat" % self.pid) as f:
                st = f.read().rsplit(")", 1)[1].split()[0]
            return 1 if st == "Z" else None
        except (OSError, IndexError):
            return 1

    def send_signal(self, sig):
        try:
            os.kill(self.pid, sig)
        except OSError:
            pass

    def wait(self, timeout):
        end = time.time() + timeout
        while self.poll() is None:
            if time.time() > end:
                raise subprocess.TimeoutExpired("pid %d" % self.pid, timeout)
            time.sleep(0.1)

    def kill(self):
        self.send_signal(signal.SIGKILL)


def find_procs(kind):
    """PIDs of our wpa_supplicant ('wpa') or udhcpc ('dhcp') on sta0, read
    from /proc (never pkill -f, which can match the caller's own shell)."""
    found = []
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) == os.getpid():
            continue
        try:
            with open("/proc/%s/cmdline" % d, "rb") as f:
                argv = f.read().decode(errors="replace").split("\0")
        except OSError:
            continue
        if IFACE not in argv:
            continue
        if kind == "wpa" and argv[0].endswith("wpa_supplicant"):
            found.append(int(d))
        elif kind == "dhcp" and "udhcpc" in argv[:2] and DHCP_SCRIPT in argv:
            found.append(int(d))
    return found


def adopt(kind):
    pids = find_procs(kind)
    for extra in pids[1:]:
        PidProc(extra).kill()
    if pids:
        log("adopted running %s (pid %d)" % ("wpa_supplicant" if kind == "wpa" else "udhcpc", pids[0]))
        return PidProc(pids[0])
    return None


def stop_proc(name, sig=signal.SIGTERM):
    p = STATE.get(name)
    if p and p.poll() is None:
        p.send_signal(sig)
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
    STATE[name] = None
    for stray in find_procs(name):
        PidProc(stray).kill()


def destroy_iface():
    stop_proc("dhcp")
    stop_proc("wpa")
    clear_net()
    if iface_exists():
        run(["wlanconfig", IFACE, "destroy"])
        log("destroyed " + IFACE)
    STATE.update(wpa_state="", bssid="", internet="unknown", portal_url="")


# ---------------------------------------------------------------- wpa
def wpa_network_block(n, prio):
    ssid_hex = n["ssid"].encode().hex()
    lines = ["network={", "\tssid=%s" % ssid_hex, "\tpriority=%d" % prio,
             # roam to a stronger access point of the same network
             '\tbgscan="simple:30:-70:300"']
    if n.get("hidden"):
        lines.append("\tscan_ssid=1")
    psk = n.get("psk") or ""
    if not psk:
        lines.append("\tkey_mgmt=NONE")
    elif len(psk) == 64 and all(c in "0123456789abcdefABCDEF" for c in psk):
        lines += ["\tkey_mgmt=WPA-PSK", "\tpsk=%s" % psk]
    elif '"' not in psk and "\n" not in psk and "\\" not in psk:
        # No SAE: the UX's Qualcomm driver can't do WPA3 as a client (nl80211
        # connect with SAE auth fails with ERANGE), and wpa_supplicant always
        # picks SAE when a WPA2/WPA3 network offers it, so it would never
        # fall back to WPA2. PMF stays optional for WPA2 networks that offer it.
        lines += ["\tkey_mgmt=WPA-PSK WPA-PSK-SHA256", "\tieee80211w=1",
                  '\tpsk="%s"' % psk]
    else:
        raw = hashlib.pbkdf2_hmac("sha1", psk.encode(), n["ssid"].encode(), 4096, 32)
        lines += ["\tkey_mgmt=WPA-PSK", "\tpsk=%s" % raw.hex()]
    lines.append("}")
    return "\n".join(lines)


def write_wpa_conf(cfg):
    os.makedirs(RUN, exist_ok=True)
    blocks = ["ctrl_interface=%s" % WPA_CTRL, "update_config=0", "ap_scan=1"]
    nets = cfg["networks"] if cfg["enabled"] else []
    for n in nets:
        blocks.append(wpa_network_block(n, int(n.get("priority", 1))))
    body = "\n".join(blocks) + "\n"
    old = None
    try:
        with open(WPA_CONF) as f:
            old = f.read()
    except OSError:
        pass
    if body != old:
        fd = os.open(WPA_CONF, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(body)
        return True
    return False


def ensure_wpa(cfg):
    changed = write_wpa_conf(cfg)
    p = STATE["wpa"]
    if p is None or p.poll() is not None:
        for stray in find_procs("wpa"):
            PidProc(stray).kill()
        STATE["wpa"] = subprocess.Popen(
            ["wpa_supplicant", "-D", "nl80211", "-i", IFACE, "-c", WPA_CONF],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        log("started wpa_supplicant")
        STATE["scan_interval"] = 0         # new process: pace_scans re-applies it
        time.sleep(1.5)
    elif changed:
        wpa_cli("reconfigure")
        log("wpa_supplicant reconfigured")


def ensure_dhcp():
    p = STATE["dhcp"]
    if p is None or p.poll() is not None:
        for stray in find_procs("dhcp"):
            PidProc(stray).kill()
        STATE["dhcp"] = subprocess.Popen(
            ["busybox", "udhcpc", "-f", "-i", IFACE, "-s", DHCP_SCRIPT,
             "-t", "5", "-T", "3", "-A", "5", "-x", "hostname:travel-router"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        log("started udhcpc")


def dhcp_signal(sig):
    p = STATE["dhcp"]
    if p and p.poll() is None:
        p.send_signal(sig)


def wpa_status(stats=True):
    rc, out = wpa_cli("status")
    st = kv(out) if rc == 0 else {}
    if stats and st.get("wpa_state") == "COMPLETED":
        st.update(link_stats())
    return st


def link_stats():
    """Signal and rate for sta0. The QCA driver leaves nl80211 signal_poll at
    -9999, so read the wireless-extensions values it does fill in."""
    out = {}
    try:
        with open("/proc/net/wireless") as f:
            for line in f:
                if line.strip().startswith(IFACE + ":"):
                    p = line.split()
                    out["sig_quality"] = p[2].rstrip(".")   # out of 94
                    out["sig_rssi"] = p[3].rstrip(".")
                    out["sig_noise"] = p[4].rstrip(".")
    except (OSError, IndexError):
        pass
    rc, txt = run(["iwconfig", IFACE])
    m = re.search(r"Bit Rate[:=]\s*([\d.]+)\s*([GMk])b/s", txt)
    if m:
        rate = float(m.group(1)) * {"G": 1000, "M": 1, "k": 0.001}[m.group(2)]
        out["sig_linkspeed"] = ("%.0f" % rate) if rate >= 10 else ("%.1f" % rate)
    return out


# ---------------------------------------------------------------- networking
def read_lease():
    try:
        with open(LEASE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def ensure_rule(pref, selector, expect):
    """Keep exactly one rule at `pref`; `expect` is how `ip rule` prints it."""
    rc, out = run(["ip", "rule", "show", "pref", pref])
    lines = [l for l in out.splitlines() if l.strip()]
    if len(lines) == 1 and lines[0].split(":", 1)[-1].strip() == expect:
        return
    while run(["ip", "rule", "del", "pref", pref])[0] == 0:
        pass
    run(["ip", "rule", "add", "pref", pref] + selector.split() + ["lookup", TABLE])


def del_rules():
    for pref in RULE_PREFS:
        while run(["ip", "rule", "del", "pref", pref])[0] == 0:
            pass


DNS_OFF = "#travel-off "


def set_dns(servers, exclusive=False, path=RESOLV):
    """Put our nameservers first in UniFi's dnsmasq upstream list. exclusive
    (encrypted DNS) also comments UniFi's own servers out, so nothing leaks
    to them in plain text; they come back as soon as it is turned off."""
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError:
        return
    # Our block sits between BEGIN/END markers so UniFi's own lines are never touched.
    kept, skip = [], False
    for line in lines:
        s = line.strip()
        if s == DNS_BEGIN:
            skip = True
            continue
        if s == DNS_END:
            skip = False
            continue
        if not skip:
            if line.startswith(DNS_OFF):
                line = line[len(DNS_OFF):]
            if exclusive and line.startswith("nameserver"):
                line = DNS_OFF + line
            kept.append(line)
    if servers:
        # dnsmasq re-reads this file when it changes; put the uplink's servers first
        idx = next((i for i, l in enumerate(kept) if l.startswith("nameserver")
                    or l.startswith("# dynamic")), len(kept))
        kept[idx:idx] = [DNS_BEGIN] + ["nameserver " + s for s in servers] + [DNS_END]
    new = "\n".join(kept) + "\n"
    if new != "\n".join(lines) + "\n":
        with open(path, "w") as f:
            f.write(new)


def wan_choice(cfg, wifi_ip, eth=None):
    """Which uplink carries LAN and router traffic right now."""
    eth = eth if eth is not None else eth1_info()
    eth_ok = eth["carrier"] and bool(eth["gateway"])
    if wifi_ip and (cfg.get("prefer") == "wifi" or not eth_ok):
        return "wifi"
    return "ethernet" if eth_ok else "none"


def ensure_arp():
    """Two WAN ports on one subnet (e.g. a hotel room jack and its Wi-Fi) make
    Linux answer ARP for either address on either port, so replies arrive on
    the wrong one. Answer only for the port's own address."""
    for dev in (IFACE, "eth1"):
        for key, val in (("arp_ignore", "1"), ("arp_announce", "2")):
            path = "/proc/sys/net/ipv4/conf/%s/%s" % (dev, key)
            try:
                with open(path) as f:
                    if f.read().strip() == val:
                        continue
                with open(path, "w") as f:
                    f.write(val)
            except OSError:
                pass


def apply_net(lease, cfg):
    ip, subnet, router = lease.get("ip"), lease.get("subnet"), lease.get("router")
    sig = (ip, subnet, router, wan_choice(cfg, ip or ""))
    if sig == STATE["net_sig"] and not due("net", 30):
        if ip:
            announce(ip)
        return
    STATE["net_sig"] = sig
    if not (ip and subnet and router):
        clear_net()
        return
    net = ipaddress.IPv4Network("%s/%s" % (ip, subnet), strict=False)
    cidr = "%s/%d" % (ip, net.prefixlen)
    rc, out = run(["ip", "-4", "-o", "addr", "show", "dev", IFACE])
    if cidr not in out or "noprefixroute" not in out:
        # noprefixroute: keep the subnet out of the main table, where it would
        # shadow Ethernet if both uplinks sit on the same network
        run(["ip", "-4", "addr", "flush", "dev", IFACE])
        run(["ip", "addr", "add", cidr, "dev", IFACE, "noprefixroute"])
        STATE.update(garp=0.0, garp_first=True)
    ensure_arp()
    announce(ip)
    run(["ip", "route", "replace", str(net), "dev", IFACE, "src", ip, "table", TABLE])
    run(["ip", "route", "replace", "default", "via", router.split()[0], "dev", IFACE,
         "table", TABLE])
    # Traffic that is already Wi-Fi's (its address, or bound to sta0) always uses it
    ensure_rule("32400", "from %s" % ip, "from %s lookup %s" % (ip, TABLE))
    # ...and so does its own subnet, ahead of UniFi's main table (pref 32000).
    # UniFi sets arp_filter=1 on every interface, so the kernel only answers ARP
    # on sta0 if a route lookup from our address picks sta0. With the Ethernet
    # WAN on the same subnet, main's eth1 route would win, ARP requests for the
    # Wi-Fi address would go unanswered, and nothing could reach it.
    ensure_rule("31990", "from %s to %s" % (ip, net), "from %s to %s lookup %s" % (ip, net, TABLE))
    ensure_rule("32402", "oif %s" % IFACE, "from all oif %s lookup %s" % (IFACE, TABLE))
    primary = wan_choice(cfg, ip)
    if primary == "wifi":
        ensure_rule("32401", "iif br0", "from all iif br0 lookup %s" % TABLE)
        ensure_rule("32503", "", "from all lookup %s" % TABLE)
    else:
        for pref in ("32401", "32503"):
            while run(["ip", "rule", "del", "pref", pref])[0] == 0:
                pass


def announce(ip):
    """Gratuitous ARP from sta0, every 2 minutes. If Ethernet is on the same
    network, the upstream router may still map our Wi-Fi address to the
    Ethernet port's MAC and send Wi-Fi replies to the wrong port."""
    now = time.time()
    # right away, again 10 s later (the first can land before the upstream
    # router is ready), then every 2 minutes
    if now < STATE["garp"]:
        return
    STATE["garp"] = now + (10 if STATE.get("garp_first") else 120)
    STATE["garp_first"] = not STATE.get("garp_first")
    run(["arping", "-U", "-c", "2", "-w", "1", "-I", IFACE, "-S", ip, ip], 5)


def set_primary(primary, wifi_ip):
    old = STATE["primary"]
    if primary == old:
        return
    STATE["primary"] = primary
    if old:
        log({"wifi": "using the Wi-Fi uplink for internet",
             "ethernet": "using Ethernet for internet" + (" (Wi-Fi on standby)" if wifi_ip else ""),
             "none": "no uplink available"}[primary])
    # flows NATed to the old uplink's address can't continue on the new one
    if old == "wifi" and wifi_ip:
        run(["conntrack", "-D", "--reply-dst", wifi_ip], 10)
    elif old == "ethernet" and primary == "wifi":
        eth_ip = STATE.get("eth_ip", "")
        if eth_ip:
            run(["conntrack", "-D", "--reply-dst", eth_ip], 10)


def clear_net():
    del_rules()
    run(["ip", "route", "flush", "table", TABLE])
    if iface_exists():
        run(["ip", "-4", "addr", "flush", "dev", IFACE])


def ensure_chain(table, chain, hook, rules, ipt="iptables"):
    base = [ipt, "-w", "-t", table]
    run(base + ["-N", chain])
    rc, out = run(base + ["-S", chain])
    have = [l for l in out.splitlines() if l.startswith("-A ")]
    want = ["-A %s %s" % (chain, r) for r in rules]
    if have != want:
        run(base + ["-F", chain])
        for r in rules:
            run(base + ["-A", chain] + r.split())
    if run(base + ["-C", hook, "-j", chain])[0] != 0:
        run(base + ["-I", hook, "1", "-j", chain])


def ensure_firewall():
    est = "-i %s -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT" % IFACE
    ensure_chain("filter", "TRAVEL_IN", "INPUT", [
        est,
        "-i %s -p udp -m udp --sport 67 --dport 68 -j ACCEPT" % IFACE,
        "-i %s -j DROP" % IFACE,
    ])
    ensure_chain("filter", "TRAVEL_FWD", "FORWARD", [est, "-i %s -j DROP" % IFACE])
    ensure_chain("nat", "TRAVEL_NAT", "POSTROUTING", ["-o %s -j MASQUERADE" % IFACE])
    for hook, chain in (("INPUT", "TRAVEL_IN6"), ("FORWARD", "TRAVEL_FWD6")):
        ensure_chain("filter", chain, hook, ["-i %s -j DROP" % IFACE], ipt="ip6tables")


CHECK_URL = "http://cp.cloudflare.com/generate_204"   # no Google; plain HTTP so portals can redirect it


def check_every(cfg):
    """Seconds between internet checks: right away after (re)connecting, often
    while a login page is up, rarely once online. Keep-alive checks every 2
    minutes, which stops portals that log idle devices out."""
    online = 120 if cfg.get("keepalive") else 300
    return {"unknown": 0, "captive": 15, "offline": 30}.get(STATE["internet"], online)


def check_internet():
    rc, out = run(["curl", "-s", "-m", "5", "--interface", IFACE, "-o", "/dev/null",
                   "-w", "%{http_code} %{redirect_url}", CHECK_URL], timeout=8)
    parts = out.split(" ", 1)
    code = parts[0] if parts else ""
    if code == "204":
        STATE.update(internet="online", portal_url="")
    elif code in ("200", "301", "302", "303", "307", "308"):
        url = parts[1].strip() if len(parts) > 1 else ""
        STATE.update(internet="captive", portal_url=url or "http://neverssl.com/")
    else:
        STATE.update(internet="offline", portal_url="", garp=0.0, garp_first=True)
    STATE["last_check"] = time.time()


# ---------------------------------------------------------------- nginx hook
NGINX_SRC = BASE + "/nginx/shared-runnable-travel.conf"
NGINX_DIR = "/data/unifi-core/config/http/colocated/travel"
NGINX_DST = NGINX_DIR + "/shared-runnable-travel.conf"


LCD_SOCK = "/tmp/ui_uds_server"          # udr-ui, UniFi's front-screen program
LCD_BACKLIGHT = "/sys/class/backlight/backlight/brightness"
LCD_FB = "/dev/fb0"                      # the panel itself: 160x80, RGB565
HOSTAPD_CTRL = "/run/hostapd"


def lcd_cmd(command, parameter=None):
    """Send one command to udr-ui (what `udr-ui --command ...` does, minus a
    5 MB process). udr-ui logs every command to /var/log/ui.log on the flash."""
    msg = {"command": command, "sender": "travel"}
    if parameter is not None:
        msg["parameter"] = parameter
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sk:
            sk.settimeout(3)
            sk.connect(LCD_SOCK)
            sk.sendall(json.dumps(msg).encode())
            return json.loads(sk.recv(4096).decode() or "{}")
    except (OSError, ValueError):
        return None


def lcd_screen():
    r = (lcd_cmd("dump") or {}).get("response") or {}
    return r.get("screen"), bool(r.get("night.mode"))


def lcd_release():
    """Hand the screen back to udr-ui (a restart puts it back to its own idle screen)."""
    if lcd_screen()[0] == "test.image":
        run(["systemctl", "restart", "udr-ui"])
    for old in glob.glob(RUN + "/lcd-*.png"):
        os.unlink(old)
    STATE["lcd"], STATE["lcd_shown"], STATE["lcd_fb"] = False, None, None


def unescape_ssid(s):
    """wpa_supplicant/hostapd print non-ASCII SSID bytes as \\xNN."""
    if "\\" not in s:
        return s
    try:
        return s.encode("latin1").decode("unicode_escape").encode("latin1").decode("utf-8", "replace")
    except (UnicodeError, ValueError):
        return s


def local_wifi():
    """The router's own access points, from hostapd's control sockets:
    (SSIDs, number of connected devices). Refreshed every 30 s."""
    if not due("ap_info", 30) and "ap_info" in STATE:
        return STATE["ap_info"]
    names, devices = [], 0
    for path in sorted(glob.glob(HOSTAPD_CTRL + "/*")):
        if path.endswith(".pid"):
            continue
        local = "%s/.hapd-%d" % (RUN, os.getpid())
        try:
            os.unlink(local)
        except OSError:
            pass
        ssid = ""
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sk:
                sk.bind(local)
                sk.settimeout(2)
                sk.connect(path)
                sk.send(b"GET_CONFIG")
                ssid = kv(sk.recv(4096).decode(errors="replace")).get("ssid", "")
                sk.send(b"STATUS")
                st = kv(sk.recv(8192).decode(errors="replace"))
                devices += sum(int(v) for k, v in st.items()
                               if k.startswith("num_sta[") and v.isdigit())
        except OSError:
            pass
        finally:
            try:
                os.unlink(local)
            except OSError:
                pass
        ssid = unescape_ssid(ssid)
        if ssid and ssid not in names:
            names.append(ssid)
    STATE["ap_info"] = (names, devices)
    return names, devices


def uplink_rate(dev):
    """Bits per second through dev, download and upload together, over the
    last 6 s or so (from the kernel's byte counters, sampled every tick)."""
    try:
        total = 0
        for d in ("rx", "tx"):
            with open("/sys/class/net/%s/statistics/%s_bytes" % (dev, d)) as f:
                total += int(f.read())
    except (OSError, ValueError):
        STATE["rate"] = []
        return None
    now, s = time.monotonic(), STATE["rate"]
    if s and (s[-1][0] != dev or total < s[-1][2]):    # other uplink, or counters reset
        del s[:]
    s.append((dev, now, total))
    while len(s) > 2 and now - s[1][1] >= 6:
        s.pop(0)
    dt = now - s[0][1]
    return (total - s[0][2]) * 8 / dt if dt >= 2 else None


def fmt_rate(bps):
    if bps < 1e6:
        return "%d kbps" % round(bps / 1e3)
    m = bps / 1e6
    return "%.1f Mbps" % m if m < 9.95 else "%d Mbps" % round(m)


def lcd_content(cfg):
    """What the front screen says: the uplink carrying the internet right now
    (the Wi-Fi network's name, or Ethernet) with its current speed, and the
    network we broadcast. The speed is marked live: lcd_fb draws it."""
    primary = STATE["primary"]
    dev = {"wifi": IFACE, "ethernet": "eth1"}.get(primary)
    rate = uplink_rate(dev) if dev else None
    online = {"badge": fmt_rate(rate) if rate is not None else "Online", "color": "green", "live": True}
    if primary == "wifi":
        up = {"label": "UPL", "text": unescape_ssid(STATE.get("ssid", "")) or "Wi-Fi"}
        up.update({"online": online,
                   "captive": {"badge": "Login needed", "color": "amber"},
                   "offline": {"badge": "No internet", "color": "red"}}.get(
            STATE["internet"], {"badge": "Checking", "color": "amber"}))
    elif primary == "ethernet":
        up = dict(online, label="UPL", text="Ethernet")
    else:
        STATE["rate"] = []
        searching = cfg["enabled"] and cfg["networks"]
        up = {"label": "UPL", "text": "Searching…" if searching else "Not connected", "dim": True,
              "badge": "Offline", "color": "red"}
    aps, devices = local_wifi()
    if aps:
        ap = {"label": "Wi-Fi", "text": " · ".join(aps),
              "badge": "%d device%s" % (devices, "" if devices == 1 else "s") if devices else "No devices",
              "color": "blue" if devices else "grey"}
    else:
        ap = {"label": "Wi-Fi", "text": "Off", "dim": True}
    return [up, ap]


def lcd_static(content):
    """content without the live speed: what needs a new picture through udr-ui."""
    return [dict(s, badge="") if s.get("live") else s for s in content]


def lcd_module():
    if BASE + "/lcd" not in sys.path:
        sys.path.insert(0, BASE + "/lcd")
    return importlib.import_module("screen")


def lcd_fb_read():
    try:
        with open(LCD_FB, "rb") as f:
            return f.read(160 * 80 * 2)
    except OSError:
        return None


def lcd_fb(content):
    """Draw a new uplink speed straight onto the panel. Through udr-ui each
    picture would add to /var/log/ui.log, on a flash partition that is never
    rotated, every few seconds. Only over our own picture: if the panel holds
    anything but what we drew last, udr-ui has drawn since (one of its own
    screens, or our picture again), so ask it what it shows, once a minute
    at most, and draw only if that is still our picture."""
    try:
        frame = lcd_module().rgb565(content)
        with open(LCD_FB, "r+b") as f:
            if f.read(len(frame)) != STATE["lcd_fb"]:
                if not due("lcd_fb_check", 60) or lcd_screen()[0] != "test.image":
                    return
            f.seek(0)
            f.write(frame)
        STATE["lcd_fb"], STATE["lcd_live"] = frame, content
    except Exception as e:                      # never let the screen stop the agent
        if due("lcd_err", 3600):
            log("front screen: %s" % e)


def lcd_draw(content):
    """Render the picture (only when it changed) and return its path. A new
    file name each time, so udr-ui can't show a cached copy."""
    try:
        layout = os.path.getmtime(BASE + "/lcd/screen.py")   # redraw after a layout update
    except OSError:
        layout = 0
    key = hashlib.sha1(json.dumps([content, layout], sort_keys=True).encode()).hexdigest()[:10]
    path = "%s/lcd-%s.png" % (RUN, key)
    if not os.path.exists(path):
        lcd_module().render(content, path)
        for old in glob.glob(RUN + "/lcd-*.png"):
            if old != path:
                os.unlink(old)
    return path


def ensure_lcd(cfg):
    """Show the uplink and broadcast network names on the front screen whenever
    UniFi has nothing to say.

    udr-ui owns the screen: when idle, at night and after a restart it shows
    "blank" with the backlight off, and it shows its own messages (setup,
    locate, updates, errors). Our picture only goes up over that blank screen,
    and over UniFi's "No Internet" screen while the Wi-Fi uplink is online
    (UniFi doesn't know about it). A new picture is sent as soon as the names
    or the status change; a new speed goes straight to the panel (lcd_fb).
    Otherwise udr-ui is only asked while the screen is dark (once a minute)
    or every 10 minutes for night mode (22:00-08:00 by default), because it
    logs every request to the flash."""
    if cfg.get("lcd", "status") == "off":
        if STATE["lcd"] is not False:
            lcd_release()
        return
    try:
        with open(LCD_BACKLIGHT) as f:
            lit = f.read().strip() != "0"
    except OSError:
        return
    content = lcd_content(cfg)
    static = lcd_static(content)
    changed = STATE.get("lcd_shown") is not None and static != STATE.get("lcd_shown")
    if STATE["lcd"] and not changed and lit and STATE.get("lcd_shown") is not None \
            and content != STATE.get("lcd_live") and due("lcd_speed", 6):
        lcd_fb(content)                         # a new speed, every 6 s at most
    if STATE["lcd"] and not changed and not (due("lcd_night", 600) if lit else due("lcd", 60)):
        return
    screen, night = lcd_screen()
    STATE["lcd"] = True                         # checked; from here on only on the timers above
    if screen is None:
        return
    wifi_online = STATE["primary"] == "wifi" and STATE["internet"] == "online"
    if screen not in ("blank", "test.image") and not (screen == "error.internet" and wifi_online):
        STATE["lcd_shown"] = None
        return                                  # UniFi is showing something that matters
    if night:
        if lit and screen == "test.image":
            lcd_cmd("test.backlight", "0")
        STATE["lcd_shown"] = None
        return
    if screen != "test.image" or static != STATE.get("lcd_shown"):
        try:
            lcd_cmd("test.image", lcd_draw(content))
            STATE.update(lcd_shown=static, lcd_live=content, lcd_fb=lcd_fb_read())
        except Exception as e:                  # a missing font must never stop the agent
            if due("lcd_err", 3600):
                log("front screen: %s" % e)
            return
    if not lit:
        lcd_cmd("test.backlight", "1")


def ensure_nginx():
    """unifi-core wipes colocated/ when it starts, so put the GUI hook back."""
    if time.time() - STATE.get("nginx_check", 0) < 10:
        return
    STATE["nginx_check"] = time.time()
    try:
        with open(NGINX_SRC) as f:
            want = f.read()
    except OSError:
        return
    try:
        with open(NGINX_DST) as f:
            if f.read() == want:
                return
    except OSError:
        pass
    os.makedirs(NGINX_DIR, exist_ok=True)
    with open(NGINX_DST, "w") as f:
        f.write(want)
    rc, out = run(["nginx", "-t"], timeout=20)
    if rc != 0:
        os.remove(NGINX_DST)   # never leave nginx unable to reload
        log("nginx rejected the travel hook: " + out.strip().splitlines()[-1])
        return
    run(["systemctl", "reload", "nginx"])
    log("restored GUI hook in nginx")



# ---------------------------------------------------------------- self-repair
# Firmware updates and UniFi's own provisioning can overwrite what install.sh
# set up outside /data (4.0.27 deleted our sysctl.d file, for one). Check it
# with plain file reads every 5 minutes; on drift, run install.sh in repair
# mode, which rewrites only what differs and never restarts the agent.
UNITS = "/etc/systemd/system"
ZRAM_DIR = "/data/zram"


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _masked(name):
    try:
        return os.readlink("%s/%s.service" % (UNITS, name)) == "/dev/null"
    except OSError:
        return False


def install_drift():
    """What install.sh set up that isn't in place any more (names for the log)."""
    d = []
    unit = _read(UNITS + "/travel-agent.service") or ""
    if "ExecStart=/usr/bin/python3 -u %s/agent.py" % BASE not in unit:
        d.append("agent service")
    elif not os.path.exists(UNITS + "/multi-user.target.wants/travel-agent.service"):
        d.append("agent autostart")
    if not _masked("analytic-report-monitor"):
        d.append("daily report off")
    cron = _read("/etc/cron.d/ubnt-report") or ""
    if any("ubnt_report_upload" in ln and not ln.lstrip().startswith("#") for ln in cron.splitlines()):
        d.append("report upload off")
    if os.path.exists("/var/run/cpuload"):
        d.append("stale CPU figure")
    # The speed-up, unless it was removed on purpose (zram/install.sh uninstall)
    if os.path.isdir(ZRAM_DIR) and not os.path.exists(ZRAM_DIR + "/.removed"):
        if not os.path.exists(UNITS + "/sysinit.target.wants/zram-swap.service"):
            d.append("zram service")
        if "\n/dev/zram0 " not in "\n" + (_read("/proc/swaps") or ""):
            d.append("zram swap")
        if (_read("/etc/sysctl.d/99_zz_zram.conf") or "").strip() != "vm.swappiness=60" \
                or (_read("/proc/sys/vm/swappiness") or "").strip() != "60":
            d.append("swappiness")
        if not _masked("networkd-dispatcher"):
            d.append("networkd-dispatcher off")
    return d


def _repair(drift):
    rc, out = run(["sh", BASE + "/install.sh", "repair"], timeout=180)
    last = (out.strip().splitlines() or [""])[-1]
    left = install_drift()
    if rc == 0 and not left:
        log("self-repair: put back %s" % ", ".join(drift))
    else:
        log("self-repair failed (%s): %s" % (", ".join(left or drift), last[:160]))
    STATE["repair"] = {"at": time.time(), "fixed": drift, "left": left}
    STATE["repairing"] = False


def ensure_installed():
    if STATE.get("repairing") or not due("install_check", 300):
        return
    drift = install_drift()
    if not drift:
        return
    # The same drift right after a repair attempt: try again only every 30 min
    last = STATE.get("repair") or {}
    if last.get("left") == drift and time.time() - last.get("at", 0) < 1800:
        return
    STATE["repairing"] = True
    threading.Thread(target=_repair, args=(drift,), daemon=True).start()


# ---------------------------------------------------------------- encrypted DNS
# Our own dnscrypt-proxy (it ships with the firmware) on 127.0.2.2, speaking
# DNS-over-HTTPS to a fixed server address, so no plain-text bootstrap lookup
# is needed. dnsmasq is pointed at it alone. Paused while a hotel login page
# is up (portals rely on their own DNS) and whenever it stops answering.
DOH_ADDR = "127.0.2.2"
DOH_CONF = RUN + "/dnscrypt.toml"
DOH_SERVERS = {
    "cloudflare": ("Cloudflare", "1.1.1.1", "cloudflare-dns.com", "/dns-query"),
    "quad9": ("Quad9", "9.9.9.9", "dns.quad9.net", "/dns-query"),
}


def doh_stamp(addr, host, path):
    def lp(b):
        return bytes([len(b)]) + b
    props = (1 | 2).to_bytes(8, "little")          # DNSSEC, no logs
    raw = b"\x02" + props + lp(addr.encode()) + b"\x00" + lp(host.encode()) + lp(path.encode())
    return "sdns://" + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def doh_toml(provider):
    name, addr, host, path = DOH_SERVERS[provider]
    return "\n".join([
        "listen_addresses = ['%s:53']" % DOH_ADDR,
        "server_names = ['%s']" % provider,
        "ipv4_servers = true", "ipv6_servers = false",
        "dnscrypt_servers = false", "doh_servers = true",
        "require_dnssec = false", "require_nolog = false", "require_nofilter = false",
        "timeout = 4000", "keepalive = 30",
        "fallback_resolvers = ['%s:53']" % addr,
        "ignore_system_dns = true", "netprobe_timeout = 0",
        "block_ipv6 = false", "cache = true", "cache_size = 1024",
        "cache_min_ttl = 60", "cache_max_ttl = 86400",
        "cache_neg_min_ttl = 30", "cache_neg_max_ttl = 600",
        "",
        "[static]",
        "  [static.'%s']" % provider,
        "  stamp = '%s'" % doh_stamp(addr, host, path),
        "",
    ])


def find_doh():
    found = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                with open("/proc/%s/cmdline" % d, "rb") as f:
                    argv = f.read().decode(errors="replace").split("\0")
            except OSError:
                continue
            if argv[0].endswith("dnscrypt-proxy") and DOH_CONF in argv:
                found.append(int(d))
    return found


def stop_doh():
    for pid in find_doh():
        PidProc(pid).send_signal(signal.SIGTERM)
    STATE.update(doh=None, doh_state="off", doh_fail=0)


def ensure_doh(cfg):
    provider = cfg.get("doh")
    if provider not in DOH_SERVERS:
        if STATE["doh"] or find_doh():
            stop_doh()
            log("encrypted DNS off")
        return
    body = doh_toml(provider)
    try:
        with open(DOH_CONF) as f:
            same = f.read() == body
    except OSError:
        same = False
    p = STATE["doh"]
    if p is None:
        pids = find_doh()
        p = STATE["doh"] = PidProc(pids[0]) if pids else None
    if p is not None and p.poll() is None and same:
        doh_health()
        return
    if p is not None and p.poll() is None:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(3)
        except subprocess.TimeoutExpired:
            p.kill()
    with open(DOH_CONF, "w") as f:
        f.write(body)
    STATE["doh"] = subprocess.Popen(["/usr/sbin/dnscrypt-proxy", "-config", DOH_CONF],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
    STATE.update(doh_state="starting", doh_fail=0, doh_check=0.0)
    log("encrypted DNS starting (%s)" % DOH_SERVERS[provider][0])


def dns_probe(server, name="cloudflare.com", timeout=2):
    """One A query over UDP; True if it gets a real answer."""
    import socket
    qid = os.urandom(2)
    q = qid + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
    q += b"".join(bytes([len(x)]) + x.encode() for x in name.split(".")) + b"\x00\x00\x01\x00\x01"
    sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sk.settimeout(timeout)
    try:
        sk.sendto(q, (server, 53))
        r = sk.recv(1500)
        return r[:2] == qid and (r[3] & 0x0F) == 0 and int.from_bytes(r[6:8], "big") > 0
    except OSError:
        return False
    finally:
        sk.close()


def doh_health():
    now = time.time()
    wait = 10 if STATE["doh_state"] in ("starting", "failing") else 60
    if now - STATE["doh_check"] < wait:
        return
    STATE["doh_check"] = now
    if dns_probe(DOH_ADDR):
        if STATE["doh_state"] != "ok":
            log("encrypted DNS working")
        STATE.update(doh_state="ok", doh_fail=0)
    else:
        STATE["doh_fail"] += 1
        if STATE["doh_fail"] >= 2 and STATE["doh_state"] != "failing":
            STATE["doh_state"] = "failing"
            log("encrypted DNS not answering; using regular DNS until it recovers")


def apply_dns(cfg, primary, lease):
    # Besides the main dnsmasq, UniFi runs one forwarder per wired WAN
    # (dnsmasq-eth1 on port 20201, fed by /run/dns.conf.d/resolv.eth1) and
    # steers LAN lookups to it while that WAN is up. Encrypted DNS covers all.
    wan_files = sorted(glob.glob("/run/dns.conf.d/resolv.*"))
    captive = primary == "wifi" and STATE["internet"] == "captive"
    if cfg.get("doh") in DOH_SERVERS and STATE["doh_state"] == "ok" and not captive:
        for path in [RESOLV] + wan_files:
            set_dns([DOH_ADDR], exclusive=True, path=path)
        return
    set_dns(lease.get("dns", "").split() if primary == "wifi" else [])
    for path in wan_files:
        set_dns([], path=path)


def doh_public(cfg):
    provider = cfg.get("doh")
    if provider not in DOH_SERVERS:
        return {"provider": "off", "state": "off"}
    st = STATE["doh_state"]
    if st == "ok" and STATE["primary"] == "wifi" and STATE["internet"] == "captive":
        st = "paused"
    return {"provider": provider, "name": DOH_SERVERS[provider][0], "state": st}


# ---------------------------------------------------------------- data usage
# Bytes through the Wi-Fi uplink, per network, so metered hotspots can be
# watched. Kept in /data (written at most every 2 minutes).
USAGE = BASE + "/usage.json"


def usage_db():
    if STATE["usage"] is None:
        try:
            with open(USAGE) as f:
                STATE["usage"] = json.load(f)
        except (OSError, ValueError):
            STATE["usage"] = {}
    return STATE["usage"]


def save_usage(force=False):
    if not STATE["usage_dirty"] or (not force and time.time() - STATE["usage_saved"] < 120):
        return
    tmp = USAGE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(STATE["usage"], f)
    os.replace(tmp, USAGE)
    STATE.update(usage_saved=time.time(), usage_dirty=False)


def track_usage():
    ssid = STATE.get("ssid", "") if STATE["wpa_state"] == "COMPLETED" else ""
    try:
        with open("/sys/class/net/%s/statistics/rx_bytes" % IFACE) as f:
            rx = int(f.read())
        with open("/sys/class/net/%s/statistics/tx_bytes" % IFACE) as f:
            tx = int(f.read())
    except (OSError, ValueError):
        ssid = ""
    last = STATE["usage_ctr"]
    if not ssid:
        STATE["usage_ctr"] = None
        save_usage()
        return
    STATE["usage_ctr"] = (ssid, rx, tx)
    if not last or last[0] != ssid:
        return
    drx = rx - last[1] if rx >= last[1] else rx      # counters reset with sta0
    dtx = tx - last[2] if tx >= last[2] else tx
    if drx or dtx:
        db = usage_db()
        u = db.setdefault(ssid, {"rx": 0, "tx": 0, "since": int(time.time()), "limit_mb": 0, "warned": False})
        u["rx"] += drx
        u["tx"] += dtx
        u["last"] = int(time.time())
        STATE["usage_dirty"] = True
        lim = u.get("limit_mb") or 0
        if lim and not u.get("warned") and u["rx"] + u["tx"] >= lim * 1e6:
            u["warned"] = True
            log("data limit reached on %s (%d MB)" % (ssid, lim))
    save_usage()


def usage_public():
    db = usage_db()
    out = []
    for ssid, u in db.items():
        total = u["rx"] + u["tx"]
        lim = u.get("limit_mb") or 0
        out.append({"ssid": ssid, "rx": u["rx"], "tx": u["tx"], "total": total,
                    "since": u.get("since", 0), "last": u.get("last", 0), "limit_mb": lim,
                    "over": bool(lim) and total >= lim * 1e6,
                    "near": bool(lim) and total >= lim * 0.8e6})
    return sorted(out, key=lambda x: -x["last"])


# ---------------------------------------------------------------- quality + auto-switch
# Every 10 s while connected: signal, a ping to the upstream gateway, and the
# download and upload traffic on the Wi-Fi uplink since the last sample. The
# last hour stays in memory (nothing is written to flash). If the signal
# stays weak and another saved network is much stronger, move to it.
QUALITY = collections.deque(maxlen=360)
QSTEP = 10


def ping_ms(dst, iface):
    rc, out = run(["ping", "-n", "-c", "1", "-W", "1", "-I", iface, dst], 3)
    m = re.search(r"time[=<]([\d.]+) ms", out)
    return round(float(m.group(1)), 1) if rc == 0 and m else None


def quality_loop():
    while True:
        time.sleep(QSTEP)
        try:
            sample_quality()
        except Exception as e:  # noqa: BLE001
            log("quality error: %r" % e)


def traffic_mbps():
    """(download, upload) in Mbit/s on the Wi-Fi uplink since the last call."""
    try:
        with open("/sys/class/net/%s/statistics/rx_bytes" % IFACE) as f:
            rx = int(f.read())
        with open("/sys/class/net/%s/statistics/tx_bytes" % IFACE) as f:
            tx = int(f.read())
    except (OSError, ValueError):
        STATE["q_ctr"] = None
        return None, None
    now, last = time.monotonic(), STATE.get("q_ctr")
    STATE["q_ctr"] = (now, rx, tx)
    if not last or rx < last[1] or tx < last[2] or now - last[0] < 1:
        return None, None                        # first sample, or counters reset
    dt = now - last[0]
    return round((rx - last[1]) * 8 / dt / 1e6, 2), round((tx - last[2]) * 8 / dt / 1e6, 2)


def sample_quality():
    if STATE["wpa_state"] != "COMPLETED":
        STATE["q_ctr"] = None
        if QUALITY and QUALITY[-1][1] is not None:
            QUALITY.append((int(time.time()), None, None, "", None, None))   # gap in the graph
        return
    lease = read_lease()
    gw = (lease.get("router") or "").split()
    rssi = None
    try:
        rssi = int(float(link_stats().get("sig_rssi", "")))
        if not -120 < rssi < 0:
            rssi = None
    except ValueError:
        pass
    rtt = ping_ms(gw[0], IFACE) if gw else None
    down, up = traffic_mbps()
    QUALITY.append((int(time.time()), rssi, rtt, STATE.get("ssid", ""), down, up))
    with LOCK:
        auto_switch(load_cfg(), rssi)


def quality_public():
    pts = list(QUALITY)
    pings = [p for p in pts if p[1] is not None]
    lost = sum(1 for p in pings if p[2] is None)
    return {"step": QSTEP, "t": [p[0] for p in pts], "rssi": [p[1] for p in pts],
            "rtt": [p[2] for p in pts],
            "down": [p[4] for p in pts], "up": [p[5] for p in pts],      # Mbit/s
            "loss_pct": round(100.0 * lost / len(pings), 1) if pings else None}


def wpa_networks():
    rc, out = wpa_cli("list_networks")
    nets = {}
    for line in out.splitlines()[1:]:
        f = line.split("\t")
        if len(f) >= 2 and f[0].isdigit():
            nets[f[1]] = f[0]
    return nets


def auto_switch(cfg, rssi):
    a = STATE["auto"]
    now = time.time()
    if a["enable_at"] and now >= a["enable_at"]:
        wpa_cli("enable_network", "all")       # select_network disabled the rest
        a["enable_at"] = 0.0
    saved = [n["ssid"] for n in cfg["networks"]]
    if not cfg.get("autoswitch") or len(saved) < 2 or rssi is None:
        a["phase"] = "idle"
        return
    recent = [p[1] for p in list(QUALITY)[-3:]]
    weak = len(recent) == 3 and all(r is not None and r < -72 for r in recent)
    if a["phase"] == "idle":
        if weak and now - a["last"] > 300:
            wpa_cli("scan")
            a.update(phase="scanning", t=now)
        return
    if now - a["t"] < 8:
        return
    a.update(phase="idle", last=now)
    cur = STATE.get("ssid", "")
    rc, out = wpa_cli("scan_results")
    best = {}
    for line in out.splitlines()[1:]:
        f = line.split("\t")
        if len(f) >= 5 and f[4] in saved and f[4] != cur:
            best[f[4]] = max(best.get(f[4], -200), int(f[2]))
    if not best:
        return
    ssid, sig = max(best.items(), key=lambda kv: kv[1])
    if sig >= rssi + 10:
        nid = wpa_networks().get(ssid)
        if nid:
            log("signal weak on %s (%d dBm); switching to %s (%d dBm)" % (cur, rssi, ssid, sig))
            wpa_cli("select_network", nid)
            a["enable_at"] = now + 45


# ---------------------------------------------------------------- band switch
def pace_scans(connected):
    """Each scan takes the radio (and its APs) off-channel. Scan every 5 s for
    the first minute without a network, then every 30 s."""
    now = time.time()
    if connected:
        STATE["disc_since"] = 0.0
        want = 5
    else:
        if not STATE["disc_since"]:
            STATE["disc_since"] = now
        want = 5 if now - STATE["disc_since"] < 60 else 30
    if want != STATE["scan_interval"]:
        if wpa_cli("scan_interval", str(want))[0] == 0:
            STATE["scan_interval"] = want


def start_radio_trial(cfg, radio):
    prev = cfg["radio"]
    cfg["radio"] = radio
    save_cfg(cfg)
    STATE["radio_trial"] = {"from": prev, "to": radio, "until": time.time() + RADIO_TRIAL_SECS}
    STATE["disc_since"] = 0.0
    log("uplink radio set to %s (switching back to %s in %d s if nothing connects)"
        % (NAMES[radio], NAMES[prev], RADIO_TRIAL_SECS))


def check_radio_trial(cfg, connected):
    t = STATE["radio_trial"]
    if not t:
        return
    if cfg["radio"] != t["to"]:
        STATE["radio_trial"] = None
    elif connected:
        STATE["radio_trial"] = None
        log("uplink connected on %s" % NAMES[t["to"]])
    elif time.time() > t["until"]:
        STATE["radio_trial"] = None
        cfg["radio"] = t["from"]
        save_cfg(cfg)
        log("no saved network found on %s; switched back to %s" % (NAMES[t["to"]], NAMES[t["from"]]))


# ---------------------------------------------------- band memory + auto band
PROBE_IFACE = "sta1"              # temporary second client, only while scanning
PROBE_CTRL = RUN + "/probe"
PROBE_CONF = RUN + "/probe.conf"
PROBE_PID = RUN + "/probe.pid"
PROBE_EVERY = 120                 # s between scans of the other band while offline
AUTOBAND_AFTER = 30               # s with no internet at all before looking
AUTOBAND_COOLDOWN = 600           # s before trying a band again after it didn't work


def remember_band(cfg, ssid):
    """Saved networks remember the band they last connected on."""
    ssid = unescape_ssid(ssid)
    for n in cfg["networks"]:
        if n["ssid"] == ssid and n.get("band") != cfg["radio"]:
            n["band"] = cfg["radio"]
            save_cfg(cfg)
            log("%s remembered as a %s network" % (ssid, NAMES[cfg["radio"]]))


def probe_cleanup():
    try:
        with open(PROBE_PID) as f:
            PidProc(int(f.read().strip())).kill()
    except (OSError, ValueError):
        pass
    if os.path.exists("/sys/class/net/" + PROBE_IFACE):
        run(["wlanconfig", PROBE_IFACE, "destroy"])
    for path in (PROBE_CONF, PROBE_PID):
        try:
            os.unlink(path)
        except OSError:
            pass


def probe_band(radio):
    """Scan the other band without touching the uplink: a temporary second
    client interface on that radio with its own wpa_supplicant (no networks
    configured, so it never associates). About 20 s; runs in a thread."""
    dev = RADIOS[radio]
    nets = {}
    try:
        probe_cleanup()
        rc, out = run(["wlanconfig", PROBE_IFACE, "create", "wlandev", dev, "wlanmode", "sta", "nosbeacon"])
        if rc != 0:
            log("band probe: wlanconfig failed: " + out.strip())
            return
        for v in [PROBE_IFACE] + ap_vaps(dev):  # keep that radio's APs on the air
            run(["iwpriv", v, "athnewind", "1"], 5)
        run(["sysctl", "-q", "-w", "net.ipv6.conf.%s.disable_ipv6=1" % PROBE_IFACE])
        run(["ip", "link", "set", PROBE_IFACE, "up"])
        os.makedirs(PROBE_CTRL, exist_ok=True)
        with open(PROBE_CONF, "w") as f:
            f.write("ctrl_interface=%s\nupdate_config=0\nap_scan=1\n" % PROBE_CTRL)
        run(["wpa_supplicant", "-B", "-D", "nl80211", "-i", PROBE_IFACE, "-c", PROBE_CONF,
             "-P", PROBE_PID], 10)
        ctrl = os.path.join(PROBE_CTRL, PROBE_IFACE)
        time.sleep(2)
        end, seen = time.time() + 30, 0
        lines = []
        while time.time() < end:
            wpa_cli("scan", ctrl=ctrl)          # FAIL-BUSY during its own first scan: fine
            time.sleep(4)
            rc, out = wpa_cli("scan_results", ctrl=ctrl)
            lines = out.splitlines()[1:] if rc == 0 else []
            if lines and len(lines) == seen:    # results have settled
                break
            seen = len(lines)
        for line in lines:
            f = line.split("\t")
            if len(f) >= 5 and f[4]:
                ssid, sig = unescape_ssid(f[4]), int(f[2])
                nets[ssid] = max(sig, nets.get(ssid, -999))
    except Exception as e:                      # never take the agent down
        log("band probe failed: %s" % e)
    finally:
        probe_cleanup()
        STATE["probe"] = {"radio": radio, "when": time.time(), "nets": nets}
        STATE["probe_busy"] = False


def auto_band(cfg):
    """With no internet at all (no Ethernet, Wi-Fi not connected) for a while,
    look for a saved network on the other band, and switch bands if one is
    there and none is in range on this band. The switch is a radio trial, so
    it switches back if nothing connects; a band that didn't work isn't tried
    again for 10 minutes."""
    now = time.time()
    if (not cfg.get("autoband", True) or not (cfg["enabled"] and cfg["networks"])
            or STATE["radio_trial"] or STATE["primary"] != "none"
            or STATE["wpa_state"] == "COMPLETED"):
        STATE["offline_since"] = 0.0
        return
    if not STATE["offline_since"]:
        STATE["offline_since"] = now
    if now - STATE["offline_since"] < AUTOBAND_AFTER:
        return
    other = "5g" if cfg["radio"] == "2g" else "2g"
    if now < STATE["band_cooldown"].get(other, 0):
        return
    # only networks that may live on the other band (known there, or never connected)
    wanted = {n["ssid"] for n in cfg["networks"] if n.get("band") in (other, None)}
    if not wanted or STATE["probe_busy"]:
        return
    p = STATE["probe"]
    if not p or p["radio"] != other or now - p["when"] > PROBE_EVERY:
        STATE["probe_busy"] = True
        threading.Thread(target=probe_band, args=(other,), daemon=True).start()
        return
    found = sorted((s for s in wanted if s in p["nets"]), key=lambda s: -p["nets"][s])
    if not found:
        return
    # A saved network in range here means wpa_supplicant is already trying it
    # (weak signal, wrong password...): switching bands wouldn't help.
    rc, out = wpa_cli("scan_results")
    here = {unescape_ssid(l.split("\t")[4]) for l in out.splitlines()[1:]
            if rc == 0 and len(l.split("\t")) >= 5}
    if any(n["ssid"] in here for n in cfg["networks"]):
        return
    STATE["band_cooldown"][other] = now + AUTOBAND_COOLDOWN
    STATE["probe"] = None
    log("no internet; saved network %s is on %s (%d dBm), switching bands"
        % (found[0], NAMES[other], p["nets"][found[0]]))
    start_radio_trial(cfg, other)


# ---------------------------------------------------------------- loop
def tick():
    ensure_nginx()
    ensure_installed()
    cfg = load_cfg()
    lease = tick_uplink(cfg)
    wifi_ip = lease.get("ip", "")
    primary = wan_choice(cfg, wifi_ip)
    set_primary(primary, wifi_ip)
    auto_band(cfg)
    ensure_doh(cfg)
    apply_dns(cfg, primary, lease)
    track_usage()
    ensure_lcd(cfg)


def tick_uplink(cfg):
    """Bring the Wi-Fi uplink to the configured state; returns its lease."""
    want = cfg["enabled"] and bool(cfg["networks"])
    scanning = time.time() < STATE["scan_hold_until"]
    if not want and not scanning:
        if iface_exists() or STATE["wpa"]:
            destroy_iface()
        return {}
    if not ensure_iface(cfg):
        return {}
    if due("fw", 60):
        ensure_firewall()
    ensure_wpa(cfg if want else dict(cfg, enabled=False))
    if not want:
        stop_proc("dhcp")
        clear_net()
        return {}
    ensure_dhcp()
    st = wpa_status(stats=False)
    state, bssid = st.get("wpa_state", ""), st.get("bssid", "")
    if state != STATE["wpa_state"] or bssid != STATE["bssid"]:
        log("wifi %s %s %s" % (state, st.get("ssid", ""), bssid))
        if state == "COMPLETED":
            dhcp_signal(signal.SIGUSR1)          # renew on (re)association
            remember_band(cfg, st.get("ssid", ""))
        elif STATE["wpa_state"] == "COMPLETED":
            dhcp_signal(signal.SIGUSR2)          # release when we lose the AP
        STATE.update(wpa_state=state, bssid=bssid, internet="unknown")
    STATE["ssid"] = st.get("ssid", "") if state == "COMPLETED" else ""
    connected = state == "COMPLETED"
    keep_aps_up(RADIOS.get(cfg["radio"], "wifi0"), connected)
    pace_scans(connected)
    check_radio_trial(cfg, connected)
    lease = read_lease() if state == "COMPLETED" else {}
    apply_net(lease, cfg)
    if lease.get("ip") and time.time() - STATE["last_check"] > check_every(cfg):
        check_internet()
    return lease


def loop():
    while True:
        with LOCK:
            try:
                tick()
            except Exception as e:  # noqa: BLE001
                log("tick error: %r" % e)
        time.sleep(3)


# ---------------------------------------------------------------- speed test
# Uses Ubiquiti's own ui-speed CLI (ships with the firmware), bound to whichever
# WAN is active, so it measures the router's connection, not a client's Wi-Fi.
SPEED_HIST = BASE + "/speedtests.json"
SPEED_PHASES = {0: "starting", 1: "starting", 2: "latency", 3: "download",
                4: "upload", 5: "finishing", 6: "done"}
SPEED = {"running": False}
SPEED_LOCK = threading.Lock()


def speed_history():
    try:
        with open(SPEED_HIST) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def speed_public():
    with SPEED_LOCK:
        return {k: v for k, v in SPEED.items() if not k.startswith("_")}


def speed_start(direction="both"):
    with SPEED_LOCK:
        if SPEED.get("running"):
            return {"error": "a speed test is already running"}
    st = wpa_status() if iface_exists() else {}
    lease = read_lease() if st.get("wpa_state") == "COMPLETED" else {}
    active = wan_choice(load_cfg(), lease.get("ip", ""))
    if active == "wifi":
        iface, via = IFACE, "Wi-Fi uplink · " + st.get("ssid", "")
    elif active == "ethernet":
        iface, via = "eth1", "Ethernet WAN"
    else:
        return {"error": "no internet connection to test"}
    do_up = direction in ("both", "up")
    # ui-speed gives latency, download and provider info; its upload reads far
    # too low on this hardware (1-4 Mb/s vs ~35 real), so upload is measured
    # separately in speed_upload().
    cmd = ["ui-speed", "test", "--intf", iface, "-o", "json", "-i", "500",
           "-d", "down", "--durMax", "10", "--report=false"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         universal_newlines=True, start_new_session=True)
    with SPEED_LOCK:
        SPEED.clear()
        SPEED.update(running=True, phase="starting", iface=iface, via=via,
                     started=int(time.time()), down=None, up=None, latency=None,
                     isp="", public_ip="", server="", error="", _proc=p, _stopped=False,
                     _up=do_up, _upprocs=[])
    threading.Thread(target=speed_reader, args=(p,), daemon=True).start()
    threading.Timer(45, lambda: p.poll() is None and p.kill()).start()   # hard stop
    log("speed test started on " + iface)
    return speed_public()


def speed_reader(p):
    for line in p.stdout:
        try:
            j = json.loads(line)
        except ValueError:
            continue
        with SPEED_LOCK:
            SPEED["phase"] = SPEED_PHASES.get(j.get("state"), SPEED["phase"])
            if j.get("latency") is not None:
                SPEED["latency"] = j["latency"]
            if j.get("down") is not None:
                SPEED["down"] = round(j["down"] / 1e6, 1)
            ip = j.get("ipStats") or {}
            if ip:
                SPEED["isp"], SPEED["public_ip"] = ip.get("isp") or ip.get("org", ""), ip.get("ip", "")
            srv = j.get("servers") or []
            if srv:
                names = ["%s (%s)" % (s.get("provider", "?"), s.get("city", "?")) for s in srv[:2]]
                SPEED["server"] = ", ".join(names) + (" +%d more" % (len(srv) - 2) if len(srv) > 2 else "")
    rc = p.wait()
    with SPEED_LOCK:
        go_up = SPEED["phase"] == "done" and SPEED.get("_up") and not SPEED.get("_stopped")
        if go_up:
            SPEED["phase"] = "upload"
    if go_up:
        ok = speed_upload(SPEED["iface"])
        with SPEED_LOCK:
            SPEED["phase"] = "done" if ok else ("stopped" if SPEED.get("_stopped") else "error")
            if not ok and not SPEED.get("_stopped"):
                SPEED["error"] = "upload test failed"
    with SPEED_LOCK:
        SPEED["running"] = False
        SPEED["finished"] = int(time.time())
        if SPEED["phase"] != "done":
            SPEED["phase"] = "stopped" if SPEED.get("_stopped") else "error"
            if not SPEED.get("_stopped"):
                SPEED["error"] = "speed test failed (exit %s)" % rc
            result = None
        else:
            result = {k: SPEED[k] for k in ("started", "via", "down", "up", "latency", "isp", "public_ip")}
    if result:
        hist = ([result] + speed_history())[:10]
        with open(SPEED_HIST + ".tmp", "w") as f:
            json.dump(hist, f)
        os.replace(SPEED_HIST + ".tmp", SPEED_HIST)
        log("speed test: %s down / %s up Mb/s, %s ms" % (result["down"], result["up"], result["latency"]))
    else:
        log("speed test " + SPEED["phase"])


UPLOAD_URL = "https://speed.cloudflare.com/__up"


def speed_upload(iface, secs=8, streams=4):
    """Stream zeros to Cloudflare over `streams` connections for `secs`
    seconds and read the rate off the interface's tx byte counter (live, and
    without buffering anything in RAM). Returns True if it measured a rate."""
    counter = "/sys/class/net/%s/statistics/tx_bytes" % iface

    def tx():
        with open(counter) as f:
            return int(f.read())

    procs = []
    try:
        for _ in range(streams):
            with open("/dev/zero", "rb") as zero:
                procs.append(subprocess.Popen(
                    ["curl", "-s", "-m", str(secs + 2), "--interface", iface, "-X", "POST",
                     "-H", "Content-Type: application/octet-stream", "-T", "-",
                     "-o", "/dev/null", UPLOAD_URL],
                    stdin=zero, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True))
        with SPEED_LOCK:
            SPEED["_upprocs"] = procs
        samples, last, t_last = [], tx(), time.time()
        for _ in range(secs):
            time.sleep(1)
            if SPEED.get("_stopped") or all(p.poll() is not None for p in procs):
                break
            now, t_now = tx(), time.time()
            samples.append((now - last) * 8 / 1e6 / (t_now - t_last))
            last, t_last = now, t_now
            steady = samples[1:] or samples          # skip TCP ramp-up second
            with SPEED_LOCK:
                SPEED["up"] = round(sum(steady) / len(steady), 1)
        return len(samples) >= 3 and not SPEED.get("_stopped")
    except OSError:
        return False
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()


def speed_stop():
    with SPEED_LOCK:
        p = SPEED.get("_proc")
        if SPEED.get("running"):
            SPEED["_stopped"] = True
            if p and p.poll() is None:
                p.terminate()
            for u in SPEED.get("_upprocs") or []:
                if u.poll() is None:
                    u.kill()
    return speed_public()


# ---------------------------------------------------------------- API
def eth1_info():
    t, val = STATE["eth_cache"]
    if val is not None and time.time() - t < 2.5:
        return val
    val = eth1_info_now()
    STATE["eth_cache"] = (time.time(), val)
    return val


def eth1_info_now():
    rc, out = run(["ip", "-4", "-o", "addr", "show", "dev", "eth1"])
    ip = out.split()[3] if rc == 0 and len(out.split()) > 3 else ""
    try:
        with open("/sys/class/net/eth1/carrier") as f:
            carrier = f.read().strip() == "1"
    except OSError:
        carrier = False
    rc, route = run(["ip", "route", "show", "table", "201.eth1", "default"])
    gw = route.split()[2] if route.startswith("default via") else ""
    if ip:
        STATE["eth_ip"] = ip.split("/")[0]
    return {"carrier": carrier, "ip": ip, "gateway": gw}


def current_mac():
    try:
        with open("/sys/class/net/%s/address" % IFACE) as f:
            return f.read().strip()
    except OSError:
        return ""


def status():
    cfg = load_cfg()
    st = wpa_status() if iface_exists() else {}
    lease = read_lease() if st.get("wpa_state") == "COMPLETED" else {}
    eth = eth1_info()
    active = wan_choice(cfg, lease.get("ip", ""), eth)
    try:
        with open("/sys/block/zram0/mm_stat") as f:
            z = f.read().split()
        zram = {"stored_mb": round(int(z[0]) / 1048576), "ram_mb": round(int(z[2]) / 1048576)}
    except (OSError, IndexError, ValueError):
        zram = None
    t = STATE["radio_trial"]
    return {
        "enabled": cfg["enabled"],
        "radio": cfg["radio"],
        "radio_trial": {"from": t["from"], "to": t["to"],
                        "left": max(0, int(t["until"] - time.time()))} if t else None,
        "saved": [{"ssid": n["ssid"], "secured": bool(n.get("psk")), "band": n.get("band"),
                   "hidden": bool(n.get("hidden")), "priority": n.get("priority", 1)}
                  for n in sorted(cfg["networks"], key=lambda n: -int(n.get("priority", 1)))],
        "uplink": {
            "state": st.get("wpa_state", "OFF" if not iface_exists() else ""),
            "ssid": st.get("ssid", ""), "bssid": st.get("bssid", ""),
            "freq": st.get("freq", ""), "rssi": st.get("sig_rssi", ""),
            "noise": st.get("sig_noise", ""), "linkspeed": st.get("sig_linkspeed", ""),
            "ip": lease.get("ip", ""), "gateway": lease.get("router", ""),
            "dns": lease.get("dns", "").split(),
            "internet": STATE["internet"], "portal_url": STATE["portal_url"],
        },
        "ethernet": eth,
        "prefer": cfg["prefer"],
        "active_wan": active,
        "zram": zram,
        "mac": {"mode": (cfg.get("mac") or {}).get("mode", "default"),
                "addr": wanted_mac(cfg), "current": current_mac()},
        "keepalive": cfg.get("keepalive", False),
        "autoswitch": cfg.get("autoswitch", True),
        "autoband": cfg.get("autoband", True),
        "doh": doh_public(cfg),
        "lcd": cfg.get("lcd", "status"),
        "usage": usage_public(),
        "quality": quality_public(),
        "speed": speed_public(),
        "speed_history": speed_history()[:5],
        "events": STATE["events"][-10:],
    }


def scan():
    cfg = load_cfg()
    STATE["scan_hold_until"] = time.time() + 90
    if not ensure_iface(cfg):
        return {"error": "could not create Wi-Fi client interface"}
    ensure_wpa(cfg if cfg["enabled"] else dict(cfg, enabled=False))
    wpa_cli("scan")
    time.sleep(6)
    rc, out = wpa_cli("scan_results")
    best = {}
    for line in out.splitlines()[1:]:
        f = line.split("\t")
        if len(f) < 5 or not f[4]:
            continue
        bssid, freq, sig, flags, ssid = f[0], int(f[1]), int(f[2]), f[3], f[4]
        if "[MESH]" in flags:
            continue
        cur = best.get(ssid)
        if cur is None or sig > cur["signal"]:
            best[ssid] = {"ssid": ssid, "bssid": bssid, "freq": freq, "signal": sig,
                          "secured": any(x in flags for x in ("WPA", "RSN", "SAE", "WEP")),
                          "wpa3": "SAE" in flags, "enterprise": "EAP" in flags,
                          # WPA3-only: the driver can't join these (see wpa_network_block)
                          "wpa3_only": "SAE" in flags and "PSK" not in flags}
    return {"radio": cfg["radio"],
            "networks": sorted(best.values(), key=lambda n: -n["signal"])}


class Handler(BaseHTTPRequestHandler):
    server_version = "travel-agent"

    def log_message(self, fmt, *args):  # quiet
        pass

    def reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authed(self):
        # nginx's auth_request fills X-UserId only for a logged-in UniFi OS user
        return bool(self.headers.get("X-UserId"))

    def do_GET(self):
        if not self.authed():
            return self.reply(401, {"error": "login required"})
        if self.path.rstrip("/") in ("/status", ""):
            with LOCK:
                return self.reply(200, status())
        if self.path.rstrip("/") == "/clients":
            return self.reply(200, {"clients": lan_clients()})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        if not self.authed():
            return self.reply(401, {"error": "login required"})
        if self.headers.get("X-Travel") != "1":   # blocks cross-site form posts
            return self.reply(403, {"error": "missing X-Travel header"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except ValueError:
            return self.reply(400, {"error": "bad json"})
        path = self.path.rstrip("/")
        # Speed tests run in their own thread; don't hold the main lock for them.
        if path == "/speedtest/start":
            r = speed_start(str(data.get("direction", "both")))
            return self.reply(409 if r.get("error") else 200, r)
        if path == "/speedtest/stop":
            return self.reply(200, speed_stop())
        with LOCK:
            cfg = load_cfg()
            if path == "/scan":
                return self.reply(200, scan())
            if path == "/connect":
                ssid = str(data.get("ssid", ""))
                psk = str(data.get("psk", ""))
                if not ssid or len(ssid.encode()) > 32:
                    return self.reply(400, {"error": "SSID must be 1-32 bytes"})
                if psk and not (8 <= len(psk) <= 63 or len(psk) == 64):
                    return self.reply(400, {"error": "password must be 8-63 characters"})
                prio = max([int(x.get("priority", 1)) for x in cfg["networks"]] + [0]) + 1
                cfg["networks"] = [x for x in cfg["networks"] if x["ssid"] != ssid]
                cfg["networks"].append({"ssid": ssid, "psk": psk,
                                        "hidden": bool(data.get("hidden")), "priority": prio,
                                        # joined from this band's scan list (a typed-in
                                        # hidden network: unknown); corrected on connect
                                        "band": None if data.get("hidden") else cfg["radio"]})
                cfg["enabled"] = True
                save_cfg(cfg)
                log("saved network %s, connecting" % ssid)
            elif path == "/forget":
                ssid = str(data.get("ssid", ""))
                cfg["networks"] = [x for x in cfg["networks"] if x["ssid"] != ssid]
                save_cfg(cfg)
                log("forgot network %s" % ssid)
            elif path == "/enable":
                cfg["enabled"] = bool(data.get("enabled", True))
                save_cfg(cfg)
                log("uplink %s" % ("enabled" if cfg["enabled"] else "disabled"))
            elif path == "/radio":
                if data.get("radio") not in RADIOS:
                    return self.reply(400, {"error": "radio must be 2g or 5g"})
                if data["radio"] == cfg["radio"]:          # double clicks
                    return self.reply(200, status())
                if STATE["radio_trial"]:
                    return self.reply(409, {"error": "a band switch is already in progress"})
                if cfg["enabled"] and cfg["networks"]:
                    start_radio_trial(cfg, data["radio"])
                else:                                      # nothing to lose
                    cfg["radio"] = data["radio"]
                    save_cfg(cfg)
                    log("uplink radio set to " + NAMES[cfg["radio"]])
            elif path == "/settings":
                for key in ("keepalive", "autoswitch", "autoband"):
                    if key in data:
                        cfg[key] = bool(data[key])
                        log("%s %s" % (key, "on" if cfg[key] else "off"))
                if "doh" in data:
                    if data["doh"] not in list(DOH_SERVERS) + ["off"]:
                        return self.reply(400, {"error": "unknown DNS provider"})
                    cfg["doh"] = data["doh"]
                if "lcd" in data:
                    if data["lcd"] not in ("status", "off"):
                        return self.reply(400, {"error": "unknown screen option"})
                    cfg["lcd"] = data["lcd"]
                    STATE["lcd"], STATE["lcd_shown"] = None, None
                save_cfg(cfg)
                if data.get("keepalive"):
                    STATE["last_check"] = 0
            elif path == "/mac":
                mode = data.get("mode")
                if mode == "default":
                    cfg["mac"] = {"mode": "default", "addr": ""}
                elif mode == "random":
                    cfg["mac"] = {"mode": "random", "addr": random_mac()}
                elif mode == "custom":
                    addr = valid_mac(str(data.get("addr", "")))
                    if not addr:
                        return self.reply(400, {"error": "enter a unicast MAC like 3c:22:fb:12:34:56"})
                    cfg["mac"] = {"mode": "custom", "addr": addr}
                else:
                    return self.reply(400, {"error": "mode must be default, random or custom"})
                save_cfg(cfg)
                log("uplink MAC set to %s" % (cfg["mac"]["addr"] or "default"))
            elif path == "/usage/limit":
                u = usage_db().get(str(data.get("ssid", "")))
                if u is None:
                    return self.reply(404, {"error": "no usage recorded for that network"})
                u["limit_mb"] = max(0, int(data.get("limit_mb") or 0))
                u["warned"] = bool(u["limit_mb"]) and u["rx"] + u["tx"] >= u["limit_mb"] * 1e6
                STATE["usage_dirty"] = True
                save_usage(force=True)
            elif path == "/quality/reset":
                QUALITY.clear()
                log("connection quality history cleared")
            elif path == "/usage/reset":
                db = usage_db()
                ssid = str(data.get("ssid", ""))
                if ssid in db:
                    db[ssid].update(rx=0, tx=0, since=int(time.time()), warned=False)
                    STATE["usage_dirty"] = True
                    save_usage(force=True)
                    log("usage reset for %s" % ssid)
            elif path == "/prefer":
                if data.get("prefer") not in ("ethernet", "wifi"):
                    return self.reply(400, {"error": "prefer must be ethernet or wifi"})
                cfg["prefer"] = data["prefer"]
                save_cfg(cfg)
                log("prefer %s when both uplinks are up" % cfg["prefer"])
            elif path == "/recheck":
                STATE["last_check"] = 0
            elif path == "/diag":
                # what the GUI script found in UniFi's menu (for debugging the injection)
                rec = {k: data[k] for k in list(data)[:20] if isinstance(data[k], (str, int, bool))}
                rec["ts"] = time.strftime("%H:%M:%S")
                STATE["diag"] = (STATE.get("diag", []) + [rec])[-20:]
                with open(RUN + "/diag.json", "w") as f:
                    json.dump(STATE["diag"], f, indent=1)
                return self.reply(200, {"ok": True})
            else:
                return self.reply(404, {"error": "not found"})
            STATE["due"].clear()
            STATE.update(net_sig=None, eth_cache=(0.0, None))
            tick()
            return self.reply(200, status())


def main():
    import sys
    os.makedirs(RUN, exist_ok=True)
    if "--teardown" in sys.argv:
        # Full removal of the uplink (used when uninstalling; a normal stop or
        # restart of the service deliberately leaves the uplink running).
        STATE["wpa"], STATE["dhcp"] = adopt("wpa"), adopt("dhcp")
        destroy_iface()
        probe_cleanup()
        stop_doh()
        set_dns([])
        for path in glob.glob("/run/dns.conf.d/resolv.*"):
            set_dns([], path=path)
        lcd_release()
        return
    # A speed test left running by a previous agent would collide with the next one.
    for d in os.listdir("/proc"):
        if d.isdigit() and int(d) != os.getpid():
            try:
                with open("/proc/%s/cmdline" % d, "rb") as f:
                    argv = f.read().decode(errors="replace").split("\0")
            except OSError:
                continue
            if (argv[0].endswith("ui-speed") and "--report=false" in argv) or UPLOAD_URL in argv:
                PidProc(int(d)).kill()
    probe_cleanup()
    with LOCK:
        STATE["wpa"], STATE["dhcp"] = adopt("wpa"), adopt("dhcp")
        if STATE["wpa"] and iface_exists():
            st = wpa_status()   # pick up where the last agent left off
            STATE.update(wpa_state=st.get("wpa_state", ""), bssid=st.get("bssid", ""),
                         ssid=st.get("ssid", "") if st.get("wpa_state") == "COMPLETED" else "")
            if st.get("wpa_state") == "COMPLETED":
                remember_band(load_cfg(), st.get("ssid", ""))
            wpa_cli("enable_network", "all")   # in case an auto-switch was cut short
    threading.Thread(target=loop, daemon=True).start()
    threading.Thread(target=quality_loop, daemon=True).start()
    srv = ThreadingHTTPServer(API_ADDR, Handler)
    srv.daemon_threads = True

    def bye(*_):
        # Leave sta0, wpa_supplicant, udhcpc, routes and firewall in place so a
        # restart or upgrade of the agent doesn't drop the internet connection.
        try:
            save_usage(force=True)
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)

    signal.signal(signal.SIGTERM, bye)
    log("travel agent listening on %s:%d" % API_ADDR)
    srv.serve_forever()


if __name__ == "__main__":
    main()
