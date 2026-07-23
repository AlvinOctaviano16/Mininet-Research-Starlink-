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
import statistics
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

    # sharex=False (default): tiap unit = skenario berbeda yang berjalan di
    # window tick BERBEDA (berurutan: tcp→udp→u2u) → sumbu-x per-subplot dikunci
    # ke window IRISAN unit itu sendiri (set_xlim di loop), bukan rentang
    # gabungan seluruh sesi (yang membuat data mengkerut di pojok subplot).
    fig, axes = plt.subplots(n, 1, figsize=(11, max(2.6 * n, 3.2)), squeeze=False)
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

        # Kunci sumbu-x ke window IRISAN unit ini (extent data xa+xb), bukan
        # rentang gabungan semua unit. Tanpa ini, subplot dgn data di tick
        # 54-227 tampil di sumbu 54-1376 (mengkerut). Margin 2% biar titik tepi
        # tak mepet bingkai. xlabel per-subplot krn tiap window beda.
        xs_all = xa + xb
        if xs_all:
            lo, hi = min(xs_all), max(xs_all)
            pad = max(1.0, (hi - lo) * 0.02)
            ax.set_xlim(lo - pad, hi + pad)
        ax.set_xlabel('Trace tick (geometri satelit identik)', fontsize=9)
    fig.suptitle(f'{title} — {label_a} vs {label_b}', fontsize=13, y=0.995)
    fig.tight_layout(rect=[0, 0, 1, 0.99])

    png = os.path.join(images_dir, f'compare_{metric}.png')
    pdf = os.path.join(images_dir, f'compare_{metric}.pdf')
    fig.savefig(pdf, dpi=300, bbox_inches='tight', format='pdf')
    fig.savefig(png, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f'[OK] compare_{metric}.png + .pdf  ({n} unit)')


# ── Tabel Noise & Korelasi ────────────────────────────────────────────────────

def _spearman(A, B):
    """Spearman ρ (rank correlation) — manual, tanpa scipy. SAMA dgn skrip
    analisis sebelumnya agar angka konsisten. Rank sederhana (ties diurut stabil)."""
    n = len(A)
    if n < 3:
        return float('nan')

    def rank(x):
        idx = sorted(range(len(x)), key=lambda i: x[i])
        r = [0] * len(x)
        for pos, i in enumerate(idx):
            r[i] = pos + 1
        return r

    ra, rb = rank(A), rank(B)
    d2 = sum((ra[i] - rb[i]) ** 2 for i in range(n))
    return 1 - 6 * d2 / (n * (n ** 2 - 1))


def _paired(series_unit):
    """{'A':[...], 'B':[...]} (None utk sel kosong) → (A, B) hanya pasangan lengkap."""
    a = series_unit.get('A', [])
    b = series_unit.get('B', [])
    A, B = [], []
    for va, vb in zip(a, b):
        if va is not None and vb is not None:
            A.append(va)
            B.append(vb)
    return A, B


def _noise_floor(A, B):
    """Noise floor = sebaran %diff simetris PER-TICK → (median, p90).

    Beda dari '%diff mean' (selisih rata-rata, di mana noise saling MENIADAKAN):
    ini distribusi |A_t−B_t| / max(|A_t|,|B_t|) × 100 tiap tick, jadi mengukur
    ketidaksepakatan run-ke-run YANG SEBENARNYA (algoritma+geometri identik →
    seluruh sebaran ini = lantai noise metrik itu). median = tipikal, p90 = ekor.

    Penyebut = max(|A|,|B|) → rentang TERIKAT [0%,100%] (bukan mean → [0%,200%]).
    Bukti batas: WLOG A≥B≥0 → |A−B|/max = (A−B)/A = 1−B/A ≤ 1 = 100%, tercapai
    saat salah satu = 0. Tetap SIMETRIS (max tak peduli urutan A/B). Baca:
    "berapa % dari nilai terbesar yang berbeda". NaN bila < 3 pasangan lengkap."""
    ps = []
    for a, b in zip(A, B):
        d = max(abs(a), abs(b))
        if d > 0:
            ps.append(100.0 * abs(a - b) / d)
    if len(ps) < 3:
        return float('nan'), float('nan')
    ps.sort()
    med = statistics.median(ps)
    p90 = ps[max(0, int(0.9 * len(ps)) - 1)]
    return med, p90


