#!/bin/sh
# Compressed-RAM swap for the UniFi Express. Preferred over /swap (prio 10) on flash.
SIZE=${ZRAM_SIZE:-512M}
case "$1" in
  start)
    # Also set at every boot, in case an update removed the sysctl.d file.
    sysctl -q -w vm.swappiness=60
    grep -q "^/dev/zram0 " /proc/swaps && exit 0
    echo 1 > /sys/block/zram0/reset 2>/dev/null
    echo lz4 > /sys/block/zram0/comp_algorithm
    echo 2 > /sys/block/zram0/max_comp_streams
    echo $SIZE > /sys/block/zram0/disksize
    mkswap /dev/zram0 >/dev/null
    swapon -p 100 /dev/zram0 ;;
  stop)
    swapoff /dev/zram0 2>/dev/null
    echo 1 > /sys/block/zram0/reset ;;
  *) echo "usage: $0 start|stop"; exit 1 ;;
esac
