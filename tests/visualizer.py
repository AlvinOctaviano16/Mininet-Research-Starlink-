"""
/home/octaviano16/Documents/Starlink-Research/mininet-implementation/tests/visualizer.py
visualizer.py — Analisis Baseline Performa Jaringan Satelit LEO Starlink
Menghasilkan 7 gambar terpisah (PNG + PDF per gambar):

  image1 : Throughput Downlink  (TCP vs UDP) — line plot + bar chart
  image2 : Throughput Uplink    (TCP vs UDP) — line plot + bar chart
  image3 : Latency Uplink       (TCP vs UDP) — line plot + bar chart
  image4 : Latency Downlink     (TCP vs UDP) — line plot + bar chart
  image5 : Packet Loss Downlink (TCP vs UDP) — line plot + bar chart
  image6 : Packet Loss Uplink   (TCP vs UDP) — line plot + bar chart
  image7 : TCP CWND             (Uplink vs Downlink) — single line plot

Jalankan dari direktori MININET-IMPLEMENTATION/:
    python3 tests/visualizer.py                 # run terbaru
    python3 tests/visualizer.py --run-id <id>   # pilih run tertentu
    python3 tests/visualizer.py --list          # daftar run tersedia
Output gambar tersimpan di results/<run-id>/images/.
"""

import os
import re
import sys
import json
import argparse
import numpy as np
import pandas as pd
import matplotlib
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
from matplotlib.lines import Line2D

matplotlib.use('Agg')
matplotlib.rcParams.update({
    'font.family':      'DejaVu Sans',
    'font.size':        10,
    'axes.titlesize':   12,
    'axes.labelsize':   10,
    'legend.fontsize':  9,
    'figure.dpi':       150,
    'axes.spines.top':  False,
    'axes.spines.right':False,
})

# ══ Path ══════════════════════════════════════════════════════════════════════

RESULTS_TCP = 'results/tcp'
RESULTS_UDP = 'results/udp'
OUTPUT_DIR  = 'results'
RESULTS_TCP_U2U = 'results/tcp_u2u'
RESULTS_UDP_U2U = 'results/udp_u2u'

# ══ Warna ═════════════════════════════════════════════════════════════════════

C_TCP     = '#1a6faf'   # biru tua   — TCP
C_UDP     = '#c0392b'   # merah tua  — UDP
C_CWND_UP = '#7d3c98'   # ungu tua   — CWND uplink
C_CWND_DN = '#c39bd3'   # ungu muda  — CWND downlink

C_HW_EGRESS  = '#27ae60'
C_HW_INGRESS = '#2980b9'
C_HW_FULL    = '#e74c3c'
C_HW_RELAY   = '#95a5a6'
# Warna Scenario C (4 seri harus mudah dibedakan)
C_U2U_TCP_FWD = '#1a6faf'   # biru   — TCP UT1→UT2
C_U2U_TCP_REV = '#16a085'   # teal   — TCP UT2→UT1
C_U2U_UDP_FWD = '#c0392b'   # merah  — UDP UT1→UT2
C_U2U_UDP_REV = '#e67e22'   # oranye — UDP UT2→UT1

ALPHA_LINE = 0.85
LW_MAIN    = 1.5
LW_HV      = 1.0

# ══ Parsers ═══════════════════════════════════════════════════════════════════

def load_iperf3(filepath):
    try:
        with open(filepath, 'r') as f:
            return json.load(f)
    except json.JSONDecodeError:
        # ── FIX: Handle double JSON dari iperf3 ──────────────────
        # MASALAH: Kadang file berisi dua JSON object berurutan
        # karena iperf3 server dari sesi sebelumnya belum mati
        # saat sesi baru dimulai. json.load() gagal dengan
        # "Extra data" error.
        #
        # SOLUSI: Parse hanya JSON pertama menggunakan raw_decode.
        try:
            with open(filepath, 'r') as f:
                raw = f.read()
            decoder = json.JSONDecoder()
            data, _ = decoder.raw_decode(raw)
            print(f'[WARN] {filepath}: double JSON detected, menggunakan yang pertama')
            return data
        except Exception as e2:
            print(f'[WARN] Tidak bisa membaca {filepath}: {e2}')
            return None
        # ─────────────────────────────────────────────────────────
    except Exception as e:
        print(f'[WARN] Tidak bisa membaca {filepath}: {e}')
        return None


def parse_intervals(data, protocol='TCP'):
    if not data or 'intervals' not in data:
        return None

    out = {'time': [], 'throughput_mbps': []}
    if protocol == 'TCP':
        out.update({'retransmits': [], 'rtt_ms': [], 'loss_pct': []})
    else:
        out.update({'loss_pct': [], 'jitter_ms': []})

    for iv in data['intervals']:
        s = iv.get('sum', {})
        out['time'].append(float(s.get('start', 0)))
        out['throughput_mbps'].append(float(s.get('bits_per_second', 0)) / 1e6)

        if protocol == 'TCP':
            retx       = int(s.get('retransmits', 0))
            bytes_sent = max(float(s.get('bytes', 1)), 1)
            pkts_est   = max(bytes_sent / 1448.0, 1)
            out['retransmits'].append(retx)
            # ── QTR3 FIX: Clamp loss estimation ke [0, 100]% ────
            # MASALAH: Saat handover, bytes_sent bisa mendekati 0
            # sementara retransmit tinggi (burst dari window lama).
            # Rumus retx/pkts_est × 100 menghasilkan >100% yang
            # mustahil dan mendistorsi rata-rata keseluruhan.
            #
            # PENTING: Ini adalah ESTIMASI dari retransmit rate,
            # bukan packet loss sejati. TCP retransmit bisa terjadi
            # karena congestion (bukan loss) dan bisa melebihi
            # jumlah paket baru di interval yang sama.
            raw_loss = retx / pkts_est * 100.0
            out['loss_pct'].append(min(raw_loss, 100.0))
        else:
            total = max(int(s.get('packets', 1)), 1)
            lost  = s.get('lost_packets')
            # ── FIX UDP LOSS: Fallback jika lost_packets None ────
            # MASALAH: iperf3 UDP client tidak mengetahui packet
            # loss per-interval (lost_packets=None). Hanya server
            # yang tahu.
            #
            # SOLUSI: Jika None, gunakan lost_percent dari server
            # output jika tersedia, atau set 0 sebagai fallback.
            # Data loss per-interval yang akurat hanya tersedia
            # di END SUMMARY via --get-server-output.
            if lost is None:
                lost = 0
            else:
                lost = int(lost)
            # ────────────────────────────────────────────────────
            out['loss_pct'].append(lost / total * 100.0)
            out['jitter_ms'].append(float(s.get('jitter_ms', 0)))

    return out


_PING_RE = re.compile(r'\[(\d+\.\d+)\].*time=(\d+\.?\d*)\s*ms')

