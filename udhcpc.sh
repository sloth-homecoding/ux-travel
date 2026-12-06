#!/bin/sh
# busybox udhcpc hook for the travel Wi-Fi uplink. It only records the lease;
# travel-agent applies addresses, routes, rules and DNS from it.
L=/run/travel/lease.json
mkdir -p /run/travel
case "$1" in
  deconfig|leasefail|nak)
    echo '{}' > "$L.tmp" && mv "$L.tmp" "$L"
    ;;
  bound|renew)
    printf '{"ip":"%s","subnet":"%s","router":"%s","dns":"%s","domain":"%s","lease":"%s","serverid":"%s","ts":%s}\n' \
      "$ip" "$subnet" "$router" "$dns" "$domain" "$lease" "$serverid" "$(date +%s)" > "$L.tmp" && mv "$L.tmp" "$L"
    ;;
esac
exit 0
