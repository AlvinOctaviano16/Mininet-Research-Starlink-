#!/usr/bin/env python3
"""compare_runs.py — Align metrik TCP/UDP dua run test_runner ke sumbu TRACE
TICK bersama, supaya perbandingan antar-algoritma adil (geometri satelit identik
per tick). Read-only terhadap folder run (tidak memodifikasi data mentah).

Prasyarat tiap run (results/<run_id>/):
  - {tcp,udp,tcp_u2u,udp_u2u}/  hasil test_runner (iperf3 json, ping log, cwnd,
    t_start_*.txt, dan tick_timeline_*.csv dari handover_watcher).
Kedua run HARUS berasal dari trace yang SAMA (--trace), mis. run A live+record
lalu run B replay trace itu.

Alignment (per unit = skenario+arah):
  metrik-sample (epoch nyata) --tick_timeline--> timestamp_wita aktif
                              --trace index-----> nomor tick absolut
Karena run A (live) & run B (replay) sama-sama dipetakan ke tick trace yang sama,
metrik pada tick T = kondisi satelit identik di kedua run. Overhead startup
test_runner otomatis terkompensasi (tidak perlu tebak buffer).

Pakai:
  ./env/bin/python3 compare_runs.py --run-a <id_A> --run-b <id_B> \
      --trace traces/expA.jsonl [--label-a greedy] [--label-b sticky]

Output: results/compare_<id_A>_vs_<id_B>/
  aligned/{throughput,rtt,cwnd,loss}_aligned.csv   (kolom: tick, <unit>__A, <unit>__B)
  manifest.json ; run_A -> ../<id_A> ; run_B -> ../<id_B>  (symlink, tanpa copy)
"""

import argparse
import csv
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import find_tick

WITA_TZ = timezone(timedelta(hours=8))
_PING_RE = re.compile(r'\[(\d+\.\d+)\].*time=(\d+\.?\d*)\s*ms')

# Unit standar: (scenario_dir, suffix, proto, has_cwnd)
STD_UNITS = [
    ('tcp',     'uplink',     'tcp', True),
    ('tcp',     'downlink',   'tcp', True),
    ('udp',     'uplink',     'udp', False),
    ('udp',     'downlink',   'udp', False),
    ('tcp_u2u', 'ut1_to_ut2', 'tcp', True),
    ('tcp_u2u', 'ut2_to_ut1', 'tcp', True),
]
# UDP u2u video-call bidir: 2 stream paralel share t_start_bidir + tick_timeline_bidir.
BIDIR_STREAMS = [('c2s', 'udp_c2s'), ('s2c', 'udp_s2c')]

METRICS = ['throughput', 'rtt', 'cwnd', 'loss']


# ── util baca file ───────────────────────────────────────────────────────────

def _load_json(path):
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except json.JSONDecodeError:
        try:                                   # iperf3 kadang tulis 2 JSON beruntun
            with open(path) as f:
                return json.JSONDecoder().raw_decode(f.read())[0]
        except Exception:
            return None
    except Exception:
        return None


def _read_float(path):
    try:
        return float(open(path).read().strip())
    except Exception:
        return None


def _load_tick_timeline(path):
    """→ list (epoch, timestamp_wita) terurut epoch."""
    rows = []
    if not os.path.exists(path):
        return rows
    try:
        with open(path) as f:
            for row in csv.DictReader(f):
                try:
                    rows.append((float(row['timestamp_unix']), row['timestamp_wita']))
                except (ValueError, KeyError):
                    pass
    except Exception:
        pass
    rows.sort()
    return rows


def _make_epoch_to_tick(timeline, ts_index):
    """Kembalikan fungsi epoch → tick trace (via ts aktif). None jika tak terpetakan."""
    def f(epoch):
        active = None
        for e, ts in timeline:
            if e <= epoch:
                active = ts
            else:
                break
        if active is None and timeline:      # sampel sebelum baris pertama
            active = timeline[0][1]
        return ts_index.get(active) if active is not None else None
    return f


# ── ekstraksi metrik per unit ─────────────────────────────────────────────────

def _throughput_by_tick(json_path, t_start, e2t):
    data = _load_json(json_path)
    out = {}
    if not data or t_start is None:
        return out
    for iv in data.get('intervals', []):
        s = iv.get('sum', {})
        tk = e2t(t_start + float(s.get('start', 0)) + 0.5)   # tengah interval
        if tk is not None:
            out[tk] = float(s.get('bits_per_second', 0)) / 1e6
    return out


def _loss_by_tick(server_json_path, t_start, e2t):
    data = _load_json(server_json_path)
    out = {}
    if not data or t_start is None:
        return out
    for iv in data.get('intervals', []):
        s = iv.get('sum', {})
        tk = e2t(t_start + float(s.get('start', 0)) + 0.5)
        if tk is not None:
            total = max(int(s.get('packets', 1)), 1)
            lost = int(s.get('lost_packets', 0) or 0)
            out[tk] = lost / total * 100.0
    return out