def parse_udp_server_intervals(filepath):
    """
    Parse per-interval data dari iperf3 SERVER JSON.
    
    MASALAH: iperf3 client UDP tidak mengetahui packet loss dan jitter
    per-interval. Field lost_packets dan jitter_ms selalu None/0 di client.
    Hanya server yang mendeteksi gap di sequence number.
    
    SOLUSI: Baca file server JSON yang disimpan oleh test_runner
    via `iperf3 -s -1 -J > ..._server.json`. File ini berisi
    per-interval data lengkap dari perspektif server.
    """
    data = load_iperf3(filepath)
    if not data or 'intervals' not in data:
        return None

    out = {'time': [], 'loss_pct': [], 'jitter_ms': [], 'throughput_mbps': []}

    for iv in data['intervals']:
        s = iv.get('sum', {})
        out['time'].append(float(s.get('start', 0)))
        out['throughput_mbps'].append(float(s.get('bits_per_second', 0)) / 1e6)

        total = max(int(s.get('packets', 1)), 1)
        lost  = int(s.get('lost_packets', 0))
        out['loss_pct'].append(lost / total * 100.0)
        out['jitter_ms'].append(float(s.get('jitter_ms', 0)))

    return out

def parse_ping(filepath, t_start_file=None):
    timestamps, rtts = [], []
    try:
        with open(filepath, 'r') as f:
            for line in f:
                m = _PING_RE.search(line)
                if m:
                    timestamps.append(float(m.group(1)))
                    rtts.append(float(m.group(2)))
    except Exception as e:
        print(f'[WARN] Tidak bisa membaca {filepath}: {e}')
    if not timestamps:
        return [], []

    t0 = timestamps[0]
    if t_start_file:
        try:
            with open(t_start_file, 'r') as f:
                t0 = float(f.read().strip())
        except Exception:
            pass

    return [t - t0 for t in timestamps], rtts


def parse_cwnd(filepath):
    elapsed, cwnds = [], []
    try:
        df = pd.read_csv(filepath)
        if df.empty:
            return elapsed, cwnds
        for _, row in df.iterrows():
            try:
                elapsed.append(float(row['elapsed_s']))
                cwnds.append(float(row['cwnd_pkts']))
            except (ValueError, TypeError):
                pass
    except Exception as e:
        print(f'[WARN] Tidak bisa membaca {filepath}: {e}')
    return elapsed, cwnds


def parse_handover(filepath):
    result = {'all': [], 'egress': [], 'ingress': [], 'full': [], 'relay': []}
    try:
        df = pd.read_csv(filepath)
        if df.empty or 'elapsed_s' not in df.columns:
            return result
        for _, row in df.iterrows():
            t = row.get('elapsed_s')
            if pd.isna(t):
                continue
            t = float(t)
            result['all'].append(t)
            if 'prev_path' in df.columns:
                if (pd.isna(row.get('prev_ingress')) or
                        pd.isna(row.get('new_ingress')) or
                        pd.isna(row.get('prev_egress')) or
                        pd.isna(row.get('new_egress'))):
                    result['all'].pop()
                    continue
                pi = str(row.get('prev_ingress', ''))
                ni = str(row.get('new_ingress',  ''))
                pe = str(row.get('prev_egress',  ''))
                ne = str(row.get('new_egress',   ''))
                if (pi != ni) and (pe != ne):
                    result['full'].append(t)
                elif pi != ni:
                    result['ingress'].append(t)
                elif pe != ne:
                    result['egress'].append(t)
                else:
                    result['relay'].append(t)
            else:
                result['egress'].append(t)
    except Exception as e:
        print(f'[WARN] Tidak bisa membaca {filepath}: {e}')
    return result

# ══ Helper plot ════════════════════════════════════════════════════════════════

def add_handover_markers(ax, events_dict):
    style_map = {
        'egress':  (C_HW_EGRESS,  '--', 'Egress handover'),
        'ingress': (C_HW_INGRESS, '--', 'Ingress handover'),
        'full':    (C_HW_FULL,    '-',  'Full handover (ingress+egress)'),
        'relay':   (C_HW_RELAY,   ':',  'Relay handover (ISL only)'),
    }
    drawn = set()
    for hw_type, (color, ls, label) in style_map.items():
        for t in events_dict.get(hw_type, []):
            lbl = label if label not in drawn else '_nolegend_'
            ax.axvline(x=t, color=color, linestyle=ls,
                       linewidth=LW_HV, alpha=0.6, label=lbl)
            drawn.add(label)


def handover_legend_handles():
    return [
        Line2D([0],[0], color=C_HW_EGRESS,  linestyle='--', lw=LW_HV, label='Egress handover'),
        Line2D([0],[0], color=C_HW_INGRESS, linestyle='--', lw=LW_HV, label='Ingress handover'),
        Line2D([0],[0], color=C_HW_FULL,    linestyle='-',  lw=LW_HV, label='Full handover (ingress+egress)'),
        Line2D([0],[0], color=C_HW_RELAY,   linestyle=':',  lw=LW_HV, label='Relay handover (ISL only)'),
    ]


def style_ax(ax, xlabel='Waktu (detik)', ylabel='', title='', xlim_max=185):
    ax.set_xlabel(xlabel, fontsize=10)
    ax.set_ylabel(ylabel, fontsize=10)
    ax.set_title(title, fontweight='bold', pad=8)
    ax.grid(True, alpha=0.2, linestyle=':', color='gray')
    ax.set_xlim(left=0, right=xlim_max)
    ax.xaxis.set_major_locator(ticker.MultipleLocator(10))
    ax.xaxis.set_minor_locator(ticker.MultipleLocator(5))
    handles, labels = ax.get_legend_handles_labels()
    by_label = dict(zip(labels, handles))
    if by_label:
        ax.legend(by_label.values(), by_label.keys(),
                  loc='upper right', framealpha=0.88,
                  edgecolor='#cccccc', fontsize=9)


def style_bar_ax(ax, ylabel, title, labels):
    ax.set_ylabel(ylabel, fontsize=10)
    ax.set_title(title, fontweight='bold', pad=8)
    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels, fontsize=10)
    ax.grid(True, alpha=0.2, linestyle=':', axis='y', color='gray')
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.set_ylim(bottom=0)


def add_bar_labels(ax, bars, fmt='{:.2f}'):
    for bar in bars:
        h = bar.get_height()
        if h > 0:
            ax.text(bar.get_x() + bar.get_width() / 2,
                    h + h * 0.02, fmt.format(h),
                    ha='center', va='bottom', fontsize=9.5, fontweight='bold')


def save_figure(fig, name):
    pdf = f'{OUTPUT_DIR}/{name}.pdf'
    png = f'{OUTPUT_DIR}/{name}.png'
    fig.savefig(pdf, dpi=300, bbox_inches='tight', format='pdf')
    fig.savefig(png, dpi=150, bbox_inches='tight')
    print(f'[OK] {name}.pdf + .png')
    plt.close(fig)


def make_fig_2col(suptitle):
    """Figure 1 baris 2 kolom: line plot (lebar) | bar chart (sempit)."""
    fig, (ax_l, ax_b) = plt.subplots(
        1, 2, figsize=(15, 6),
        gridspec_kw={'width_ratios': [2.5, 1]}
    )
    fig.suptitle(suptitle, fontsize=11, fontweight='bold', y=1.02)
    return fig, ax_l, ax_b


def add_hw_legend_bottom(fig):
    """Tambahkan legend handover di bawah figure."""
    fig.legend(handles=handover_legend_handles(),
               loc='lower left', ncol=2, fontsize=8.5,
               frameon=True, edgecolor='#cccccc',
               bbox_to_anchor=(0.02, -0.10))

# ══ IMAGE 1: Throughput DOWNLINK ══════════════════════════════════════════════

