#!/usr/bin/env python3
"""analyze_order_sensitivity.py — Ukur "noise floor topologi" akibat urutan
pemrosesan slot pada build_greedy_topology (§10 #1, diagnosis Tahap 2).

MASALAH yang diukur: greedy di topology.py memproses satelit berurutan s1→s15
(urutan dict) dengan degree-cap 3. Yang diproses lebih dulu berprioritas klaim
laser → topologi akhir bergantung NOMOR SLOT (arbitrer, dari slot-assignment
radar — bukan fisika). Skrip ini KUANTIFIKASI kearbitreran itu: bandingkan
edge-set urutan kanonik (s1→s15) vs banyak urutan acak pada snapshot SAMA.

CARA KERJA (read-only, NOL modifikasi topology.py — §13.8 aman):
  Untuk tiap snapshot sampel dari trace:
    E_kanonik = build_greedy_topology(snap)                    # urutan asli
    untuk N permutasi acak:
      snap_perm = snap dgn dict 'satellites' diurut ulang acak # fungsi SAMA
      E_perm    = build_greedy_topology(snap_perm)
      edge_flip% = |E_kanonik △ E_perm| / |E_kanonik ∪ E_perm| × 100
  Rangkum sebaran edge_flip% (median=tipikal, p90=ekor) lintas snapshot×permutasi.

METRIK:
  edge_flip%  : % edge yang BERBEDA saat urutan diubah (0=kebal urutan, tinggi=rapuh)
  jaccard     : |∩|/|∪| kemiripan edge-set (1.0=identik)
  Δcomponents : perubahan jumlah connected component (perm - kanonik)
  Δisolated   : perubahan jumlah node degree-0
  canon_wpct  : persentil total-weight kanonik dlm sebaran permutasi (cek bias
                slot-order: ~50=tipikal, ekstrem=kanonik sistematis condong)

⚠ KETERBATASAN (dokumentasi jujur — lihat diskusi 12 Jul):
  1. Hanya ukur STRUKTUR edge, BUKAN dampak hilir (reachability/hop/no-route).
     Edge yang flip bisa periferal (tak dipakai jalur) atau krusial — tak dibedakan.
     Untuk dampak sebenarnya perlu jalankan handover.py di atas tiap graph (extension).
  2. dead_links=frozenset() (offline murni) — sensitivitas saat ISL mati tak tercakup.
  3. Cross-sectional per-snapshot; bias sistematis TERAKUMULASI sepanjang window
     nyata (urutan kanonik selalu sama tiap tick) tak terukur di sini.
  4. N permutasi acak seragam ≪ 15! → "max" = batas BAWAH worst-case sebenarnya.
  5. Satu trace → belum generalisasi (bandingkan ≥3 trace, §13.0).
  7. Permutasi seragam mungkin bukan null-model tepat (urutan kanonik punya
     struktur slot-assignment tersembunyi) → baca canon_wpct dgn hati-hati.
  8. Hanya acak urutan LUAR (antar-satelit); tie-break dict tetangga dalam tiap
     satelit (jarak persis sama) tak diuji — dilaporkan hitungan ties sbg proxy.

Pakai:
  ./env/bin/python3 analyze_order_sensitivity.py [--trace traces/env_test.jsonl]
      [--snapshots 80] [--permutations 50] [--seed 42] [--out order_sensitivity.csv]
"""

import argparse
import csv
import json
import os
import random
import statistics
import sys

import networkx as nx

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import topology
import handover


def _edge_set(G):
    """Edge-set undirected ternormalisasi (identik replay_harness: frozenset)."""
    return frozenset(frozenset(e) for e in G.edges())


def _total_weight(G):
    return sum(d['weight'] for _, _, d in G.edges(data=True))


def _count_ties(snap):
    """Hitung satelit yang punya ≥2 tetangga jarak PERSIS sama di top-5 terdekat
    (proxy keterbatasan #8: tie-break dict tetangga dalam-satelit)."""
    n = 0
    for data in snap['satellites'].values():
        dists = sorted(data['trajectory'][0]['isl_distance_km'].values())[:5]
        if len(dists) != len(set(dists)):
            n += 1
    return n


