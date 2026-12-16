#!/usr/bin/env python3
"""replay_harness.py — Harness offline deterministik (§13.5, §13.6, Tahap 1).

Baca trace JSONL (verifikasi manifest + sha256), untuk tiap tick di window
bangun topologi ISL (topology.build_greedy_topology) + pilih ingress/egress/path
(handover.select_handover_points), lalu tulis metrics.csv (29 kolom §13.6) +
run manifest (§13.5). TANPA Mininet, TANPA controller, secepat mungkin.

SATU sumber kebenaran (§13.7): memakai modul yang sama dengan controller.

CLI:
  ./env/bin/python3 replay_harness.py --trace traces/smoke.jsonl \
      --start-tick 0 --num-ticks 60 --algo greedy --seed 42 --out runs/

Determinisme (§13.6): run identik (trace+window+algo+seed) → CSV identik
setelah kolom solve_ms dibuang (timing tidak deterministik by nature).
"""

import argparse
import csv
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta

import networkx as nx

import constellation
import sat_versions
import topology
import handover

WITA_TZ = timezone(timedelta(hours=8))

# Skema CSV v1 — 29 kolom, urutan & nama PERSIS §13.6. JANGAN diubah.
CSV_HEADER = [
    "run_id", "algo", "tick", "timestamp_wita",
    "n_nodes", "n_edges", "n_components", "n_isolated", "isolated_nodes",
    "edges_added", "edges_removed", "solve_ms",
    "ingress_ut1", "ingress_ut1_elev_deg", "no_route_ut1",
    "path_ut1", "path_ut1_hops", "path_ut1_delay_ms", "handover_ingress_ut1",
    "ingress_ut2", "ingress_ut2_elev_deg", "no_route_ut2",
    "path_ut2", "path_ut2_hops", "path_ut2_delay_ms", "handover_ingress_ut2",
    "egress", "egress_gw_km", "handover_egress",
]

# Algoritma topologi tersedia (Tahap 1: greedy). Tahap 3 tambah topo/* di sini.
ALGOS = {
    "greedy": topology.build_greedy_topology,
}


def _sha256_and_lines(path):
    h = hashlib.sha256()
    nlines = 0
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
            nlines += chunk.count(b'\n')
    return h.hexdigest(), nlines


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _git_commit():
    try:
        out = subprocess.run(['git', 'rev-parse', 'HEAD'],
                             capture_output=True, text=True, check=True)
        return out.stdout.strip()
    except Exception:
        return None


def _trace_manifest_path(trace_path):
    base, _ = os.path.splitext(trace_path)
    return base + '.manifest.json'


def _path_delay_ms(G, path):
    """Jumlah weight edge ISL sepanjang path. bent-pipe (len<2) → 0.0."""
    if not path or len(path) < 2:
        return 0.0
    total = 0.0
    for a, b in zip(path, path[1:]):
        total += G[a][b]['weight']
    return total


def _cell(v):
    """None → '' (kosong = NaN di pandas; §13.6). Sisanya apa adanya."""
    return '' if v is None else v


def _verify_trace(trace_path):
    """Verifikasi manifest ada + sha256 cocok (fail-fast §13.5). → (sha, lines)."""
    if not os.path.exists(trace_path):
        print(f"[HARNESS] ERROR: trace tidak ditemukan: {trace_path}",
              file=sys.stderr)
        sys.exit(1)
    manifest_path = _trace_manifest_path(trace_path)
    if not os.path.exists(manifest_path):
        print(f"[HARNESS] ERROR: manifest tidak ditemukan: {manifest_path} — "
              f"trace ditolak (fail-fast §13.3).", file=sys.stderr)
        sys.exit(1)
    with open(manifest_path) as f:
        manifest = json.load(f)
    expected = manifest.get("sha256")
    actual, _ = _sha256_and_lines(trace_path)
    if expected != actual:
        print(f"[HARNESS] ERROR: sha256 trace TIDAK cocok manifest!\n"
              f"          manifest: {expected}\n          file    : {actual}\n"
              f"          Run GAGAL (jangan lanjut diam-diam, §13.5).",
              file=sys.stderr)
        sys.exit(1)
    slots = manifest.get("constants", {}).get("slots", constellation.LEGACY_N_SAT)
    if slots != constellation.N_SAT:
        print(f"[HARNESS] ERROR: trace {slots} slot != constellation.N_SAT "
              f"{constellation.N_SAT}.", file=sys.stderr)
        sys.exit(1)
    return actual


