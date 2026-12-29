#!/bin/sh
# Throughput with aligned and unaligned buffers. ALL DATA ON THE LISTED DISKS IS DESTROYED.
#   ERASE=yes sh speed_test.sh SECONDS DISK [DISK...]
D=$(cd "$(dirname "$0")" && pwd); SEC=$1; shift 2>/dev/null
[ "$ERASE" = yes ] && [ -n "$1" ] && [ "$SEC" -ge 5 ] 2>/dev/null || { grep '^#' "$0" | sed 1d; exit 4; }
DISKS="$*"; L=/tmp/lsi_mr3_speed; rm -rf $L; mkdir -p $L
run() {   # run NAME w|r KEYS...
  n=$1; m=$2; shift 2
  for d in $DISKS; do x=$(echo "$d" | tail -c 7); W=""; [ "$m" = w ] && W="--write --destroy $x"; for s in 1 65; do
    python3 -u "$D/loadgen.py" --dev "/vmfs/devices/disks/$d" $W --seconds "$SEC" --start ${s}G "$@" > "$L/$n-$d-$s.log" 2>&1 & done; done; wait
  # average of the per-second lines of every process, without the first and the last one, summed over processes
  for f in "$L/$n"-*.log; do grep ' IOPS ' "$f" | sed '1d;$d' | awk '{i+=$2; b+=$4; n++} END{if(n) print i/n, b/n}'; done | awk -v n="$n" '{i+=$1; b+=$2} END{printf "%-26s %9.0f IOPS  %7.2f GB/s\n", n, i, b/1000}'; }
run aligned-write      w --shape aligned
run aligned-read       r --shape aligned
run aligned-small-write w --shape aligned --sizes small
run unaligned-write    w --addr inside --sizes medium      # inside one strip: slow with the factory driver, but no reset
run unaligned-read     r
