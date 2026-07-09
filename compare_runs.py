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

# Ambang warning coverage irisan (dikonfirmasi user 9 Jul 2026): irisan suatu
# unit < 50% dari min(durasi_A, durasi_B) → warning keras (tidak mengubah data,
# hanya alarm). Menangkap kegagalan kasar (mis. replay kehabisan --num-ticks).
COVERAGE_WARN_PCT = 50.0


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
    """→ (units_metrics, tickstart_info, tickend_info).
    units_metrics: {unit_name: {metric: {tick: value}}}.
    tickstart_info: {unit_name: tick_start} (baris timeline PERTAMA).
    tickend_info:   {unit_name: tick_end}   (baris timeline TERAKHIR).
    """
    units = {}
    tickstarts = {}
    tickends = {}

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
            # tick_start/end = tick pada baris timeline pertama & terakhir
            tickstarts[unit_name] = ts_index.get(timeline[0][1])
            tickends[unit_name] = ts_index.get(timeline[-1][1])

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
                tickends[f'udp_u2u_{tag}'] = ts_index.get(timeline[-1][1])
        # rtt bidir (ping tunggal untuk sesi video call)
        rtt = _ping_rtt_by_tick(os.path.join(d, 'ping_bidir.log'), e2t)
        if rtt:
            units['udp_u2u_bidir'] = {'rtt': rtt}
            tickstarts['udp_u2u_bidir'] = ts_index.get(timeline[0][1])
            tickends['udp_u2u_bidir'] = ts_index.get(timeline[-1][1])

    return units, tickstarts, tickends


# ── penulisan output ───────────────────────────────────────────────────────────

def compute_overlaps(units_a, ts_a, te_a, units_b, ts_b, te_b,
                     warn_pct=COVERAGE_WARN_PCT):
    """Hitung irisan tick PER UNIT (independen antar unit). → {unit: info}.

    Tiap unit pakai tick_start/tick_end MILIKNYA sendiri (dari tick_timeline
    unit itu) — bukan satu offset global per sesi. Jadi drift overhead yang
    berbeda antar skenario (TCP vs UDP vs U2U) ditangani per-unit dengan benar.
    """
    out = {}
    for u in sorted(set(units_a) | set(units_b)):
        sa, ea = ts_a.get(u), te_a.get(u)
        sb, eb = ts_b.get(u), te_b.get(u)
        ra = [sa, ea] if (u in units_a and sa is not None and ea is not None) else None
        rb = [sb, eb] if (u in units_b and sb is not None and eb is not None) else None
        info = {'tick_range_a': ra, 'tick_range_b': rb, 'intersection': None,
                'n_ticks_both': 0, 'n_ticks_only_a': 0, 'n_ticks_only_b': 0,
                'coverage_pct': 0.0, 'warning': None}
        if ra is None or rb is None:
            if ra is None and rb is None:
                info['warning'] = 'tak ada tick range di A maupun B'
            elif ra is None:
                info['warning'] = 'unit hanya ada di run B — tak ada overlap'
            else:
                info['warning'] = 'unit hanya ada di run A — tak ada overlap'
            out[u] = info
            continue
        lo, hi = max(ra[0], rb[0]), min(ra[1], rb[1])
        dur_a, dur_b = ra[1] - ra[0] + 1, rb[1] - rb[0] + 1
        if lo <= hi:
            n_both = hi - lo + 1
            cov = n_both / max(min(dur_a, dur_b), 1) * 100.0
            info.update({'intersection': [lo, hi], 'n_ticks_both': n_both,
                         'n_ticks_only_a': dur_a - n_both,
                         'n_ticks_only_b': dur_b - n_both,
                         'coverage_pct': round(cov, 1)})
            if cov < warn_pct:
                info['warning'] = (f'coverage {cov:.1f}% < {warn_pct:.0f}% — '
                                   f'irisan kecil, PERIKSA (mis. replay kehabisan tick)')
        else:
            info.update({'n_ticks_only_a': dur_a, 'n_ticks_only_b': dur_b,
                         'warning': 'TIDAK ADA overlap — unit dikeluarkan dari aligned CSV'})
        out[u] = info
    return out


def _units_with_metric(metric, units_a, units_b):
    return sorted({u for u in units_a if metric in units_a[u]} |
                  {u for u in units_b if metric in units_b[u]})


def _write_csv(path, metric, units_a, units_b, unit_names, tick_filter):
    """Tulis CSV: tick, <unit>__A, <unit>__B. tick_filter(unit, tick)->bool
    diterapkan PER SEL (bukan hanya per-baris) — supaya data unit lain yang di
    LUAR window unit ini tidak bocor ke baris tick milik unit lain."""
    if not unit_names:
        return None
    ticks = set()
    for u in unit_names:
        for src in (units_a, units_b):
            for tk in src.get(u, {}).get(metric, {}):
                if tick_filter(u, tk):
                    ticks.add(tk)
    header = ['tick']
    for u in unit_names:
        header += [f'{u}__A', f'{u}__B']
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(header)
        for tk in sorted(ticks):
            row = [tk]
            for u in unit_names:
                if tick_filter(u, tk):
                    row += [units_a.get(u, {}).get(metric, {}).get(tk, ''),
                            units_b.get(u, {}).get(metric, {}).get(tk, '')]
                else:
                    row += ['', '']          # tick di luar window unit ini
            w.writerow(row)
    return unit_names