def run_harness(trace, start_tick=0, num_ticks=None, algo='greedy', seed=42,
                out_dir='runs', run_id=None, isl_model='version'):
    """Jalankan harness, tulis metrics.csv + manifest. → path run_dir.

    run_id opsional (untuk test determinisme; default auto dgn timestamp).
    """
    if algo not in ALGOS:
        print(f"[HARNESS] ERROR: algo '{algo}' tak dikenal (ada: {list(ALGOS)}).",
              file=sys.stderr)
        sys.exit(1)
    build_topology = ALGOS[algo]

    trace_sha = _verify_trace(trace)

    with open(trace) as f:
        lines = [ln for ln in f if ln.strip()]
    total = len(lines)
    if start_tick < 0 or start_tick >= total:
        print(f"[HARNESS] ERROR: --start-tick {start_tick} di luar [0,{total}).",
              file=sys.stderr)
        sys.exit(1)
    end = total if num_ticks is None else min(start_tick + num_ticks, total)

    if run_id is None:
        ts = datetime.now(WITA_TZ).strftime('%Y%m%d-%H%M%S')
        run_id = f"{ts}_{algo}_{trace_sha[:8]}"
    run_dir = os.path.join(out_dir, run_id)
    os.makedirs(run_dir, exist_ok=True)
    csv_path = os.path.join(run_dir, 'metrics.csv')

    started_at = datetime.now(WITA_TZ).isoformat(timespec='seconds')

    # ── State antar-tick ──
    active_egress_name = None          # hysteresis (§6 LANGKAH 2)
    prev_edges = None                  # untuk edges_added/removed
    prev_ing1 = prev_ing2 = prev_egr = None  # untuk handover_*
    first = True

    with open(csv_path, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADER)

        for tick in range(start_tick, end):
            snap = json.loads(lines[tick])

            caps = sat_versions.caps_for(snap) if isl_model == 'version' else None
            t0 = time.perf_counter()
            G = build_topology(snap, caps=caps)
            solve_ms = (time.perf_counter() - t0) * 1000.0

            hp = handover.select_handover_points(
                snap, G, {'active_egress_name': active_egress_name}, caps=caps)

            # ── Graph metrics ──
            n_nodes = len(snap['satellites'])
            n_edges = G.number_of_edges()
            n_components = nx.number_connected_components(G)
            iso = sorted((n for n in G.nodes() if G.degree(n) == 0),
                         key=lambda s: int(s[1:]))
            n_isolated = len(iso)
            isolated_nodes = ';'.join(iso) if iso else ''

            cur_edges = frozenset(frozenset(e) for e in G.edges())
            if prev_edges is None:
                edges_added = edges_removed = 0
            else:
                edges_added = len(cur_edges - prev_edges)
                edges_removed = len(prev_edges - cur_edges)

            # ── UT1 ──
            ing1 = hp['ingress_ut1']
            ing1_elev = hp['ingress_ut1_elev']
            p1 = hp['path_ut1']
            if p1 is None:
                no_route1, p1_str, p1_hops, p1_delay = 1, None, None, None
            else:
                no_route1 = 0
                p1_str = ';'.join(p1)
                p1_hops = len(p1) - 1
                p1_delay = _path_delay_ms(G, p1)

            # ── UT2 ──
            ing2 = hp['ingress_ut2']
            ing2_elev = hp['ingress_ut2_elev']
            p2 = hp['path_ut2']
            if p2 is None:
                no_route2, p2_str, p2_hops, p2_delay = 1, None, None, None
            else:
                no_route2 = 0
                p2_str = ';'.join(p2)
                p2_hops = len(p2) - 1
                p2_delay = _path_delay_ms(G, p2)

            # ── Egress ──
            egr = hp['egress']
            egr_gw = hp['egress_gw_km']

            # ── Handover flags (vs tick sebelumnya dalam window; pertama = 0) ──
            if first:
                h_ing1 = h_ing2 = h_egr = 0
            else:
                h_ing1 = 1 if ing1 != prev_ing1 else 0
                h_ing2 = 1 if ing2 != prev_ing2 else 0
                h_egr = 1 if egr != prev_egr else 0

            row = [
                run_id, algo, tick, snap.get('timestamp_wita', ''),
                n_nodes, n_edges, n_components, n_isolated, isolated_nodes,
                edges_added, edges_removed, solve_ms,
                _cell(ing1), _cell(ing1_elev if ing1 else None), no_route1,
                _cell(p1_str), _cell(p1_hops), _cell(p1_delay), h_ing1,
                _cell(ing2), _cell(ing2_elev if ing2 else None), no_route2,
                _cell(p2_str), _cell(p2_hops), _cell(p2_delay), h_ing2,
                _cell(egr), _cell(egr_gw if egr else None), h_egr,
            ]
            writer.writerow(row)

            # ── Update state untuk tick berikutnya ──
            prev_edges = cur_edges
            prev_ing1, prev_ing2, prev_egr = ing1, ing2, egr
            if egr is not None:
                active_egress_name = snap['satellites'][egr]['name']
            first = False

    finished_at = datetime.now(WITA_TZ).isoformat(timespec='seconds')
    csv_sha = _sha256_file(csv_path)

    manifest = {
        "schema_version": 1,
        "type": "run",
        "run_id": run_id,
        "trace_file": trace,
        "trace_sha256": trace_sha,
        "start_tick": start_tick,
        "num_ticks": end - start_tick,
        "algo_name": algo,
        "algo_params": {"max_isl_km": topology.MAX_ISL_DISTANCE_KM, "max_degree": 3, "isl_model": isl_model},
        "seed": seed,
        "git_commit": _git_commit(),
        "started_at": started_at,
        "finished_at": finished_at,
        "csv_file": "metrics.csv",
        "csv_sha256": csv_sha,
        "host": {"python": platform.python_version(),
                 "platform": platform.platform()},
    }
    manifest_path = os.path.join(run_dir, 'manifest.json')
    tmp = manifest_path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(manifest, f, indent=2)
    os.replace(tmp, manifest_path)

    return run_dir