def _ping_rtt_by_tick(log_path, e2t):
    buckets = defaultdict(list)
    if not os.path.exists(log_path):
        return {}
    with open(log_path) as f:
        for line in f:
            m = _PING_RE.search(line)
            if m:
                tk = e2t(float(m.group(1)))
                if tk is not None:
                    buckets[tk].append(float(m.group(2)))
    return {tk: sum(v) / len(v) for tk, v in buckets.items()}


def _cwnd_by_tick(csv_path, e2t):
    buckets = defaultdict(list)
    if not os.path.exists(csv_path):
        return {}
    try:
        with open(csv_path) as f:
            for row in csv.DictReader(f):
                cw = row.get('cwnd_pkts', 'N/A')
                if cw in ('N/A', '', None):
                    continue
                try:
                    tk = e2t(float(row['timestamp_unix']))
                    if tk is not None:
                        buckets[tk].append(float(cw))
                except (ValueError, KeyError):
                    pass
    except Exception:
        pass
    return {tk: sum(v) / len(v) for tk, v in buckets.items()}


def extract_run(run_dir, ts_index):
    """→ (units_metrics, tickstart_info).
    units_metrics: {unit_name: {metric: {tick: value}}}.
    tickstart_info: {unit_name: tick_start} untuk manifest.
    """
    units = {}
    tickstarts = {}

    def _register(unit_name, d, suffix, proto, has_cwnd, thr_json, srv_json):
        t_start = _read_float(os.path.join(d, f't_start_{suffix}.txt'))
        timeline = _load_tick_timeline(os.path.join(d, f'tick_timeline_{suffix}.csv'))
        if not timeline:
            return   # tanpa tick_timeline tak bisa align → skip diam-diam
        e2t = _make_epoch_to_tick(timeline, ts_index)
        m = {}
        thr = _throughput_by_tick(os.path.join(d, thr_json), t_start, e2t)
        if thr:
            m['throughput'] = thr
        rtt = _ping_rtt_by_tick(os.path.join(d, f'ping_{suffix}.log'), e2t)
        if rtt:
            m['rtt'] = rtt
        if has_cwnd:
            cw = _cwnd_by_tick(os.path.join(d, f'cwnd_{suffix}.log'), e2t)
            if cw:
                m['cwnd'] = cw
        if proto == 'udp':
            loss = _loss_by_tick(os.path.join(d, srv_json), t_start, e2t)
            if loss:
                m['loss'] = loss
        if m:
            units[unit_name] = m
            # tick_start = tick pada baris timeline pertama
            tickstarts[unit_name] = ts_index.get(timeline[0][1])

    # unit standar
    for scen, suffix, proto, has_cwnd in STD_UNITS:
        _register(f'{scen}_{suffix}', os.path.join(run_dir, scen), suffix, proto,
                  has_cwnd, f'{proto}_{suffix}.json', f'{proto}_{suffix}_server.json')

    # unit bidir (udp_u2u): 2 stream, share t_start_bidir + ping_bidir + tick_timeline_bidir
    d = os.path.join(run_dir, 'udp_u2u')
    t_start = _read_float(os.path.join(d, 't_start_bidir.txt'))
    timeline = _load_tick_timeline(os.path.join(d, 'tick_timeline_bidir.csv'))
    if timeline:
        e2t = _make_epoch_to_tick(timeline, ts_index)
        for tag, base in BIDIR_STREAMS:
            m = {}
            thr = _throughput_by_tick(os.path.join(d, f'{base}.json'), t_start, e2t)
            if thr:
                m['throughput'] = thr
            loss = _loss_by_tick(os.path.join(d, f'{base}_server.json'), t_start, e2t)
            if loss:
                m['loss'] = loss
            if m:
                units[f'udp_u2u_{tag}'] = m
                tickstarts[f'udp_u2u_{tag}'] = ts_index.get(timeline[0][1])
        # rtt bidir (ping tunggal untuk sesi video call)
        rtt = _ping_rtt_by_tick(os.path.join(d, 'ping_bidir.log'), e2t)
        if rtt:
            units['udp_u2u_bidir'] = {'rtt': rtt}
            tickstarts['udp_u2u_bidir'] = ts_index.get(timeline[0][1])

    return units, tickstarts


# ── penulisan output ───────────────────────────────────────────────────────────

def _write_aligned_csv(path, metric, units_a, units_b):
    """Satu CSV per metrik: tick, <unit>__A, <unit>__B untuk unit yang punya metrik ini."""
    unit_names = sorted({u for u in units_a if metric in units_a[u]} |
                        {u for u in units_b if metric in units_b[u]})
    if not unit_names:
        return None
    # kumpulkan seluruh tick
    ticks = set()
    for u in unit_names:
        ticks |= set(units_a.get(u, {}).get(metric, {}))
        ticks |= set(units_b.get(u, {}).get(metric, {}))
    ticks = sorted(ticks)

    header = ['tick']
    for u in unit_names:
        header += [f'{u}__A', f'{u}__B']
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(header)
        for tk in ticks:
            row = [tk]
            for u in unit_names:
                va = units_a.get(u, {}).get(metric, {}).get(tk, '')
                vb = units_b.get(u, {}).get(metric, {}).get(tk, '')
                row += [va, vb]
            w.writerow(row)
    return unit_names