def _compute_xlim(time_arrays, default=35, margin=1.05):
    """Batas x-axis dari data aktual — mendukung test 30s maupun 180s."""
    max_t = 0
    for arr in time_arrays:
        if arr is not None and len(arr) > 0:
            max_t = max(max_t, max(arr))
    return max_t * margin if max_t > 0 else default


def add_handover_markers_u2u(ax, events_dict, show_count=True):
    """
    Garis handover TANPA label legend → legend data tetap bersih
    (hanya berisi seri TCP/UDP). Key handover ada di legend bawah.
    Ringkasan jumlah handover ditaruh sebagai subtitle di atas plot
    agar tidak menutupi data.
    """
    style_map = {
        'egress':  (C_HW_EGRESS,  '--'),
        'ingress': (C_HW_INGRESS, '--'),
        'full':    (C_HW_FULL,    '-'),
        'relay':   (C_HW_RELAY,   ':'),
    }
    for hw_type, (color, ls) in style_map.items():
        for t in events_dict.get(hw_type, []):
            ax.axvline(x=t, color=color, linestyle=ls,
                       linewidth=LW_HV, alpha=0.55, label='_nolegend_')

    if show_count and events_dict.get('all'):
        txt = (f"Σ handover: {len(events_dict.get('all', []))}   "
               f"(Full:{len(events_dict.get('full', []))}  "
               f"Ingress:{len(events_dict.get('ingress', []))}  "
               f"Egress:{len(events_dict.get('egress', []))}  "
               f"Relay:{len(events_dict.get('relay', []))})")
        ax.text(0.5, 1.015, txt, transform=ax.transAxes,
                fontsize=8.5, ha='center', va='bottom', color='#555555')

def make_image1():
    hw_tcp = parse_handover(f'{RESULTS_TCP}/handover_downlink.csv')
    hw_udp = parse_handover(f'{RESULTS_UDP}/handover_downlink.csv')
    hw = {k: hw_tcp.get(k, []) + hw_udp.get(k, [])
          for k in ('egress', 'ingress', 'full', 'relay', 'all')}
    fig, ax_l, ax_b = make_fig_2col(
        'Image 1 — Throughput Downlink: TCP vs UDP\n'
        'Jaringan Satelit LEO Starlink | Durasi 180 detik'
    )

    tcp_avg = udp_avg = 0.0

    for proto, rdir, color in [('TCP', RESULTS_TCP, C_TCP), ('UDP', RESULTS_UDP, C_UDP)]:
        data = load_iperf3(f'{rdir}/{proto.lower()}_downlink.json')
        ivs  = parse_intervals(data, protocol=proto)
        if ivs:
            ax_l.plot(ivs['time'], ivs['throughput_mbps'],
                      color=color, linewidth=LW_MAIN, alpha=ALPHA_LINE,
                      label=f'{proto} Downlink')
            avg = float(np.mean(ivs['throughput_mbps']))
            if proto == 'TCP':
                tcp_avg = avg
            else:
                udp_avg = avg

    ax_l.axhline(150, color='#bdc3c7', linestyle='--', linewidth=0.9,
                 alpha=0.6, label='Ceiling (150 Mbps)')
    add_handover_markers(ax_l, hw)
    style_ax(ax_l, ylabel='Throughput (Mbps)', title='(a) Throughput Downlink vs Waktu')
    add_hw_legend_bottom(fig)

    bars = ax_b.bar(['TCP Downlink', 'UDP Downlink'], [tcp_avg, udp_avg],
                    color=[C_TCP, C_UDP], width=0.5, edgecolor='white', linewidth=1.2)
    add_bar_labels(ax_b, bars)
    style_bar_ax(ax_b, 'Rata-rata Throughput (Mbps)',
                 '(b) Rata-rata Throughput\nDownlink (180 detik)',
                 ['TCP Downlink', 'UDP Downlink'])

    plt.tight_layout()
    save_figure(fig, 'image1_throughput_downlink')

# ══ IMAGE 2: Throughput UPLINK ════════════════════════════════════════════════

def make_image2():
    hw_tcp = parse_handover(f'{RESULTS_TCP}/handover_uplink.csv')
    hw_udp = parse_handover(f'{RESULTS_UDP}/handover_uplink.csv')
    hw = {k: hw_tcp.get(k, []) + hw_udp.get(k, [])
          for k in ('egress', 'ingress', 'full', 'relay', 'all')}
    fig, ax_l, ax_b = make_fig_2col(
        'Image 2 — Throughput Uplink: TCP vs UDP\n'
        'Jaringan Satelit LEO Starlink | Durasi 180 detik'
    )

    tcp_avg = udp_avg = 0.0

    for proto, rdir, color in [('TCP', RESULTS_TCP, C_TCP), ('UDP', RESULTS_UDP, C_UDP)]:
        data = load_iperf3(f'{rdir}/{proto.lower()}_uplink.json')
        ivs  = parse_intervals(data, protocol=proto)
        if ivs:
            ax_l.plot(ivs['time'], ivs['throughput_mbps'],
                      color=color, linewidth=LW_MAIN, alpha=ALPHA_LINE,
                      label=f'{proto} Uplink')
            avg = float(np.mean(ivs['throughput_mbps']))
            if proto == 'TCP':
                tcp_avg = avg
            else:
                udp_avg = avg

    ax_l.axhline(20, color='#bdc3c7', linestyle='--', linewidth=0.9,
                 alpha=0.6, label='Ceiling (20 Mbps)')
    add_handover_markers(ax_l, hw)
    style_ax(ax_l, ylabel='Throughput (Mbps)', title='(a) Throughput Uplink vs Waktu')
    add_hw_legend_bottom(fig)

    bars = ax_b.bar(['TCP Uplink', 'UDP Uplink'], [tcp_avg, udp_avg],
                    color=[C_TCP, C_UDP], width=0.5, edgecolor='white', linewidth=1.2)
    add_bar_labels(ax_b, bars)
    style_bar_ax(ax_b, 'Rata-rata Throughput (Mbps)',
                 '(b) Rata-rata Throughput\nUplink (180 detik)',
                 ['TCP Uplink', 'UDP Uplink'])

    plt.tight_layout()
    save_figure(fig, 'image2_throughput_uplink')

# ══ IMAGE 3: Latency UPLINK ═══════════════════════════════════════════════════

def make_image3():
    hw_tcp = parse_handover(f'{RESULTS_TCP}/handover_uplink.csv')
    hw_udp = parse_handover(f'{RESULTS_UDP}/handover_uplink.csv')
    hw = {k: hw_tcp.get(k, []) + hw_udp.get(k, [])
          for k in ('egress', 'ingress', 'full', 'relay', 'all')}
    fig, ax_l, ax_b = make_fig_2col(
        'Image 3 — Latency (RTT) Uplink: TCP vs UDP\n'
        'Jaringan Satelit LEO Starlink | Durasi 180 detik'
    )

    tcp_rtts = udp_rtts = []

    t, r = parse_ping(f'{RESULTS_TCP}/ping_uplink.log',
                      t_start_file=f'{RESULTS_TCP}/t_start_uplink.txt')
    if t:
        ax_l.plot(t, r, color=C_TCP, linewidth=0.9, alpha=ALPHA_LINE, label='TCP Uplink')
        tcp_rtts = r

    t, r = parse_ping(f'{RESULTS_UDP}/ping_uplink.log')
    if t:
        ax_l.plot(t, r, color=C_UDP, linewidth=0.9, alpha=ALPHA_LINE, label='UDP Uplink')
        udp_rtts = r

    add_handover_markers(ax_l, hw)
    style_ax(ax_l, ylabel='RTT (ms)', title='(a) Latency Uplink vs Waktu')
    add_hw_legend_bottom(fig)

    tcp_avg = float(np.mean(tcp_rtts)) if tcp_rtts else 0.0
    udp_avg = float(np.mean(udp_rtts)) if udp_rtts else 0.0

    bars = ax_b.bar(['TCP Uplink', 'UDP Uplink'], [tcp_avg, udp_avg],
                    color=[C_TCP, C_UDP], width=0.5, edgecolor='white', linewidth=1.2)
    add_bar_labels(ax_b, bars)
    style_bar_ax(ax_b, 'Rata-rata Latency / RTT (ms)',
                 '(b) Rata-rata Latency\nUplink (180 detik)',
                 ['TCP Uplink', 'UDP Uplink'])

    plt.tight_layout()
    save_figure(fig, 'image3_latency_uplink')

