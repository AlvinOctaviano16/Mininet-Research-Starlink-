#!/usr/bin/env python3
"""healthcheck_run.py — Gerbang mutu pasca-run (env-2, 12 Jul).

MASALAH yang dicegah: sebuah run bisa "sakit" secara host-level (CPU contention,
TC stale) → RTT terukur MENYIMPANG dari fisika (mis. run-B 12 Jul: +2–5 ms
drift di atas propagasi, padahal rute identik run sehat). Tanpa gerbang otomatis,
run sakit menyelinap ke compare_runs → meracuni perbandingan algoritma.

CARA KERJA: bandingkan RTT ping TERUKUR vs RTT PROPAGASI yang diprediksi dari
geometri trace, per tick, untuk skenario UDP (antrian kosong → RTT = propagasi
murni; TCP DILEWATI karena bufferbloat membuat RTT ≫ propagasi — bukan tanda
sakit). Residual = terukur − prediksi:
  prediksi = 2 × (dist_user[ingress] + Σ ISL(path) + dist_gw[egress]) / c   (ms)
  rute per-tick direkonstruksi dari handover_*.csv (event → state per tick)
VERDICT per skenario:
  |median residual| kecil & stabil (≈ +0.3 ms, run sehat)  → SEHAT
  |median| > ambang ATAU spread(p90−p10) > ambang (+2–5 ms) → MENCURIGAKAN

Read-only. Exit 1 bila ada skenario MENCURIGAKAN (bisa dipakai gerbang pipeline).

Pakai:
  ./env/bin/python3 healthcheck_run.py --run <run_id> --trace traces/<t>.jsonl
      [--results-base results] [--median-thresh 1.5] [--spread-thresh 3.0]
"""

import argparse
import csv
import json
import os
import re
import statistics
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import constellation as C
import find_tick

C_KMS = 299792.458
PING_RE = re.compile(r'\[(\d+\.\d+)\].*time=(\d+\.?\d*)\s*ms')
UDP_SCENARIOS = ['uplink', 'downlink']   # UT1↔GW; u2u ditunda (routing lebih rumit)

# Residual < FAST_MARGIN_MS = paket tiba LEBIH CEPAT dari yg rute logis izinkan.
# Latensi host hanya bisa MENAMBAH delay → "lebih cepat" mustahil kecuali switch
# menempuh jalur lebih pendek dari rute tercatat = FORWARDING MISMATCH (flow basi,
# §15.10). −3.0 ms dikalibrasi di atas noise pengukuran run SEHAT (p10 ≈ −1.25 ms,
# terukur 13 Jul) namun jauh di bawah mismatch nyata (B/C ≈ −9 ms) → pemisah bersih.
FAST_MARGIN_MS = -3.0


def _load_timeline(path):
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path) as f:
        for r in csv.DictReader(f):
            try:
                rows.append((float(r['timestamp_unix']), r['timestamp_wita']))
            except (KeyError, ValueError):
                pass
    rows.sort()
    return rows


def _make_e2t(timeline, ts_index):
    """epoch → tick trace (via timestamp_wita aktif). None bila tak terpetakan."""
    def f(epoch):
        active = None
        for e, ts in timeline:
            if e <= epoch:
                active = ts
            else:
                break
        if active is None and timeline:
            active = timeline[0][1]
        return ts_index.get(active) if active is not None else None
    return f


def _events(handover_path, e2t):
    """handover_*.csv → list (tick, path[]) terurut. Event = perubahan rute;
    state berlaku dari tick event sampai event berikutnya."""
    out = []
    if not os.path.exists(handover_path):
        return out
    with open(handover_path) as f:
        for r in csv.DictReader(f):
            try:
                tk = e2t(float(r['timestamp_unix']))
            except (KeyError, ValueError):
                continue
            if tk is None:
                continue
            path = [s for s in (r.get('active_path') or '').split('|') if s]
            out.append((tk, path))
    out.sort(key=lambda x: x[0])
    return out


def _measured_by_tick(ping_path, e2t):
    buckets = defaultdict(list)
    if not os.path.exists(ping_path):
        return {}
    with open(ping_path) as f:
        for line in f:
            m = PING_RE.search(line)
            if m:
                tk = e2t(float(m.group(1)))
                if tk is not None:
                    buckets[tk].append(float(m.group(2)))
    return {tk: statistics.mean(v) for tk, v in buckets.items()}


def _predicted_rtt(snap, path, pop_delay_ms=0.0):
    """RTT propagasi (ms) dari geometri. path[0]=ingress, path[-1]=egress.
    Ditambah fiber GS-PoP pergi pulang. None bila satelit/jarak tak lengkap."""
    sats = snap['satellites']
    ingress, egress = path[0], path[-1]
    if ingress not in sats or egress not in sats:
        return None
    du = sats[ingress]['trajectory'][0].get('distance_user_km')
    dg = sats[egress]['trajectory'][0].get('distance_gw_km')
    if du is None or dg is None:
        return None
    isl_sum = 0.0
    for a, b in zip(path, path[1:]):
        d = sats[a]['trajectory'][0].get('isl_distance_km', {}).get(b)
        if d is None:
            return None
        isl_sum += d
    return 2.0 * (du + isl_sum + dg) / C_KMS * 1000.0 + 2.0 * pop_delay_ms