def _write_intersect_csv(path, metric, units_a, units_b, overlaps):
    """CSV RESMI: HANYA unit dgn irisan valid, HANYA tick di dalam irisan unit itu."""
    unit_names = [u for u in _units_with_metric(metric, units_a, units_b)
                  if overlaps.get(u, {}).get('intersection')]
    def _in_overlap(u, tk):
        lo, hi = overlaps[u]['intersection']
        return lo <= tk <= hi
    return _write_csv(path, metric, units_a, units_b, unit_names, _in_overlap)


def _write_union_csv(path, metric, units_a, units_b):
    """CSV DIAGNOSTIK (union): semua unit + semua tick (perilaku lama)."""
    unit_names = _units_with_metric(metric, units_a, units_b)
    return _write_csv(path, metric, units_a, units_b, unit_names, lambda u, tk: True)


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

    units_a, ts_a, te_a = extract_run(dir_a, ts_index)
    units_b, ts_b, te_b = extract_run(dir_b, ts_index)
    print(f'[COMPARE] Unit A: {sorted(units_a)}')
    print(f'[COMPARE] Unit B: {sorted(units_b)}')
    if not units_a or not units_b:
        print('[WARN] Salah satu run tidak punya unit teralign — cek tick_timeline_*.csv '
              'ada & trace benar.', file=sys.stderr)

    # ── Irisan (intersect) tick PER UNIT + laporan overlap ──
    overlaps = compute_overlaps(units_a, ts_a, te_a, units_b, ts_b, te_b)
    print('[COMPARE] ── Overlap per unit (irisan A∩B) ──')
    for u in sorted(overlaps):
        ov = overlaps[u]
        if ov['intersection']:
            lo, hi = ov['intersection']
            msg = f'irisan [{lo},{hi}] = {ov["n_ticks_both"]} tick ({ov["coverage_pct"]}%)'
        else:
            msg = 'TIDAK ADA irisan'
        flag = f'  ⚠ {ov["warning"]}' if ov['warning'] else ''
        print(f'[COMPARE]   {u:20s} {msg}{flag}')

    out_dir = os.path.join(base, f'compare_{args.run_a}_vs_{args.run_b}')
    aligned_dir = os.path.join(out_dir, 'aligned')
    os.makedirs(aligned_dir, exist_ok=True)

    metrics_units = {}
    for metric in METRICS:
        # RESMI: irisan (dipangkas per unit ke [max(start),min(end)]).
        # DIAGNOSTIK: union (semua tick, selalu ditulis — dikonfirmasi user).
        ip = os.path.join(aligned_dir, f'{metric}_aligned.csv')
        up = os.path.join(aligned_dir, f'{metric}_full_union.csv')
        used = _write_intersect_csv(ip, metric, units_a, units_b, overlaps)
        _write_union_csv(up, metric, units_a, units_b)
        if used:
            metrics_units[metric] = used
            print(f'[COMPARE] {metric:11s} → {os.path.basename(ip)} (irisan; '
                  f'unit: {", ".join(used)}) + {os.path.basename(up)} (union)')
        else:
            print(f'[COMPARE] {metric:11s} → tak ada unit ber-irisan valid; '
                  f'lihat {os.path.basename(up)} (union) untuk diagnostik')

    # symlink read-only ke data mentah kedua run (tanpa copy)
    _make_symlink(os.path.join(out_dir, 'run_A'), os.path.join('..', args.run_a))
    _make_symlink(os.path.join(out_dir, 'run_B'), os.path.join('..', args.run_b))

    # cek folder images (dari visualizer.py) — warning, TIDAK auto-jalankan
    for tag, d in (('A', dir_a), ('B', dir_b)):
        if not os.path.isdir(os.path.join(d, 'images')):
            print(f'[WARN] run {tag} belum punya images/ — jalankan dulu:\n'
                  f'       python3 tests/visualizer.py --run-id {args.run_a if tag=="A" else args.run_b}')

    manifest = {
        'schema': 'compare_v2',
        'created_at': datetime.now(WITA_TZ).isoformat(timespec='seconds'),
        'trace': args.trace,
        'trace_ticks': len(ts_index),
        'coverage_warn_pct': COVERAGE_WARN_PCT,
        'run_a': {'run_id': args.run_a, 'label': label_a,
                  'tick_start': ts_a, 'tick_end': te_a},
        'run_b': {'run_id': args.run_b, 'label': label_b,
                  'tick_start': ts_b, 'tick_end': te_b},
        'overlap': overlaps,
        'metrics_units': metrics_units,
    }
    with open(os.path.join(out_dir, 'manifest.json'), 'w') as f:
        json.dump(manifest, f, indent=2)

    print(f'[COMPARE] Selesai → {out_dir}/')
    print(f'[COMPARE] Visualisasi: ./env/bin/python3 compare_visualizer.py --compare-dir {out_dir}')


if __name__ == '__main__':
    main()