# ══ IMAGE 4: Latency DOWNLINK ═════════════════════════════════════════════════

def make_image4():
    hw_tcp = parse_handover(f'{RESULTS_TCP}/handover_downlink.csv')
    hw_udp = parse_handover(f'{RESULTS_UDP}/handover_downlink.csv')
    hw = {k: hw_tcp.get(k, []) + hw_udp.get(k, [])
          for k in ('egress', 'ingress', 'full', 'relay', 'all')}
    fig, ax_l, ax_b = make_fig_2col(
        'Image 4 — Latency (RTT) Downlink: TCP vs UDP\n'
        'Jaringan Satelit LEO Starlink | Durasi 180 detik'
    )

    tcp_rtts = udp_rtts = []

    t, r = parse_ping(f'{RESULTS_TCP}/ping_downlink.log')
    if t:
        ax_l.plot(t, r, color=C_TCP, linewidth=0.9, alpha=ALPHA_LINE, label='TCP Downlink')
        tcp_rtts = r

    t, r = parse_ping(f'{RESULTS_UDP}/ping_downlink.log')
    if t:
        ax_l.plot(t, r, color=C_UDP, linewidth=0.9, alpha=ALPHA_LINE, label='UDP Downlink')
        udp_rtts = r

    add_handover_markers(ax_l, hw)
    style_ax(ax_l, ylabel='RTT (ms)', title='(a) Latency Downlink vs Waktu')
    add_hw_legend_bottom(fig)

    tcp_avg = float(np.mean(tcp_rtts)) if tcp_rtts else 0.0
    udp_avg = float(np.mean(udp_rtts)) if udp_rtts else 0.0

    bars = ax_b.bar(['TCP Downlink', 'UDP Downlink'], [tcp_avg, udp_avg],
                    color=[C_TCP, C_UDP], width=0.5, edgecolor='white', linewidth=1.2)
    add_bar_labels(ax_b, bars)
    style_bar_ax(ax_b, 'Rata-rata Latency / RTT (ms)',
                 '(b) Rata-rata Latency\nDownlink (180 detik)',
                 ['TCP Downlink', 'UDP Downlink'])

    plt.tight_layout()
    save_figure(fig, 'image4_latency_downlink')

# ══ IMAGE 5: Packet Loss DOWNLINK ═════════════════════════════════════════════

def make_image5():
    hw_tcp = parse_handover(f'{RESULTS_TCP}/handover_downlink.csv')
    hw_udp = parse_handover(f'{RESULTS_UDP}/handover_downlink.csv')
    fig, ax_l, ax_b = make_fig_2col(
        'Image 5 — Packet Loss Downlink: TCP vs UDP\n'
        'Jaringan Satelit LEO Starlink | Durasi 180 detik'
    )

    tcp_loss = udp_loss = []

    d = load_iperf3(f'{RESULTS_TCP}/tcp_downlink.json')
    ivs = parse_intervals(d, 'TCP')
    if ivs and ivs.get('loss_pct'):
        ax_l.plot(ivs['time'], ivs['loss_pct'], color=C_TCP,
                  linewidth=LW_MAIN, alpha=ALPHA_LINE,
                  label='TCP Downlink (retransmit %)')
        tcp_loss = ivs['loss_pct']

    d = load_iperf3(f'{RESULTS_UDP}/udp_downlink.json')

    # ── FIX UDP LOSS: Baca SERVER JSON untuk per-interval data ───
    # Client JSON tidak punya loss/jitter per-interval.
    # Server JSON punya data lengkap dari perspektif penerima.
    srv_ivs = parse_udp_server_intervals(f'{RESULTS_UDP}/udp_downlink_server.json')
    if srv_ivs and srv_ivs.get('loss_pct'):
        ax_l.plot(srv_ivs['time'], srv_ivs['loss_pct'], color=C_UDP,
                  linewidth=LW_MAIN, alpha=ALPHA_LINE,
                  label='UDP Downlink (loss %)')
        udp_loss = srv_ivs['loss_pct']
    else:
        # Fallback ke client data jika server JSON tidak tersedia
        ivs = parse_intervals(d, 'UDP')
        if ivs and ivs.get('loss_pct'):
            ax_l.plot(ivs['time'], ivs['loss_pct'], color=C_UDP,
                      linewidth=LW_MAIN, alpha=ALPHA_LINE,
                      label='UDP Downlink (loss %)')
            udp_loss = ivs['loss_pct']

    # END SUMMARY untuk bar chart
    udp_end_loss = 0.0
    if d and 'end' in d:
        end_sum = d['end'].get('sum', {})
        udp_end_loss = float(end_sum.get('lost_percent', 0))
    # ─────────────────────────────────────────────────────────────

    hw_combined = {
        k: hw_tcp.get(k, []) + hw_udp.get(k, [])
        for k in ('egress', 'ingress', 'full', 'relay', 'all')
    }
    add_handover_markers(ax_l, hw_combined)
    style_ax(ax_l, ylabel='Packet Loss (%)', title='(a) Packet Loss Downlink vs Waktu')
    add_hw_legend_bottom(fig)

    tcp_avg = float(np.mean(tcp_loss)) if tcp_loss else 0.0
    # ── FIX UDP LOSS: Gunakan END SUMMARY, bukan per-interval mean ──
    # Per-interval mean selalu 0 karena client tidak punya data loss.
    # END SUMMARY dari server adalah satu-satunya sumber yang akurat.
    udp_avg = udp_end_loss if udp_end_loss > 0 else (
        float(np.mean(udp_loss)) if udp_loss else 0.0
    )

    bars = ax_b.bar(['TCP Downlink', 'UDP Downlink'], [tcp_avg, udp_avg],
                    color=[C_TCP, C_UDP], width=0.5, edgecolor='white', linewidth=1.2)
    add_bar_labels(ax_b, bars, fmt='{:.3f}')
    style_bar_ax(ax_b, 'Rata-rata Packet Loss (%)',
                 '(b) Rata-rata Packet Loss\nDownlink (180 detik)',
                 ['TCP Downlink', 'UDP Downlink'])
    ax_b.annotate('*TCP: estimasi dari retransmit/paket',
                  xy=(0.04, 0.96), xycoords='axes fraction',
                  fontsize=7.5, color='gray', va='top')

    plt.tight_layout()
    save_figure(fig, 'image5_packetloss_downlink')

