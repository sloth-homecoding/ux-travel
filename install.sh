#!/bin/sh
# (Re)install the travel add-ons on a UniFi Express. Everything lives in /data;
# this puts back the parts that live elsewhere (systemd units, nginx hook,
# privacy and memory settings) after a firmware update or anything else
# overwrites them.
#   sh /data/travel/install.sh          install, and (re)start the agent
#   sh /data/travel/install.sh repair   put back whatever is missing, without
#                                       restarting a running agent (the agent
#                                       runs this itself when it finds drift)
# Copy this repository to /data/travel on the UX first (see README.md).
set -e
T=/data/travel
MODE=${1:-install}

# put FILE: write stdin to FILE only if the content differs
put() {
  cat > "$1.travel-new"
  if cmp -s "$1.travel-new" "$1"; then rm -f "$1.travel-new"; else mv "$1.travel-new" "$1"; fi
}
chmod 755 $T/agent.py $T/udhcpc.sh $T/install.sh $T/zram/install.sh $T/zram/zram-swap.sh
[ -f $T/config.json ] && chmod 600 $T/config.json

put /etc/systemd/system/travel-agent.service <<EOF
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

# Speed-up (zram swap, swappiness, networkd-dispatcher): its own installer, so
# it can also be installed without the travel add-ons.
rm -f /etc/sysctl.d/99_zz_travel.conf      # older versions kept swappiness here
sh $T/zram/install.sh

HOOK=/data/unifi-core/config/http/colocated/travel/shared-runnable-travel.conf
mkdir -p ${HOOK%/*}
NGINX=no
cmp -s $T/nginx/shared-runnable-travel.conf $HOOK || { cp $T/nginx/shared-runnable-travel.conf $HOOK; NGINX=yes; }

systemctl daemon-reload
if [ "$MODE" = repair ]; then
  systemctl enable travel-agent.service 2>/dev/null
  systemctl is-active -q travel-agent.service || systemctl start travel-agent.service
else
  systemctl enable --now travel-agent.service
  systemctl restart travel-agent.service
  NGINX=yes
fi
[ $NGINX = yes ] && nginx -t 2>/dev/null && systemctl reload nginx
echo "travel add-ons $( [ "$MODE" = repair ] && echo repaired || echo installed)"
