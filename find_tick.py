#!/usr/bin/env python3
"""find_tick.py — Cari nomor TICK pertama di trace JSONL yang timestamp_wita-nya
>= jam target. Alat bantu workflow eksperimen replay (lihat CLAUDE.md §14).

Kegunaan: saat menjalankan test_runner di mode LIVE+RECORD, Anda catat jam saat
test_runner mulai (mis. dari `sh date +%H:%M:%S` di Mininet CLI). Script ini
menerjemahkan jam itu menjadi `start_tick` di dalam trace, untuk dipakai:

    find_satellites.py --replay <trace> --start-tick <start_tick> --num-ticks M

Cara pakai (dari root proyek, terminal biasa):
    ./env/bin/python3 find_tick.py traces/exp_algoA.jsonl 14:05:32

Catatan: pencocokan langsung ke timestamp_wita DI DALAM trace (jam dinding nyata
per tick), jadi TIDAK perlu tahu kapan find_satellites mulai. Format jam bebas
selama konsisten dengan timestamp_wita (HH:MM:SS).
"""

import json
import sys


def build_ts_index(trace_path):
    """Bangun index {timestamp_wita: tick} (kemunculan PERTAMA) dari trace JSONL.

    Dipakai compare_runs.py untuk memetakan timestamp_wita (dari tick_timeline
    yang direkam test_runner) → nomor tick absolut di trace. Karena trace 1
    snapshot/detik, timestamp_wita unik per tick.
    """
    index = {}
    with open(trace_path) as f:
        for tick, line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            ts = json.loads(line)['timestamp_wita']
            if ts not in index:
                index[ts] = tick
    return index


def find_start_tick(trace_path, target):
    """→ (start_tick, ts_actual, first, last). Exit keras bila gagal."""
    first = last = match = None
    try:
        with open(trace_path) as f:
            for tick, line in enumerate(f):
                line = line.strip()
                if not line:
                    continue
                ts = json.loads(line)['timestamp_wita']
                if first is None:
                    first = (tick, ts)
                last = (tick, ts)
                if match is None and ts >= target:
                    match = (tick, ts)
    except FileNotFoundError:
        print(f"[ERROR] trace tidak ditemukan: {trace_path}", file=sys.stderr)
        sys.exit(1)
    if first is None:
        print(f"[ERROR] trace kosong: {trace_path}", file=sys.stderr)
        sys.exit(1)
    return match, first, last


def main():
    if len(sys.argv) != 3:
        print("Usage: find_tick.py <trace.jsonl> <HH:MM:SS>", file=sys.stderr)
        print("Contoh: ./env/bin/python3 find_tick.py traces/exp_algoA.jsonl 14:05:32",
              file=sys.stderr)
        sys.exit(2)

    trace_path, target = sys.argv[1], sys.argv[2]
    match, first, last = find_start_tick(trace_path, target)

    print(f"Trace   : {trace_path}")
    print(f"Rentang : tick {first[0]} ({first[1]})  ..  tick {last[0]} ({last[1]})")
    print(f"Target  : {target}")
    if match is None:
        print(f"[ERROR] Target {target} melewati jam terakhir trace ({last[1]}). "
              f"Tidak ada tick yang cocok.", file=sys.stderr)
        sys.exit(1)
    print(f"start_tick = {match[0]}   (timestamp_wita = {match[1]})")


if __name__ == '__main__':
    main()