# ══ IMAGE 6: Packet Loss UPLINK ═══════════════════════════════════════════════

def make_image6():
    hw_tcp = parse_handover(f'{RESULTS_TCP}/handover_uplink.csv')
    hw_udp = parse_handover(f'{RESULTS_UDP}/handover_uplink.csv')
    hw_combined = {
        k: hw_tcp.get(k, []) + hw_udp.get(k, [])
        for k in ('egress', 'ingress', 'full', 'relay', 'all')
    }
    fig, ax_l, ax_b = make_fig_2col(
        'Image 6 — Packet Loss Uplink: TCP vs UDP\n'
        'Jaringan Satelit LEO Starlink | Durasi 180 detik'
    )

    tcp_loss = udp_loss = []

    d = load_iperf3(f'{RESULTS_TCP}/tcp_uplink.json')
    ivs = parse_intervals(d, 'TCP')
    if ivs and ivs.get('loss_pct'):
        ax_l.plot(ivs['time'], ivs['loss_pct'], color=C_TCP,
                  linewidth=LW_MAIN, alpha=ALPHA_LINE,
                  label='TCP Uplink (retransmit %)')
        tcp_loss = ivs['loss_pct']

    d = load_iperf3(f'{RESULTS_UDP}/udp_uplink.json')

    # ── FIX: Baca SERVER JSON untuk per-interval data ────────────
    srv_ivs = parse_udp_server_intervals(f'{RESULTS_UDP}/udp_uplink_server.json')
    if srv_ivs and srv_ivs.get('loss_pct'):
        ax_l.plot(srv_ivs['time'], srv_ivs['loss_pct'], color=C_UDP,
                  linewidth=LW_MAIN, alpha=ALPHA_LINE,
                  label='UDP Uplink (loss %)')
        udp_loss = srv_ivs['loss_pct']
    else:
        ivs = parse_intervals(d, 'UDP')
        if ivs and ivs.get('loss_pct'):
            ax_l.plot(ivs['time'], ivs['loss_pct'], color=C_UDP,
                      linewidth=LW_MAIN, alpha=ALPHA_LINE,
                      label='UDP Uplink (loss %)')
            udp_loss = ivs['loss_pct']

    udp_end_loss = 0.0
    if d and 'end' in d:
        end_sum = d['end'].get('sum', {})
        udp_end_loss = float(end_sum.get('lost_percent', 0))
    # ─────────────────────────────────────────────────────────────

    add_handover_markers(ax_l, hw_combined)
    style_ax(ax_l, ylabel='Packet Loss (%)', title='(a) Packet Loss Uplink vs Waktu')
    add_hw_legend_bottom(fig)

    tcp_avg = float(np.mean(tcp_loss)) if tcp_loss else 0.0
    # ── FIX UDP LOSS: Gunakan END SUMMARY ────────────────────────
    udp_avg = udp_end_loss if udp_end_loss > 0 else (
        float(np.mean(udp_loss)) if udp_loss else 0.0
    )
    # ─────────────────────────────────────────────────────────────

    bars = ax_b.bar(['TCP Uplink', 'UDP Uplink'], [tcp_avg, udp_avg],
                    color=[C_TCP, C_UDP], width=0.5, edgecolor='white', linewidth=1.2)
    add_bar_labels(ax_b, bars, fmt='{:.3f}')
    style_bar_ax(ax_b, 'Rata-rata Packet Loss (%)',
                 '(b) Rata-rata Packet Loss\nUplink (180 detik)',
                 ['TCP Uplink', 'UDP Uplink'])
    ax_b.annotate('*TCP: estimasi dari retransmit/paket',
                  xy=(0.04, 0.96), xycoords='axes fraction',
                  fontsize=7.5, color='gray', va='top')

    plt.tight_layout()
    save_figure(fig, 'image6_packetloss_uplink')

def make_image7():
    hw_up = parse_handover(f'{RESULTS_TCP}/handover_uplink.csv')
    hw_dn = parse_handover(f'{RESULTS_TCP}/handover_downlink.csv')

    # Gabungkan semua event dari kedua arah
    hw_combined = {k: hw_up.get(k, []) + hw_dn.get(k, [])
                   for k in ('egress', 'ingress', 'full', 'relay', 'all')}

    fig, ax = plt.subplots(figsize=(13, 6))
    fig.suptitle(
        'Image 7 — TCP Congestion Window (CWND): Uplink vs Downlink\n'
        'Jaringan Satelit LEO Starlink | Durasi 180 detik',
        fontsize=11, fontweight='bold', y=1.02
    )

    for filepath, color, label in [
        (f'{RESULTS_TCP}/cwnd_uplink.log',   C_CWND_UP, 'CWND Uplink'),
        (f'{RESULTS_TCP}/cwnd_downlink.log', C_CWND_DN, 'CWND Downlink'),
    ]:
        times, cwnds = parse_cwnd(filepath)
        if times:
            ax.plot(times, cwnds, color=color, linewidth=LW_MAIN,
                    alpha=ALPHA_LINE, label=label)
            if len(times) > 5:
                try:
                    z = np.polyfit(times, cwnds, 3)
                    p = np.poly1d(z)
                    ax.plot(times, p(times), color=color,
                            linewidth=0.8, linestyle=':', alpha=0.45)
                except Exception:
                    pass

    add_handover_markers(ax, hw_combined)
    ax.yaxis.set_major_locator(ticker.MaxNLocator(integer=True))
    style_ax(ax, ylabel='CWND (segmen)',
             title='TCP Congestion Window (CWND) vs Waktu')

    fig.legend(handles=handover_legend_handles(),
               loc='lower center', ncol=4, fontsize=8.5,
               frameon=True, edgecolor='#cccccc',
               bbox_to_anchor=(0.5, -0.10))

    plt.tight_layout()
    save_figure(fig, 'image7_cwnd')

# ══════════════════════════════════════════════════════════════════════════════
#  SCENARIO C — UT1 ↔ UT2 (via Gateway Hairpin)
#  Rute: UT → Satelit → Gateway → Satelit → UT
# ══════════════════════════════════════════════════════════════════════════════

def _hw_u2u_tcp():
    """Gabung handover dari kedua arah TCP Scenario C."""
    a = parse_handover(f'{RESULTS_TCP_U2U}/handover_ut1_to_ut2.csv')
    b = parse_handover(f'{RESULTS_TCP_U2U}/handover_ut2_to_ut1.csv')
    return {k: a.get(k, []) + b.get(k, [])
            for k in ('egress', 'ingress', 'full', 'relay', 'all')}