def _permuted_snapshot(snap, order):
    """Snapshot dgn dict 'satellites' diurut ulang sesuai `order` (list s_id).
    Shallow copy — nilai satelit di-share (build_greedy_topology read-only)."""
    new = dict(snap)
    new['satellites'] = {k: snap['satellites'][k] for k in order}
    return new


def _percentile(sorted_vals, target):
    """% nilai < target dalam sorted_vals (0..100). Placement kanonik."""
    if not sorted_vals:
        return float('nan')
    below = sum(1 for v in sorted_vals if v < target)
    return 100.0 * below / len(sorted_vals)


def _path_delay(G, path):
    """Total weight (delay ms) sepanjang path. Bent-pipe/[S] → 0.0."""
    if not path or len(path) < 2:
        return 0.0
    return sum(G[path[i]][path[i + 1]]['weight'] for i in range(len(path) - 1))


def _route_deltas(G0, hp0, Gp, hpp, ut):
    """Dampak urutan pada ROUTING satu UT: (noroute_flip, Δhop, path_diff, %Δdelay).

    Ingress/egress graph-independent (§handover) → hanya PATH bisa beda. Δhop/
    path_diff/%Δdelay = None saat salah satu run no-route (tak terdefinisi)."""
    p0, pp = hp0[f'path_{ut}'], hpp[f'path_{ut}']
    nr0, nrp = (p0 is None), (pp is None)
    noroute_flip = (nr0 != nrp)
    if nr0 or nrp:
        return noroute_flip, None, None, None
    hop_change = abs((len(pp) - 1) - (len(p0) - 1))
    path_diff = (tuple(p0) != tuple(pp))
    d0, dp = _path_delay(G0, p0), _path_delay(Gp, pp)
    denom = max(abs(d0), abs(dp))
    delay_diff = 100.0 * abs(d0 - dp) / denom if denom > 0 else 0.0
    return noroute_flip, hop_change, path_diff, delay_diff


def analyze_snapshot(snap, n_perm, rng, reachability=False):
    """→ dict metrik satu snapshot (agregat atas n_perm permutasi).

    reachability=True → juga jalankan handover.select_handover_points di atas
    tiap graph (kanonik & permutasi), ukur dampak urutan pada ROUTING per UT."""
    G0 = topology.build_greedy_topology(snap)
    E0 = _edge_set(G0)
    w0 = _total_weight(G0)
    comp0 = nx.number_connected_components(G0)
    iso0 = sum(1 for n in G0.nodes() if G0.degree(n) == 0)
    hp0 = handover.select_handover_points(snap, G0, {}) if reachability else None

    keys = list(snap['satellites'].keys())
    flips, jaccards, dcomps, disos, wperms = [], [], [], [], []
    rr = {ut: {'nr': [], 'hop': [], 'pdiff': [], 'ddiff': []} for ut in ('ut1', 'ut2')}
    for _ in range(n_perm):
        order = keys[:]
        rng.shuffle(order)
        Gp = topology.build_greedy_topology(_permuted_snapshot(snap, order))
        Ep = _edge_set(Gp)
        union = E0 | Ep
        inter = E0 & Ep
        sym = len(union) - len(inter)
        flips.append(100.0 * sym / len(union) if union else 0.0)
        jaccards.append(len(inter) / len(union) if union else 1.0)
        dcomps.append(nx.number_connected_components(Gp) - comp0)
        disos.append(sum(1 for n in Gp.nodes() if Gp.degree(n) == 0) - iso0)
        wperms.append(_total_weight(Gp))
        if reachability:
            hpp = handover.select_handover_points(snap, Gp, {})
            for ut in ('ut1', 'ut2'):
                nrf, hopc, pdiff, ddiff = _route_deltas(G0, hp0, Gp, hpp, ut)
                rr[ut]['nr'].append(1 if nrf else 0)
                if hopc is not None:
                    rr[ut]['hop'].append(hopc)
                    rr[ut]['pdiff'].append(1 if pdiff else 0)
                    rr[ut]['ddiff'].append(ddiff)

    flips_s = sorted(flips)
    out = {
        'n_edges': G0.number_of_edges(),
        'n_components': comp0,
        'n_isolated': iso0,
        'flip_median': statistics.median(flips),
        'flip_p90': flips_s[max(0, int(0.9 * len(flips_s)) - 1)],
        'flip_max': max(flips),
        'jaccard_median': statistics.median(jaccards),
        'frac_comp_change': sum(1 for x in dcomps if x != 0) / n_perm,
        'frac_iso_change': sum(1 for x in disos if x != 0) / n_perm,
        'canon_wpct': _percentile(sorted(wperms), w0),
        'has_tie': 1 if _count_ties(snap) > 0 else 0,
        '_flips': flips,          # untuk agregat global
    }
    if reachability:
        def _med(xs):
            return statistics.median(xs) if xs else float('nan')

        def _frac(xs):
            return (100.0 * sum(xs) / len(xs)) if xs else float('nan')

        for ut in ('ut1', 'ut2'):
            out[f'{ut}_noroute_flip'] = _frac(rr[ut]['nr'])
            out[f'{ut}_hop_change_med'] = _med(rr[ut]['hop'])
            out[f'{ut}_path_diff'] = _frac(rr[ut]['pdiff'])
            out[f'{ut}_delay_diff_med'] = _med(rr[ut]['ddiff'])
            out[f'_{ut}_nr'] = rr[ut]['nr']       # pooling global
            out[f'_{ut}_hop'] = rr[ut]['hop']
            out[f'_{ut}_pdiff'] = rr[ut]['pdiff']
            out[f'_{ut}_ddiff'] = rr[ut]['ddiff']
    return out


