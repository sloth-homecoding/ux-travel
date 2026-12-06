#!/bin/sh
# (Re)install the travel add-ons on a UniFi Express. Everything lives in /data,
# which survives firmware updates; this puts the systemd units back afterwards.
#   sh /data/travel/install.sh
# Copy this repository to /data/travel on the UX first (see README.md).
set -e
T=/data/travel
chmod 755 $T/agent.py $T/udhcpc.sh $T/install.sh
[ -f $T/config.json ] && chmod 600 $T/config.json

cat > /etc/systemd/system/travel-agent.service <<EOF
[Unit]
Description=Travel router agent (Wi-Fi client uplink + GUI API)
After=network-online.target udapi-server.service hostapd@wifi0ap0.service hostapd@wifi1ap1.service
Wants=network-online.target

[Service]
ExecStart=/usr/bin/python3 -u $T/agent.py
Restart=always
RestartSec=2
# Only the agent itself is stopped on restart; wpa_supplicant and udhcpc keep
# the uplink up and the new agent adopts them. Full removal:
#   systemctl disable --now travel-agent && python3 $T/agent.py --teardown
KillMode=process

[Install]
WantedBy=multi-user.target
EOF

# zram swap: compressed RAM ahead of the slow flash swap file
if [ -f $T/zram/zram-swap.sh ]; then
  mkdir -p /data/zram
  cp $T/zram/zram-swap.sh /data/zram/zram-swap.sh
  chmod 755 /data/zram/zram-swap.sh
fi
if [ -x /data/zram/zram-swap.sh ] && [ ! -f /etc/systemd/system/zram-swap.service ]; then
cat > /etc/systemd/system/zram-swap.service <<EOF
[Unit]
Description=Compressed RAM swap (zram, lz4)
DefaultDependencies=no
After=local-fs.target ui-swapfile.service
Before=sysinit.target
[Service]
Type=oneshot
RemainAfterExit=true
ExecStart=/data/zram/zram-swap.sh start
ExecStop=/data/zram/zram-swap.sh stop
[Install]
WantedBy=sysinit.target
EOF
fi

# Privacy: stop Ubiquiti's daily system report (ubnt_monitor) and its hourly
# upload. Undo: systemctl unmask analytic-report-monitor &&
#   cp $T/backup/ubnt-report.cron /etc/cron.d/ubnt-report
mkdir -p $T/backup
[ -f /etc/cron.d/ubnt-report ] && cp -n /etc/cron.d/ubnt-report $T/backup/ubnt-report.cron
[ -f /etc/cron.d/ubnt-report ] && sed -i "s|^\([^#].*ubnt_report_upload\)|# disabled by travel add-ons: \1|" /etc/cron.d/ubnt-report
systemctl mask --now analytic-report-monitor.service 2>/dev/null || true
# ubnt_monitor also caches the CPU load here; once it's stopped the GUI would
# show the last value forever. Without the file, mcad measures it live.
rm -f /var/run/cpuload

# Memory: UniFi sets vm.swappiness=1, which drops file cache (slow to reload
# from the eMMC) before it swaps. With zram, compressing idle memory is cheaper.
# networkd-dispatcher has no hook scripts on the UX, so it only uses RAM.
# Undo: rm /etc/sysctl.d/99_zz_travel.conf; systemctl unmask networkd-dispatcher
printf "vm.swappiness=60\n" > /etc/sysctl.d/99_zz_travel.conf
sysctl -q -w vm.swappiness=60
systemctl mask --now networkd-dispatcher.service 2>/dev/null || true

mkdir -p /data/unifi-core/config/http/colocated/travel
cp $T/nginx/shared-runnable-travel.conf /data/unifi-core/config/http/colocated/travel/

systemctl daemon-reload
systemctl enable zram-swap.service 2>/dev/null || true
systemctl enable --now travel-agent.service
systemctl restart travel-agent.service
nginx -t 2>/dev/null && systemctl reload nginx
echo "travel add-ons installed"