def make_image8():
    """Throughput TCP — UT1→UT2 vs UT2→UT1."""
    hw = _hw_u2u_tcp()
    fig, ax_l, ax_b = make_fig_2col(
        'Image 8 — Throughput TCP UT1↔UT2 (Antar Pengguna via Hairpin)\n'
        'Rute hairpin: UT → Satelit → Gateway → Satelit → UT'
    )
    fwd_avg = rev_avg = 0.0
    times_all = []
    for label, jf, color, is_fwd in [
        ('TCP UT1→UT2', 'tcp_ut1_to_ut2.json', C_U2U_TCP_FWD, True),
        ('TCP UT2→UT1', 'tcp_ut2_to_ut1.json', C_U2U_TCP_REV, False),
    ]:
        ivs = parse_intervals(load_iperf3(f'{RESULTS_TCP_U2U}/{jf}'), 'TCP')
        if ivs:
            ax_l.plot(ivs['time'], ivs['throughput_mbps'],
                      color=color, linewidth=LW_MAIN, alpha=ALPHA_LINE, label=label)
            avg = float(np.mean(ivs['throughput_mbps']))
            times_all.append(ivs['time'])
            if is_fwd: fwd_avg = avg
            else: rev_avg = avg

    add_handover_markers_u2u(ax_l, hw)
    style_ax(ax_l, ylabel='Throughput (Mbps)',
             title='(a) Throughput TCP vs Waktu', xlim_max=_compute_xlim(times_all))
    add_hw_legend_bottom(fig)

    labels = ['UT1→UT2', 'UT2→UT1']
    bars = ax_b.bar(labels, [fwd_avg, rev_avg],
                    color=[C_U2U_TCP_FWD, C_U2U_TCP_REV], width=0.5,
                    edgecolor='white', linewidth=1.2)
    add_bar_labels(ax_b, bars)
    style_bar_ax(ax_b, 'Rata-rata Throughput (Mbps)',
                 '(b) Rata-rata Throughput TCP', labels)
    plt.tight_layout()
    save_figure(fig, 'image8_throughput_tcp_u2u')


def make_image9():
    """Throughput UDP video call — dua stream paralel."""
    hw = parse_handover(f'{RESULTS_UDP_U2U}/handover_bidir.csv')
    fig, ax_l, ax_b = make_fig_2col(
        'Image 9 — Throughput UDP Video Call UT1↔UT2 (Dua Stream Paralel)\n'
        'Kedua pengguna mengirim stream video bersamaan'
    )
    fwd_avg = rev_avg = 0.0
    times_all = []
    for label, sjf, color, is_fwd in [
        ('UDP UT1→UT2', 'udp_c2s_server.json', C_U2U_UDP_FWD, True),
        ('UDP UT2→UT1', 'udp_s2c_server.json', C_U2U_UDP_REV, False),
    ]:
        # Throughput dari SERVER JSON = data yang benar-benar diterima
        srv = parse_udp_server_intervals(f'{RESULTS_UDP_U2U}/{sjf}')
        if srv and srv.get('throughput_mbps'):
            ax_l.plot(srv['time'], srv['throughput_mbps'],
                      color=color, linewidth=LW_MAIN, alpha=ALPHA_LINE, label=label)
            avg = float(np.mean(srv['throughput_mbps']))
            times_all.append(srv['time'])
            if is_fwd: fwd_avg = avg
            else: rev_avg = avg

    ax_l.axhline(15, color='#bdc3c7', linestyle='--', linewidth=0.9,
                 alpha=0.6, label='Target (15 Mbps)')
    add_handover_markers_u2u(ax_l, hw)
    style_ax(ax_l, ylabel='Throughput (Mbps)',
             title='(a) Throughput UDP vs Waktu', xlim_max=_compute_xlim(times_all))
    add_hw_legend_bottom(fig)

    labels = ['UT1→UT2', 'UT2→UT1']
    bars = ax_b.bar(labels, [fwd_avg, rev_avg],
                    color=[C_U2U_UDP_FWD, C_U2U_UDP_REV], width=0.5,
                    edgecolor='white', linewidth=1.2)
    add_bar_labels(ax_b, bars)
    style_bar_ax(ax_b, 'Rata-rata Throughput (Mbps)',
                 '(b) Rata-rata Throughput UDP', labels)
    plt.tight_layout()
    save_figure(fig, 'image9_throughput_udp_u2u')


def make_image10():
    """Latency RTT UT↔UT — TCP kedua arah + UDP video call."""
    hw_udp = parse_handover(f'{RESULTS_UDP_U2U}/handover_bidir.csv')
    hw = _hw_u2u_tcp()
    hw = {k: hw.get(k, []) + hw_udp.get(k, [])
          for k in ('egress', 'ingress', 'full', 'relay', 'all')}
    fig, ax_l, ax_b = make_fig_2col(
        'Image 10 — Latency (RTT) UT1↔UT2 via Hairpin\n'
        'RTT mengukur pulang-pergi penuh: UT → Sat → GW → Sat → UT'
    )
    series = [
        ('TCP UT1→UT2', f'{RESULTS_TCP_U2U}/ping_ut1_to_ut2.log',
         f'{RESULTS_TCP_U2U}/t_start_ut1_to_ut2.txt', C_U2U_TCP_FWD),
        ('TCP UT2→UT1', f'{RESULTS_TCP_U2U}/ping_ut2_to_ut1.log',
         f'{RESULTS_TCP_U2U}/t_start_ut2_to_ut1.txt', C_U2U_TCP_REV),
        ('UDP Video Call', f'{RESULTS_UDP_U2U}/ping_bidir.log',
         f'{RESULTS_UDP_U2U}/t_start_bidir.txt', C_U2U_UDP_FWD),
    ]
    rows, times_all = [], []
    for label, plog, tstart, color in series:
        t, r = parse_ping(plog, t_start_file=tstart)
        if t:
            ax_l.plot(t, r, color=color, linewidth=0.9, alpha=ALPHA_LINE, label=label)
            rows.append((label, float(np.mean(r)), color)); times_all.append(t)
        else:
            rows.append((label, 0.0, color))

    add_handover_markers_u2u(ax_l, hw)
    style_ax(ax_l, ylabel='RTT (ms)', title='(a) Latency vs Waktu',
             xlim_max=_compute_xlim(times_all))
    add_hw_legend_bottom(fig)

    labels = [r[0].replace('TCP ', 'TCP\n').replace('UDP ', 'UDP\n') for r in rows]
    bars = ax_b.bar(range(len(labels)), [r[1] for r in rows],
                    color=[r[2] for r in rows], width=0.6,
                    edgecolor='white', linewidth=1.2)
    add_bar_labels(ax_b, bars)
    style_bar_ax(ax_b, 'Rata-rata RTT (ms)', '(b) Rata-rata Latency', labels)
    plt.tight_layout()
    save_figure(fig, 'image10_latency_u2u')