def _make_symlink(link_path, target_rel):
    if os.path.islink(link_path) or os.path.exists(link_path):
        try:
            os.remove(link_path)
        except OSError:
            pass
    try:
        os.symlink(target_rel, link_path)
    except OSError as e:
        print(f'[WARN] gagal buat symlink {link_path}: {e}')


def main():
    ap = argparse.ArgumentParser(
        description='Align metrik TCP/UDP dua run test_runner ke trace tick bersama.')
    ap.add_argument('--run-a', required=True, help='run_id A (folder di results/).')
    ap.add_argument('--run-b', required=True, help='run_id B (folder di results/).')
    ap.add_argument('--trace', required=True, help='Trace JSONL yang SAMA dipakai kedua run.')
    ap.add_argument('--label-a', default=None, help='Label A untuk legend (default: run_id A).')
    ap.add_argument('--label-b', default=None, help='Label B untuk legend (default: run_id B).')
    ap.add_argument('--results-base', default='results', help='Root folder results (default results/).')
    args = ap.parse_args()

    base = args.results_base
    dir_a = os.path.join(base, args.run_a)
    dir_b = os.path.join(base, args.run_b)
    for d in (dir_a, dir_b):
        if not os.path.isdir(d):
            print(f'[ERROR] folder run tidak ada: {d}', file=sys.stderr)
            sys.exit(1)
    if not os.path.exists(args.trace):
        print(f'[ERROR] trace tidak ada: {args.trace}', file=sys.stderr)
        sys.exit(1)

    label_a = args.label_a or args.run_a
    label_b = args.label_b or args.run_b

    print(f'[COMPARE] Trace     : {args.trace}')
    print(f'[COMPARE] Run A ({label_a}): {dir_a}')
    print(f'[COMPARE] Run B ({label_b}): {dir_b}')

    ts_index = find_tick.build_ts_index(args.trace)
    print(f'[COMPARE] Trace ticks: {len(ts_index)}')

    units_a, tick_a = extract_run(dir_a, ts_index)
    units_b, tick_b = extract_run(dir_b, ts_index)
    print(f'[COMPARE] Unit A: {sorted(units_a)}')
    print(f'[COMPARE] Unit B: {sorted(units_b)}')
    if not units_a or not units_b:
        print('[WARN] Salah satu run tidak punya unit teralign — cek tick_timeline_*.csv '
              'ada & trace benar.', file=sys.stderr)

    out_dir = os.path.join(base, f'compare_{args.run_a}_vs_{args.run_b}')
    aligned_dir = os.path.join(out_dir, 'aligned')
    os.makedirs(aligned_dir, exist_ok=True)

    metrics_units = {}
    for metric in METRICS:
        path = os.path.join(aligned_dir, f'{metric}_aligned.csv')
        used = _write_aligned_csv(path, metric, units_a, units_b)
        if used:
            metrics_units[metric] = used
            print(f'[COMPARE] {metric:11s} → {path}  (unit: {", ".join(used)})')

    # symlink read-only ke data mentah kedua run (tanpa copy)
    _make_symlink(os.path.join(out_dir, 'run_A'), os.path.join('..', args.run_a))
    _make_symlink(os.path.join(out_dir, 'run_B'), os.path.join('..', args.run_b))

    # cek folder images (dari visualizer.py) — warning, TIDAK auto-jalankan
    for tag, d in (('A', dir_a), ('B', dir_b)):
        if not os.path.isdir(os.path.join(d, 'images')):
            print(f'[WARN] run {tag} belum punya images/ — jalankan dulu:\n'
                  f'       python3 tests/visualizer.py --run-id {args.run_a if tag=="A" else args.run_b}')

    manifest = {
        'schema': 'compare_v1',
        'created_at': datetime.now(WITA_TZ).isoformat(timespec='seconds'),
        'trace': args.trace,
        'trace_ticks': len(ts_index),
        'run_a': {'run_id': args.run_a, 'label': label_a, 'tick_start': tick_a},
        'run_b': {'run_id': args.run_b, 'label': label_b, 'tick_start': tick_b},
        'metrics_units': metrics_units,
    }
    with open(os.path.join(out_dir, 'manifest.json'), 'w') as f:
        json.dump(manifest, f, indent=2)

    print(f'[COMPARE] Selesai → {out_dir}/')
    print(f'[COMPARE] Visualisasi: ./env/bin/python3 compare_visualizer.py --compare-dir {out_dir}')


if __name__ == '__main__':
    main()