def check_scenario(run_dir, suffix, lines, ts_index, med_thresh, spread_thresh, mismatch_frac,
                   pop_delay_ms=C.POP_DELAY_MS):
    scen_dir = os.path.join(run_dir, 'udp')
    timeline = _load_timeline(os.path.join(scen_dir, f'tick_timeline_{suffix}.csv'))
    if not timeline:
        return None
    e2t = _make_e2t(timeline, ts_index)
    events = _events(os.path.join(scen_dir, f'handover_{suffix}.csv'), e2t)
    measured = _measured_by_tick(os.path.join(scen_dir, f'ping_{suffix}.log'), e2t)
    if not measured or not events:
        return None

    def route_at(tk):
        best = None
        for etk, path in events:
            if etk <= tk:
                best = path
            else:
                break
        return best

    residuals, details = [], []
    for tk in sorted(measured):
        path = route_at(tk)
        if not path or tk >= len(lines):
            continue
        pred = _predicted_rtt(json.loads(lines[tk]), path, pop_delay_ms)
        if pred is None:
            continue
        resid = measured[tk] - pred
        residuals.append(resid)
        details.append((tk, measured[tk], pred, resid))

    if len(residuals) < 5:
        return {'suffix': suffix, 'n': len(residuals), 'insufficient': True}

    rs = sorted(residuals)
    n = len(rs)
    med = statistics.median(rs)
    p10 = rs[int(0.1 * n)]
    p90 = rs[min(n - 1, int(0.9 * n))]
    spread = p90 - p10
    frac_fast = sum(1 for r in rs if r < FAST_MARGIN_MS) / n   # % tick "lebih cepat dari rute"

    # Klasifikasi penyebab (prioritas: mismatch > lambat > tak stabil).
    mismatch = frac_fast > mismatch_frac                       # forwarding mismatch (sisi cepat)
    slow = med > med_thresh                                    # sisi lambat (host/path panjang)
    unstable = spread > spread_thresh
    sick = mismatch or slow or unstable
    if mismatch:
        cause = 'FORWARDING MISMATCH ↓'
    elif slow:
        cause = 'LAMBAT ↑ (host/path)'
    elif unstable:
        cause = 'TAK STABIL (drift)'
    else:
        cause = 'SEHAT ✓'
    worst = sorted(details, key=lambda d: abs(d[3]), reverse=True)[:5]
    return {'suffix': suffix, 'n': n, 'median': med, 'p10': p10, 'p90': p90,
            'spread': spread, 'frac_fast': frac_fast, 'sick': sick, 'mismatch': mismatch,
            'cause': cause, 'worst': worst, 'insufficient': False}


def scan_test_completeness(run_dir):
    """Cek tiap iperf3 JSON: 'error' / 0 interval = test GAGAL TOTAL (mis. no-route
    saat connect → metrik kosong, 12 Jul). Menutup gap: cek RTT hanya skenario UDP,
    bisa MELEWATKAN TCP yang gagal connect. → list (label, alasan)."""
    checks = [
        ('tcp/tcp_uplink.json', 'TCP uplink'),
        ('tcp/tcp_downlink.json', 'TCP downlink'),
        ('udp/udp_uplink.json', 'UDP uplink'),
        ('udp/udp_downlink.json', 'UDP downlink'),
        ('tcp_u2u/tcp_ut1_to_ut2.json', 'TCP u2u→'),
        ('tcp_u2u/tcp_ut2_to_ut1.json', 'TCP u2u←'),
        ('udp_u2u/udp_c2s.json', 'UDP u2u c2s'),
        ('udp_u2u/udp_s2c.json', 'UDP u2u s2c'),
    ]
    failed = []
    for rel, label in checks:
        p = os.path.join(run_dir, rel)
        if not os.path.exists(p):
            continue   # skenario mungkin memang tak dijalankan
        try:
            with open(p) as f:
                d = json.load(f)
        except Exception:
            failed.append((label, 'JSON rusak/kosong'))
            continue
        if 'error' in d:
            failed.append((label, f"error: {str(d['error'])[:45]}"))
        elif len(d.get('intervals', [])) == 0:
            failed.append((label, '0 interval (gagal connect)'))
    return failed