def make_image11():
    """Packet loss UT↔UT — TCP (retransmit est.) + UDP (server-side)."""
    hw_udp = parse_handover(f'{RESULTS_UDP_U2U}/handover_bidir.csv')
    hw = _hw_u2u_tcp()
    hw = {k: hw.get(k, []) + hw_udp.get(k, [])
          for k in ('egress', 'ingress', 'full', 'relay', 'all')}
    fig, ax_l, ax_b = make_fig_2col(
        'Image 11 — Packet Loss UT1↔UT2 via Hairpin\n'
        'TCP: estimasi dari retransmit | UDP: loss sejati dari sisi penerima'
    )
    blabels, bvals, bcols, times_all = [], [], [], []

    for jf, color, bl, lbl in [
        ('tcp_ut1_to_ut2.json', C_U2U_TCP_FWD, 'TCP\nUT1→UT2', 'TCP UT1→UT2 (retx %)'),
        ('tcp_ut2_to_ut1.json', C_U2U_TCP_REV, 'TCP\nUT2→UT1', 'TCP UT2→UT1 (retx %)'),
    ]:
        ivs = parse_intervals(load_iperf3(f'{RESULTS_TCP_U2U}/{jf}'), 'TCP')
        if ivs and ivs.get('loss_pct'):
            ax_l.plot(ivs['time'], ivs['loss_pct'], color=color,
                      linewidth=LW_MAIN, alpha=ALPHA_LINE, label=lbl)
            blabels.append(bl); bvals.append(float(np.mean(ivs['loss_pct']))); bcols.append(color)
            times_all.append(ivs['time'])

    for cjf, sjf, color, bl, lbl in [
        ('udp_c2s.json', 'udp_c2s_server.json', C_U2U_UDP_FWD, 'UDP\nUT1→UT2', 'UDP UT1→UT2 (loss %)'),
        ('udp_s2c.json', 'udp_s2c_server.json', C_U2U_UDP_REV, 'UDP\nUT2→UT1', 'UDP UT2→UT1 (loss %)'),
    ]:
        srv = parse_udp_server_intervals(f'{RESULTS_UDP_U2U}/{sjf}')
        if srv and srv.get('loss_pct'):
            ax_l.plot(srv['time'], srv['loss_pct'], color=color,
                      linewidth=LW_MAIN, alpha=ALPHA_LINE, label=lbl)
            times_all.append(srv['time'])
            data = load_iperf3(f'{RESULTS_UDP_U2U}/{cjf}')
            end_loss = float(data['end'].get('sum', {}).get('lost_percent', 0)) if (data and 'end' in data) else 0.0
            val = end_loss if end_loss > 0 else float(np.mean(srv['loss_pct']))
            blabels.append(bl); bvals.append(val); bcols.append(color)

    add_handover_markers_u2u(ax_l, hw)
    style_ax(ax_l, ylabel='Packet Loss (%)', title='(a) Packet Loss vs Waktu',
             xlim_max=_compute_xlim(times_all))
    add_hw_legend_bottom(fig)

    bars = ax_b.bar(range(len(blabels)), bvals, color=bcols, width=0.6,
                    edgecolor='white', linewidth=1.2)
    add_bar_labels(ax_b, bars, fmt='{:.3f}')
    style_bar_ax(ax_b, 'Rata-rata Packet Loss (%)', '(b) Rata-rata Packet Loss', blabels)
    ax_b.annotate('*TCP: estimasi retransmit', xy=(0.04, 0.96),
                  xycoords='axes fraction', fontsize=7.5, color='gray', va='top')
    plt.tight_layout()
    save_figure(fig, 'image11_packetloss_u2u')


def make_image12():
    """TCP CWND UT↔UT — UT1→UT2 vs UT2→UT1."""
    hw = _hw_u2u_tcp()
    fig, ax = plt.subplots(figsize=(13, 6))
    fig.suptitle(
        'Image 12 — TCP Congestion Window (CWND) UT1↔UT2\n'
        'Perilaku CWND saat handover pada rute hairpin antar-pengguna',
        fontsize=11, fontweight='bold', y=1.02
    )
    times_all = []
    for filepath, color, label in [
        (f'{RESULTS_TCP_U2U}/cwnd_ut1_to_ut2.log', C_U2U_TCP_FWD, 'CWND UT1→UT2'),
        (f'{RESULTS_TCP_U2U}/cwnd_ut2_to_ut1.log', C_U2U_TCP_REV, 'CWND UT2→UT1'),
    ]:
        times, cwnds = parse_cwnd(filepath)
        if times:
            ax.plot(times, cwnds, color=color, linewidth=LW_MAIN,
                    alpha=ALPHA_LINE, label=label)
            times_all.append(times)
            if len(times) > 5:
                try:
                    p = np.poly1d(np.polyfit(times, cwnds, 3))
                    ax.plot(times, p(times), color=color,
                            linewidth=0.8, linestyle=':', alpha=0.45)
                except Exception:
                    pass

    add_handover_markers_u2u(ax, hw)
    ax.yaxis.set_major_locator(ticker.MaxNLocator(integer=True))
    style_ax(ax, ylabel='CWND (segmen)',
             title='TCP Congestion Window vs Waktu', xlim_max=_compute_xlim(times_all))
    fig.legend(handles=handover_legend_handles(), loc='lower center', ncol=4,
               fontsize=8.5, frameon=True, edgecolor='#cccccc',
               bbox_to_anchor=(0.5, -0.10))
    plt.tight_layout()
    save_figure(fig, 'image12_cwnd_u2u')


def print_summary_u2u():
    print('\n' + '═' * 62)
    print('  RINGKASAN SCENARIO C — UT1 ↔ UT2 (Hairpin)')
    print('═' * 62)

    for label, jf in [('TCP UT1→UT2', 'tcp_ut1_to_ut2.json'),
                      ('TCP UT2→UT1', 'tcp_ut2_to_ut1.json')]:
        ivs = parse_intervals(load_iperf3(f'{RESULTS_TCP_U2U}/{jf}'), 'TCP')
        print(f'\n  {label}:')
        if ivs and ivs.get('throughput_mbps'):
            t = np.array(ivs['throughput_mbps'])
            print(f'    Throughput rata-rata : {t.mean():.2f} Mbps')
            print(f'    Min / Max            : {t.min():.2f} / {t.max():.2f} Mbps')
            print(f'    Total retransmit     : {sum(ivs["retransmits"])} paket')
        else:
            print('    ⚠ Data tidak tersedia')

    for label, cjf, sjf in [
        ('UDP UT1→UT2', 'udp_c2s.json', 'udp_c2s_server.json'),
        ('UDP UT2→UT1', 'udp_s2c.json', 'udp_s2c_server.json'),
    ]:
        data = load_iperf3(f'{RESULTS_UDP_U2U}/{cjf}')
        srv  = parse_udp_server_intervals(f'{RESULTS_UDP_U2U}/{sjf}')
        print(f'\n  {label}:')
        if srv and srv.get('throughput_mbps'):
            t = np.array(srv['throughput_mbps'])
            print(f'    Throughput rata-rata : {t.mean():.2f} Mbps')
            print(f'    Jitter rata-rata     : {np.mean(srv["jitter_ms"]):.2f} ms')
        if data and 'end' in data:
            end = data['end'].get('sum', {})
            print(f'    Packet loss (total)  : {end.get("lost_percent", 0):.3f}% '
                  f'({end.get("lost_packets", 0)} paket)')

    print('\n  Latency (RTT) UT↔UT:')
    for label, plog, tstart in [
        ('TCP UT1→UT2', f'{RESULTS_TCP_U2U}/ping_ut1_to_ut2.log', f'{RESULTS_TCP_U2U}/t_start_ut1_to_ut2.txt'),
        ('TCP UT2→UT1', f'{RESULTS_TCP_U2U}/ping_ut2_to_ut1.log', f'{RESULTS_TCP_U2U}/t_start_ut2_to_ut1.txt'),
        ('UDP VideoCall', f'{RESULTS_UDP_U2U}/ping_bidir.log', f'{RESULTS_UDP_U2U}/t_start_bidir.txt'),
    ]:
        _, r = parse_ping(plog, t_start_file=tstart)
        if r:
            print(f'    {label:14s}: {np.mean(r):.2f} ms (min {min(r):.2f}, max {max(r):.2f})')

    print('\n  Handover Scenario C:')
    for label, csv in [
        ('TCP C1 (UT1→UT2)', f'{RESULTS_TCP_U2U}/handover_ut1_to_ut2.csv'),
        ('TCP C2 (UT2→UT1)', f'{RESULTS_TCP_U2U}/handover_ut2_to_ut1.csv'),
        ('UDP Video Call',   f'{RESULTS_UDP_U2U}/handover_bidir.csv'),
    ]:
        hw = parse_handover(csv)
        print(f'    {label:18s}: {len(hw["all"])} total '
              f'(full={len(hw["full"])}, ingress={len(hw["ingress"])}, '
              f'egress={len(hw["egress"])}, relay={len(hw["relay"])})')
    print('\n' + '═' * 62)

