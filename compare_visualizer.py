#!/usr/bin/env python3
"""compare_visualizer.py — Plot perbandingan A vs B dari CSV teralign yang
diproduksi compare_runs.py. Sumbu-X = TRACE TICK (geometri satelit identik),
dua garis per unit (algoritma A vs B).

Read-only terhadap aligned CSV; output PNG+PDF ke <compare-dir>/images/.
Tidak hardcode 2 algoritma pada level konsep — kolom A/B dibaca dari header CSV,
label dari manifest.json (siap diperluas ke banyak run di Tahap 6).

Pakai:
  ./env/bin/python3 compare_visualizer.py --compare-dir results/compare_<A>_vs_<B>
"""

import argparse
import json
import os
import sys

import matplotlib
import matplotlib.pyplot as plt

matplotlib.use('Agg')

# Label sumbu-Y + judul per metrik
METRIC_INFO = {
    'throughput': ('Throughput (Mbps)', 'Throughput'),
    'rtt':        ('RTT (ms)',          'Latency (RTT)'),
    'cwnd':       ('CWND (pkts)',       'TCP Congestion Window'),
    'loss':       ('Loss (%)',          'Packet Loss'),
}
C_A = '#1a6faf'   # biru — algoritma A
C_B = '#c1440e'   # oranye-merah — algoritma B


def _read_aligned(path):
    """Baca CSV aligned tanpa pandas → (ticks, {unit: {'A':[...], 'B':[...]}}).
    Sel kosong → None (tidak diplot)."""
    import csv
    with open(path, newline='') as f:
        rows = list(csv.reader(f))
    header, data = rows[0], rows[1:]
    units = {}
    for j, col in enumerate(header[1:], start=1):
        unit, _, side = col.rpartition('__')   # '<unit>__A'
        units.setdefault(unit, {})[side] = j
    ticks = [int(r[0]) for r in data]

    def col(j):
        out = []
        for r in data:
            try:
                out.append(float(r[j]) if r[j] != '' else None)
            except ValueError:
                out.append(None)
        return out

    series = {u: {side: col(j) for side, j in sides.items()}
              for u, sides in units.items()}
    return ticks, series


def _plot_metric(metric, csv_path, images_dir, label_a, label_b):
    ticks, series = _read_aligned(csv_path)
    ylabel, title = METRIC_INFO.get(metric, (metric, metric))
    unit_names = sorted(series)
    n = len(unit_names)
    if n == 0:
        return

    fig, axes = plt.subplots(n, 1, figsize=(11, max(2.6 * n, 3.2)), squeeze=False,
                             sharex=True)
    axes = axes[:, 0]

    def _xy(ticks, ys):
        xs = [t for t, y in zip(ticks, ys) if y is not None]
        vs = [y for y in ys if y is not None]
        return xs, vs

    for ax, unit in zip(axes, unit_names):
        a = series[unit].get('A', [None] * len(ticks))
        b = series[unit].get('B', [None] * len(ticks))
        xa, ya = _xy(ticks, a)
        xb, yb = _xy(ticks, b)
        if xa:
            ax.plot(xa, ya, color=C_A, lw=1.4, marker='.', ms=3, label=label_a)
        if xb:
            ax.plot(xb, yb, color=C_B, lw=1.4, marker='.', ms=3, label=label_b)
        ax.set_title(unit, fontsize=10, loc='left')
        ax.set_ylabel(ylabel, fontsize=9)
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8, loc='best')

    axes[-1].set_xlabel('Trace tick (geometri satelit identik)', fontsize=10)
    fig.suptitle(f'{title} — {label_a} vs {label_b}', fontsize=13, y=0.995)
    fig.tight_layout(rect=[0, 0, 1, 0.99])

    png = os.path.join(images_dir, f'compare_{metric}.png')
    pdf = os.path.join(images_dir, f'compare_{metric}.pdf')
    fig.savefig(pdf, dpi=300, bbox_inches='tight', format='pdf')
    fig.savefig(png, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f'[OK] compare_{metric}.png + .pdf  ({n} unit)')


def main():
    ap = argparse.ArgumentParser(
        description='Plot perbandingan A vs B dari CSV teralign (compare_runs.py).')
    ap.add_argument('--compare-dir', required=True,
                    help='Folder hasil compare_runs.py (results/compare_<A>_vs_<B>).')
    args = ap.parse_args()

    cdir = args.compare_dir
    aligned_dir = os.path.join(cdir, 'aligned')
    if not os.path.isdir(aligned_dir):
        print(f'[ERROR] {aligned_dir} tidak ada. Jalankan compare_runs.py dulu.',
              file=sys.stderr)
        sys.exit(1)

    # label dari manifest (fallback A/B)
    label_a, label_b = 'A', 'B'
    mpath = os.path.join(cdir, 'manifest.json')
    if os.path.exists(mpath):
        try:
            m = json.load(open(mpath))
            label_a = m.get('run_a', {}).get('label', 'A')
            label_b = m.get('run_b', {}).get('label', 'B')
        except Exception:
            pass

    images_dir = os.path.join(cdir, 'images')
    os.makedirs(images_dir, exist_ok=True)

    made = 0
    for metric in ('throughput', 'rtt', 'cwnd', 'loss'):
        csv_path = os.path.join(aligned_dir, f'{metric}_aligned.csv')
        if os.path.exists(csv_path):
            _plot_metric(metric, csv_path, images_dir, label_a, label_b)
            made += 1

    if made == 0:
        print('[WARN] Tidak ada CSV aligned untuk diplot.')
    else:
        print(f'\n{made} gambar perbandingan → {images_dir}/')


if __name__ == '__main__':
    main()