def main():
    ap = argparse.ArgumentParser(description='Health-check run: RTT terukur vs prediksi geometri (env-2).')
    ap.add_argument('--run', required=True, help='run_id di bawah results-base')
    ap.add_argument('--trace', required=True, help='trace .jsonl yang MENGHASILKAN run ini')
    ap.add_argument('--results-base', default='results')
    ap.add_argument('--median-thresh', type=float, default=1.5,
                    help='|median residual| ms di atas ini → mencurigakan (default 1.5)')
    ap.add_argument('--spread-thresh', type=float, default=3.0,
                    help='spread p90−p10 ms di atas ini → mencurigakan (default 3.0)')
    ap.add_argument('--mismatch-frac', type=float, default=0.05,
                    help='fraksi tick "lebih cepat dari rute" di atas ini → FORWARDING '
                         'MISMATCH (default 0.05 = 5%%)')
    ap.add_argument('--pop-delay-ms', type=float, default=C.POP_DELAY_MS,
                    help='delay satu arah fiber GS-PoP saat run; pakai 0 untuk run lama '
                         '(sebelum PoP dipisah)')
    args = ap.parse_args()

    run_dir = os.path.join(args.results_base, args.run)
    if not os.path.isdir(run_dir):
        print(f'[ERROR] run tidak ada: {run_dir}', file=sys.stderr)
        sys.exit(2)
    if not os.path.exists(args.trace):
        print(f'[ERROR] trace tidak ada: {args.trace}', file=sys.stderr)
        sys.exit(2)

    with open(args.trace) as f:
        lines = f.readlines()
    ts_index = find_tick.build_ts_index(args.trace)

    print(f'[HEALTHCHECK] run={args.run} trace={os.path.basename(args.trace)} | ambang: '
          f'|median|>{args.median_thresh}ms, spread>{args.spread_thresh}ms, '
          f'fast>{args.mismatch_frac*100:.0f}%\n')
    print(f"{'skenario':10s} | {'n':>4s} | {'median':>7s} | {'p10':>7s} | {'p90':>7s} | "
          f"{'spread':>7s} | {'fast%':>5s} | verdict")
    print('-' * 84)

    any_sick = False
    any_mismatch = False
    any_checked = False
    for suffix in UDP_SCENARIOS:
        res = check_scenario(run_dir, suffix, lines, ts_index,
                             args.median_thresh, args.spread_thresh, args.mismatch_frac,
                             args.pop_delay_ms)
        if res is None:
            print(f"{'udp_' + suffix:10s} | (data tak lengkap — dilewati)")
            continue
        if res.get('insufficient'):
            print(f"{'udp_' + suffix:10s} | {res['n']:>4d} | (< 5 tick cocok — tak dinilai)")
            continue
        any_checked = True
        any_sick = any_sick or res['sick']
        any_mismatch = any_mismatch or res['mismatch']
        print(f"{'udp_' + suffix:10s} | {res['n']:>4d} | {res['median']:+6.2f}m | "
              f"{res['p10']:+6.2f}m | {res['p90']:+6.2f}m | {res['spread']:6.2f}m | "
              f"{res['frac_fast']*100:4.0f}% | {res['cause']}")
        if res['sick']:
            print('   tick pelaku terparah (tick, terukur, prediksi, residual, arah):')
            for tk, meas, pred, resid in res['worst']:
                arah = '↓ cepat=mismatch' if resid < 0 else '↑ lambat'
                print(f'      tick {tk}: {meas:.2f}ms vs {pred:.2f}ms → {resid:+.2f}ms  {arah}')

    # ── Kelengkapan test (menutup gap: cek RTT hanya skenario UDP) ──
    failed = scan_test_completeness(run_dir)
    if failed:
        print('\n[KELENGKAPAN] ⚠ test GAGAL/kosong — metrik tak terpakai:')
        for label, why in failed:
            print(f'   ✗ {label:12s}: {why}')
    else:
        print('\n[KELENGKAPAN] ✓ semua test menghasilkan data.')

    print('-' * 84)
    if not any_checked and not failed:
        print('VERDICT: tak ada skenario UDP yang bisa dinilai (data tak lengkap).')
        sys.exit(2)
    if failed:
        print('VERDICT KESELURUHAN: ⚠ ADA TEST GAGAL/KOSONG — run TAK LENGKAP '
              '(mis. "No route to host" saat connect; cek warm-up ARP / start terlalu '
              'dini). JANGAN pakai untuk compare — metrik ada yang hilang.')
        sys.exit(1)
    if any_mismatch:
        print('VERDICT KESELURUHAN: ⚠ FORWARDING MISMATCH — switch TAK mengikuti rute logis '
              '(paket lebih cepat dari yg rute izinkan). Kandidat utama: flow OpenFlow BASI '
              'dari run sebelumnya (§15.10). Restart controller+topo PENUH lalu ulangi. '
              'JANGAN pakai untuk compare.')
        sys.exit(1)
    if any_sick:
        print('VERDICT KESELURUHAN: ⚠ MENCURIGAKAN (lambat/tak stabil) — residual RTT '
              'menyimpang dari fisika. Selidiki beban host sebelum pakai untuk compare.')
        sys.exit(1)
    print('VERDICT KESELURUHAN: ✓ SEHAT — RTT konsisten dgn propagasi geometri. Aman untuk compare.')
    sys.exit(0)


if __name__ == '__main__':
    main()