# ══ Summary ═══════════════════════════════════════════════════════════════════

def print_summary():
    print('\n' + '═' * 62)
    print('  RINGKASAN STATISTIK')
    print('═' * 62)

    for proto in ['TCP', 'UDP']:
        rdir = RESULTS_TCP if proto == 'TCP' else RESULTS_UDP
        for direction in ['uplink', 'downlink']:
            path = f'{rdir}/{proto.lower()}_{direction}.json'
            data = load_iperf3(path)
            ivs  = parse_intervals(data, protocol=proto)
            if not ivs or not ivs.get('throughput_mbps'):
                print(f'\n  {proto} {direction.capitalize()}:')
                print(f'    ⚠ Data tidak tersedia atau corrupt')
                continue
            tput = np.array(ivs['throughput_mbps'])
            print(f'\n  {proto} {direction.capitalize()}:')
            print(f'    Throughput rata-rata : {tput.mean():.2f} Mbps')
            print(f'    Min / Max            : {tput.min():.2f} / {tput.max():.2f} Mbps')
            print(f'    Std deviasi          : {tput.std():.2f} Mbps')
            if proto == 'TCP':
                print(f'    Total retransmit     : {sum(ivs["retransmits"])} paket')
                print(f'    Packet loss (est.)   : {np.mean(ivs["loss_pct"]):.3f}%')
            if proto == 'UDP':
                # Coba baca server JSON untuk per-interval yang akurat
                srv_path = f'{rdir}/{proto.lower()}_{direction}_server.json'
                srv_ivs  = parse_udp_server_intervals(srv_path)
                if srv_ivs and srv_ivs.get('loss_pct'):
                    print(f'    Packet loss (per-iv) : {np.mean(srv_ivs["loss_pct"]):.3f}%')
                    print(f'    Jitter rata-rata     : {np.mean(srv_ivs["jitter_ms"]):.2f} ms')
                else:
                    print(f'    Packet loss (per-iv) : {np.mean(ivs["loss_pct"]):.3f}% (client, mungkin 0)')
                    print(f'    Jitter rata-rata     : {np.mean(ivs["jitter_ms"]):.2f} ms')
                # ── FIX UDP LOSS: Tampilkan juga END SUMMARY dari server ─
                try:
                    end_sum = data.get('end', {}).get('sum', {})
                    end_lost = end_sum.get('lost_packets', 0)
                    end_pct  = end_sum.get('lost_percent', 0)
                    print(f'    Packet loss (total)  : {end_pct:.3f}% ({end_lost} paket)')
                except Exception:
                    pass
                # ─────────────────────────────────────────────────────────

        hw_up = parse_handover(f'{rdir}/handover_uplink.csv')
        hw_dn = parse_handover(f'{rdir}/handover_downlink.csv')
        print(f'\n  Handover ({proto}):')
        print(f'    Uplink   : {len(hw_up["all"])} total '
              f'(egress={len(hw_up["egress"])}, ingress={len(hw_up["ingress"])}, '
              f'full={len(hw_up["full"])}, relay={len(hw_up["relay"])})')
        print(f'    Downlink : {len(hw_dn["all"])} total '
              f'(egress={len(hw_dn["egress"])}, ingress={len(hw_dn["ingress"])}, '
              f'full={len(hw_dn["full"])}, relay={len(hw_dn["relay"])})')

    print('\n' + '═' * 62)

# ══ Main ══════════════════════════════════════════════════════════════════════

def _list_runs(base='results'):
    """Daftar folder run-id valid di results/ (punya subfolder tcp/), terurut nama."""
    if not os.path.isdir(base):
        return []
    runs = [d for d in os.listdir(base)
            if os.path.isdir(os.path.join(base, d, 'tcp'))]
    return sorted(runs)


def _resolve_run_dir(run_id, base='results'):
    """Tentukan folder sumber data. → (run_dir, run_id_label).

    --run-id X  → results/X (error keras jika tak ada, tampilkan yang tersedia).
    default     → run TERBARU (nama timestamp terurut naik → ambil terakhir).
    legacy      → jika tak ada folder run-id tapi results/tcp ada, pakai flat.
    """
    if run_id:
        d = os.path.join(base, run_id)
        if not os.path.isdir(d):
            avail = _list_runs(base)
            print(f"[ERROR] run-id '{run_id}' tidak ada di {base}/.", file=sys.stderr)
            if avail:
                print("        Run tersedia: " + ", ".join(avail), file=sys.stderr)
            sys.exit(1)
        return d, run_id
    runs = _list_runs(base)
    if runs:
        return os.path.join(base, runs[-1]), runs[-1]
    if os.path.isdir(os.path.join(base, 'tcp')):
        print("[WARN] Tak ada folder run-id; pakai layout lama results/ (flat).")
        return base, None
    print(f"[ERROR] Tak ada data hasil di {base}/. Jalankan test_runner dulu.",
          file=sys.stderr)
    sys.exit(1)


def main():
    global RESULTS_TCP, RESULTS_UDP, RESULTS_TCP_U2U, RESULTS_UDP_U2U, OUTPUT_DIR

    ap = argparse.ArgumentParser(
        description='Visualizer hasil test_runner — per run-id (§ results-run-id).')
    ap.add_argument('--run-id', default=None,
                    help='Folder run yang divisualisasi (results/<run-id>/). '
                         'Default: run terbaru.')
    ap.add_argument('--list', action='store_true',
                    help='Tampilkan daftar run-id tersedia lalu keluar.')
    args = ap.parse_args()

    if args.list:
        runs = _list_runs()
        print('Run tersedia di results/:')
        for r in runs:
            print(f'  {r}')
        if not runs:
            print('  (belum ada — jalankan test_runner dulu)')
        return

    # Arahkan SEMUA path baca & tulis ke folder run terpilih.
    run_dir, run_id = _resolve_run_dir(args.run_id)
    RESULTS_TCP     = f'{run_dir}/tcp'
    RESULTS_UDP     = f'{run_dir}/udp'
    RESULTS_TCP_U2U = f'{run_dir}/tcp_u2u'
    RESULTS_UDP_U2U = f'{run_dir}/udp_u2u'
    OUTPUT_DIR      = f'{run_dir}/images'

    print(f'Visualisasi run: {run_id or "(legacy flat results/)"}')
    print(f'  Sumber data    : {run_dir}/')
    print(f'  Output PNG/PDF → {OUTPUT_DIR}/\n')
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    make_image5()
    make_image6()
    make_image7()

    # ── Scenario C: UT1 ↔ UT2 ────────────────────────────────────
    make_image8()
    make_image9()
    make_image10()
    make_image11()
    make_image12()

    print(f'\nSemua gambar tersimpan di {OUTPUT_DIR}/')
    print_summary()
    print_summary_u2u()


if __name__ == '__main__':
    main()