def main():
    ap = argparse.ArgumentParser(
        description='Ukur sensitivitas topologi greedy terhadap urutan slot (floor topologi).')
    ap.add_argument('--trace', default='traces/env_test.jsonl')
    ap.add_argument('--snapshots', type=int, default=80,
                    help='jumlah snapshot disampel merata dari trace (default 80)')
    ap.add_argument('--permutations', type=int, default=50,
                    help='permutasi urutan acak per snapshot (default 50)')
    ap.add_argument('--seed', type=int, default=42)
    ap.add_argument('--out', default='order_sensitivity.csv')
    ap.add_argument('--reachability', action='store_true',
                    help='juga ukur dampak urutan pada ROUTING (no-route/hop/path/delay per UT) '
                         'via handover.py — menutup keterbatasan #1')
    args = ap.parse_args()

    if not os.path.exists(args.trace):
        print(f'[ERROR] trace tidak ada: {args.trace}', file=sys.stderr)
        sys.exit(1)

    with open(args.trace) as f:
        lines = f.readlines()
    total = len(lines)
    if total == 0:
        print('[ERROR] trace kosong', file=sys.stderr)
        sys.exit(1)

    # sampel merata: n_snapshots indeks tersebar 0..total-1
    n_snap = min(args.snapshots, total)
    step = max(1, total // n_snap)
    idxs = list(range(0, total, step))[:n_snap]

    rng = random.Random(args.seed)
    print(f'[ORDER-SENS] trace={args.trace} ({total} tick) | sampel {len(idxs)} '
          f'snapshot × {args.permutations} permutasi | seed={args.seed}')

    rows = []
    all_flips = []
    ties_snap = 0
    pool = {f'{ut}_{k}': [] for ut in ('ut1', 'ut2') for k in ('nr', 'hop', 'pdiff', 'ddiff')}
    for tick in idxs:
        snap = json.loads(lines[tick])
        m = analyze_snapshot(snap, args.permutations, rng, reachability=args.reachability)
        all_flips.extend(m.pop('_flips'))
        if args.reachability:
            for ut in ('ut1', 'ut2'):
                for k in ('nr', 'hop', 'pdiff', 'ddiff'):
                    pool[f'{ut}_{k}'].extend(m.pop(f'_{ut}_{k}'))
        ties_snap += m['has_tie']
        m['tick'] = tick
        rows.append(m)

    # ── tulis CSV ──
    cols = ['tick', 'n_edges', 'n_components', 'n_isolated', 'flip_median',
            'flip_p90', 'flip_max', 'jaccard_median', 'frac_comp_change',
            'frac_iso_change', 'canon_wpct', 'has_tie']
    if args.reachability:
        cols += ['ut1_noroute_flip', 'ut1_hop_change_med', 'ut1_path_diff',
                 'ut1_delay_diff_med', 'ut2_noroute_flip', 'ut2_hop_change_med',
                 'ut2_path_diff', 'ut2_delay_diff_med']
    with open(args.out, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] for c in cols])

    # ── ringkasan global ──
    af = sorted(all_flips)
    g_med = statistics.median(af)
    g_p90 = af[max(0, int(0.9 * len(af)) - 1)]
    g_max = max(af)
    jac_med = statistics.median([r['jaccard_median'] for r in rows])
    comp_changed = sum(1 for r in rows if r['frac_comp_change'] > 0)
    iso_med = statistics.median([r['n_isolated'] for r in rows])
    wpct_med = statistics.median([r['canon_wpct'] for r in rows])

    if g_med < 5:
        verd = 'RENDAH — order-noise sepele; greedy baseline defensible.'
    elif g_med < 20:
        verd = 'SEDANG — catat & perhitungkan order-noise saat banding algoritma.'
    else:
        verd = 'TINGGI — order dominan; kuat memotivasi algoritma bebas-urutan.'

    print(f'''
=== ORDER SENSITIVITY — {len(idxs)} snapshot × {args.permutations} permutasi ===
Edge-flip %:      median {g_med:5.1f}%   p90 {g_p90:5.1f}%   max {g_max:5.1f}%
Jaccard:          median {jac_med:5.3f}
Δ n_components:   berubah di {comp_changed}/{len(rows)} snapshot
n_isolated:       median {iso_med:.0f}
canon weight pctl: median {wpct_med:4.0f}  (≈50 tipikal; ekstrem = slot-order bias)
snapshot dgn tie jarak ISL: {ties_snap}/{len(rows)} (keterbatasan #8)
INTERPRETASI:     {verd}
→ CSV per-snapshot: {args.out}
⚠ Ini floor STRUKTUR (edge), bukan dampak reachability (#1); 1 trace (#5).''')

    if args.reachability:
        def _pmed(xs):
            return statistics.median(xs) if xs else float('nan')

        def _pfrac(xs):
            return (100.0 * sum(xs) / len(xs)) if xs else float('nan')

        print(f'''
=== REACHABILITY — dampak urutan pada ROUTING (menutup keterbatasan #1) ===
Ingress/egress graph-independent → hanya PATH yang bisa berubah antar-urutan.
       | no-route flip | Δhop median | path berubah | %Δdelay median | (n both-route)
UT1    | {_pfrac(pool['ut1_nr']):11.1f}%  | {_pmed(pool['ut1_hop']):10.2f}  | {_pfrac(pool['ut1_pdiff']):11.1f}% | {_pmed(pool['ut1_ddiff']):13.1f}% | {len(pool['ut1_hop'])}
UT2    | {_pfrac(pool['ut2_nr']):11.1f}%  | {_pmed(pool['ut2_hop']):10.2f}  | {_pfrac(pool['ut2_pdiff']):11.1f}% | {_pmed(pool['ut2_ddiff']):13.1f}% | {len(pool['ut2_hop'])}

no-route flip = % permutasi yang membalik status ada-rute vs kanonik
path berubah  = % (dari yang dua-duanya berute) dgn urutan satelit path BEDA
INTERPRETASI: bandingkan UT1 (co-located GW → bent-pipe, prediksi kebal) vs
              UT2 (multi-hop). Order-sensitivity 38% STRUKTURAL hanya BERDAMPAK
              bila kolom routing UT2 juga tinggi; bila rendah → edge yg flip
              kebanyakan periferal (jinak fungsional).''')


if __name__ == '__main__':
    main()
