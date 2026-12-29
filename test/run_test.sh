#!/bin/sh
# Reproduce the PERC H755N reset on an ESXi host. ALL DATA ON THE LISTED DISKS IS DESTROYED.
#   ERASE=yes sh run_test.sh SECONDS DISK [DISK...]        DISK is a name from /vmfs/devices/disks, for example eui.0100...
# Use only a host in maintenance mode, without running VMs, with disks that are NOT claimed by vSAN.
# When the controller resets, every disk behind it, the boot volume included, does not answer for about 30 seconds.
D=$(cd "$(dirname "$0")" && pwd); SEC=$1; shift 2>/dev/null
[ "$ERASE" = yes ] && [ -n "$1" ] && [ "$SEC" -gt 0 ] 2>/dev/null || { grep '^#' "$0" | sed 1d; exit 4; }
esxcli system maintenanceMode get | grep -q Enabled || { echo "STOP: the host is not in maintenance mode"; exit 4; }
[ -z "$(esxcli vm process list)" ] || { echo "STOP: there are running VMs"; exit 4; }
faults() { cat /var/run/log/vmkernel.log | grep -c 'Firmware in fault state'; }
echo "driver: $(esxcli system module get -m lsi_mr3 | grep ' Version' | sed 's/ *Version: //')  IOForceCopy: $(esxcli system settings advanced list -o /Scsi/IOForceCopy | grep '^   Int Value' | sed 's/.*: //')"
run() {   # run NAME KEYS...: two processes per disk, each in its own area
  n=$1; shift; L=/tmp/lsi_mr3_test/$n; rm -rf "$L"; mkdir -p "$L"; a=$(faults); span=64; case "$*" in *3400G*) span=3400 ;; esac
  for d in $DISKS; do x=$(echo "$d" | tail -c 7); for s in 1 $((span + 1)); do
    python3 -u "$D/loadgen.py" --dev "/vmfs/devices/disks/$d" --write --destroy "$x" --seconds "$SEC" --start ${s}G "$@" > "$L/$d-$s.log" 2>&1 & done; done; wait
  sleep 5; b=$(faults); w=$(cat "$L"/*.log | grep RESULT | sed 's/.*requests \([0-9]*\).*/\1/' | awk '{s+=$1} END{print s+0}')
  r="no reset"; [ "$b" -gt "$a" ] && r="CONTROLLER RESET x$((b - a))"; grep -q REFUSED "$L"/*.log && r="NOT STARTED: $(cat "$L"/*.log | grep -m1 REFUSED)"
  printf '%-10s %10s writes   %s\n' "$n" "$w" "$r"; [ "$b" -gt "$a" ] && sleep 45; }
DISKS="$*"
run wide    --addr cross --streams 16 --span 3400G      # needs disks of 7.68 TB, lower --span for smaller ones
run cross   --addr cross
run small   --addr cross --sizes small --streams 16 --span 3400G
run medium  --addr cross --sizes medium
run vsan    --depth 256
echo "logs: /tmp/lsi_mr3_test"