def _compute_stats(csv_path):
    """→ list (unit, mean_A, mean_B, %diff_mean, floor_med, floor_p90, pearson_r,
    spearman_rho), urut unit."""
    _, series = _read_aligned(csv_path)
    out = []
    for unit in sorted(series):
        A, B = _paired(series[unit])
        if len(A) < 3:
            continue
        mA, mB = statistics.mean(A), statistics.mean(B)
        # %diff SIMETRIS terikat [0%,100%]: tidak ada "nilai awal"/referensi — A & B
        # setara (algoritma sama, geometri identik). Denominator = max(|mA|,|mB|)
        # → hasil sama bila A↔B ditukar, DAN mentok 100% (bekas: /mean → [0,200%];
        # jauh bekas: /mA → asimetris). Baca: "% dari mean terbesar yang berbeda".
        denom = max(abs(mA), abs(mB))
        pct = 100.0 * abs(mA - mB) / denom if denom else 0.0
        fl_med, fl_p90 = _noise_floor(A, B)
        try:
            r = statistics.correlation(A, B)   # Pearson (butuh variansi > 0)
        except Exception:
            r = float('nan')
        out.append((unit, mA, mB, pct, fl_med, fl_p90, r, _spearman(A, B)))
    return out


def _render_stats_table(aligned_dir, images_dir, label_a, label_b):
    """Render 1 gambar tabel (semua metrik, grup per-metrik) → compare_stats_table.
    Kolom: Metrik, unit, mean_A, mean_B, %diff simetris, noise floor (median &
    p90 %diff per-tick), Pearson r, Spearman ρ."""
    metrics = [('throughput', 'THROUGHPUT'), ('rtt', 'RTT'),
               ('cwnd', 'CWND'), ('loss', 'LOSS')]
    groups = []
    for met, title in metrics:
        p = os.path.join(aligned_dir, f'{met}_aligned.csv')
        if os.path.exists(p):
            rows = _compute_stats(p)
            if rows:
                groups.append((title, rows))
    if not groups:
        return False

    header = ['Metrik', 'unit', f'mean\n{label_a}', f'mean\n{label_b}',
              '%diff\nsimetris', 'floor\nmedian', 'floor\np90',
              'Pearson\nr', 'Spearman\nρ']
    band = ['#eef2f6', '#ffffff']          # dua abu sangat terang (recessive)

    def _fmt(x):
        return '—' if x != x else f'{x:.3f}'   # NaN → em-dash

    def _fpc(x):
        return '—' if x != x else f'{x:.1f}%'   # NaN → em-dash

    cell_text, cell_colors = [], []
    for gi, (title, rows) in enumerate(groups):
        bg = band[gi % 2]
        for ri, (unit, mA, mB, pct, fl_med, fl_p90, r, rho) in enumerate(rows):
            cell_text.append([title if ri == 0 else '', unit,
                              f'{mA:.2f}', f'{mB:.2f}', f'{pct:.1f}%',
                              _fpc(fl_med), _fpc(fl_p90),
                              _fmt(r), _fmt(rho)])
            cell_colors.append([bg] * len(header))

    nrows = len(cell_text)
    fig, ax = plt.subplots(figsize=(12, max(2.6, 0.34 * (nrows + 1) + 0.7)))
    ax.axis('off')
    ax.set_title(f'Noise floor (%diff per-tick) & Korelasi per unit — {label_a} vs {label_b}',
                 fontsize=12, pad=14, loc='left')

    tbl = ax.table(cellText=cell_text, colLabels=header, cellColours=cell_colors,
                   colWidths=[0.12, 0.18, 0.10, 0.10, 0.10, 0.10, 0.10, 0.10, 0.11],
                   loc='center', cellLoc='right')
    tbl.auto_set_font_size(False)
    tbl.set_fontsize(8.5)
    tbl.scale(1, 1.4)
    for (row, col), cell in tbl.get_celld().items():
        cell.set_edgecolor('#d0d5da')
        cell.set_linewidth(0.4)
        if row == 0:                                    # header
            cell.set_facecolor('#2b3a4a')
            cell.set_text_props(color='white', fontweight='bold', ha='center')
            cell.set_height(cell.get_height() * 1.7)
        elif col in (0, 1):                             # Metrik & unit rata-kiri
            cell.set_text_props(ha='left',
                                fontweight='bold' if col == 0 else 'normal')

    png = os.path.join(images_dir, 'compare_stats_table.png')
    pdf = os.path.join(images_dir, 'compare_stats_table.pdf')
    fig.savefig(pdf, dpi=300, bbox_inches='tight', format='pdf')
    fig.savefig(png, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f'[OK] compare_stats_table.png + .pdf  ({nrows} baris)')
    return True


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

    # Tabel ringkasan Noise & Korelasi (1 gambar, semua metrik)
    if _render_stats_table(aligned_dir, images_dir, label_a, label_b):
        made += 1

    if made == 0:
        print('[WARN] Tidak ada CSV aligned untuk diplot.')
    else:
        print(f'\n{made} gambar perbandingan → {images_dir}/')


if __name__ == '__main__':
    main()
