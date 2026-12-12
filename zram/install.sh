#!/bin/sh
# Speed-up for the UniFi Express: compressed RAM swap (zram) and memory tuning.
# Works on its own, or as part of the travel add-ons (whose install.sh runs it).
#
#   sh /data/zram/install.sh             install; run again after a firmware update
#   sh /data/zram/install.sh uninstall   remove
#
# Copy this folder to /data/zram on the UX first (see README.md). /data survives
# firmware updates; /etc doesn't, which is why the unit has to be put back.
set -e
Z=/data/zram
HERE=$(cd "$(dirname "$0")" && pwd)

if [ "$1" = "uninstall" ]; then
  systemctl disable --now zram-swap.service 2>/dev/null || true
  rm -f /etc/systemd/system/zram-swap.service /etc/sysctl.d/99_zz_zram.conf
  systemctl daemon-reload
  sysctl -q --system                    # back to UniFi's own vm.swappiness
  systemctl unmask networkd-dispatcher.service 2>/dev/null || true
  touch $Z/.removed                     # tells the travel agent not to put it back
  echo "zram speed-up removed (files stay in $Z; rm -rf $Z to delete them)"
  exit 0
fi

# Run from somewhere else (e.g. /data/travel/zram): keep a copy in /data/zram,
# which is where the systemd unit points.
if [ "$HERE" != "$Z" ]; then
  mkdir -p $Z
  cp "$HERE/zram-swap.sh" "$HERE/install.sh" $Z/
fi
chmod 755 $Z/zram-swap.sh $Z/install.sh
rm -f $Z/.removed

cat > /etc/systemd/system/zram-swap.service <<EOF
[Unit]
Description=Compressed RAM swap (zram, lz4)
DefaultDependencies=no
After=local-fs.target ui-swapfile.service
Before=sysinit.target
[Service]
Type=oneshot
RemainAfterExit=true
ExecStart=$Z/zram-swap.sh start
ExecStop=$Z/zram-swap.sh stop
[Install]
WantedBy=sysinit.target
EOF

# UniFi sets vm.swappiness=1, which drops file cache (slow to re-read from the
# eMMC) before it swaps. With zram, compressing idle memory is cheaper.
printf "vm.swappiness=60\n" > /etc/sysctl.d/99_zz_zram.conf
sysctl -q -w vm.swappiness=60

# networkd-dispatcher has no hook scripts on the UX, so it only uses RAM.
systemctl mask --now networkd-dispatcher.service 2>/dev/null || true

systemctl daemon-reload
systemctl enable zram-swap.service 2>/dev/null
systemctl start zram-swap.service
echo "zram speed-up installed: $(grep -c '^/dev/zram0 ' /proc/swaps) zram swap device active, swappiness $(cat /proc/sys/vm/swappiness)"
