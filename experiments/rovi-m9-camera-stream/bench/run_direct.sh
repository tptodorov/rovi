#!/usr/bin/env bash
# Direct-link coexistence run: join the board's own AP, test, ALWAYS rejoin the original network. Results in results-direct.txt.
cd "$(dirname "$0")"; OUT=$PWD/results-direct.txt; DEV=wlp1s0f0; ORIG=${1:-yallo_4704289}; HOST=192.168.4.1
restore() { nmcli con delete rovi-cam-bench >/dev/null 2>&1; for i in 1 2 3 4 5; do nmcli con up "$ORIG" ifname $DEV >/dev/null 2>&1 && break; sleep 3; done; echo "restored: $(nmcli -t -f NAME con show --active | head -1)" >> "$OUT"; }
trap restore EXIT
{ date; echo "direct link to $HOST (board is the AP)"; } > "$OUT"
nmcli dev wifi connect rovi-cam-bench password rovibench1 ifname $DEV >> "$OUT" 2>&1 || exit 1
sleep 6
ping -c 30 -i 0.2 -q $HOST 2>&1 | tail -2 >> "$OUT"
for r in 20 50 100; do timeout 40 python3 coexist.py $HOST 15 $r >> "$OUT" 2>&1; done
timeout 40 python3 coexist.py $HOST 20 50 --video http >> "$OUT" 2>&1
timeout 40 python3 coexist.py $HOST 20 50 --video udp >> "$OUT" 2>&1
timeout 40 python3 coexist.py $HOST 20 100 --video http >> "$OUT" 2>&1
echo "-- video alone" >> "$OUT"
timeout 30 python3 measure.py http $HOST 10 2>&1 | tail -1 >> "$OUT"
timeout 30 python3 measure.py udp $HOST 10 2>&1 | tail -2 >> "$OUT"