def build_parser():
    p = argparse.ArgumentParser(
        prog='replay_harness.py',
        description='Harness offline deterministik: trace → metrics.csv (§13.6).')
    p.add_argument('--trace', required=True, metavar='PATH',
                   help='Trace JSONL (butuh sidecar manifest + sha256 cocok).')
    p.add_argument('--start-tick', type=int, default=0, metavar='N',
                   help='Tick awal window (default 0).')
    p.add_argument('--num-ticks', type=int, default=None, metavar='M',
                   help='Jumlah tick (opsional; default s/d akhir trace).')
    p.add_argument('--algo', default='greedy', choices=sorted(ALGOS),
                   help='Algoritma topologi (default greedy).')
    p.add_argument('--seed', type=int, default=42, metavar='S',
                   help='Seed RNG (default 42; greedy tak pakai, kandidat Tahap 3 pakai).')
    p.add_argument('--isl-model', default='version', choices=('version', 'uniform'),
                   help='Batas ISL per versi satelit (default) atau seragam 3.')
    p.add_argument('--out', default='runs', metavar='DIR',
                   help='Direktori output run (default runs/).')
    return p


def main():
    args = build_parser().parse_args()
    run_dir = run_harness(args.trace, start_tick=args.start_tick,
                          num_ticks=args.num_ticks, algo=args.algo,
                          seed=args.seed, out_dir=args.out,
                          isl_model=args.isl_model)
    print(f"[HARNESS] Selesai → {run_dir}")
    print(f"[HARNESS]   {os.path.join(run_dir, 'metrics.csv')}")
    print(f"[HARNESS]   {os.path.join(run_dir, 'manifest.json')}")


if __name__ == '__main__':
    main()
