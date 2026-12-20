#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""profil_batas.py - profil loss dan delay di sekitar batas slot, per WAKTU KIRIM probe.

Masukan salah satu:
  keluaran `ping -D -i 0.013 <tujuan>` (boleh beberapa berkas), atau
  --rtts <sesi>.rtts.gz (ekspor jalur Jadwal, hanya dibaca).

  python3 tools/profil_batas.py ping_emulator.txt
  python3 tools/profil_batas.py --rtts a.rtts.gz --rtts b.rtts.gz --sampel-keluar data/rtt_slot_sample.json

Keluaran: tabel per bin 10 ms, perbandingan dengan hasil ukur dish V4 (ACUAN),
dan lulus/tidak untuk kriteria uji terima. Tanpa pustaka di luar standar.
"""

import argparse
import gzip
import json
import math
import os
import re
import statistics
import struct
import sys

# awal bin (ms) -> (loss %, median kelebihan RTT ms); dish V4 p01-p04, 1.919 batas.
ACUAN = {-60: (1.1, 0.1), -50: (2.3, -0.1), -40: (12.3, -0.3), -30: (53.0, 3.6),
         -20: (5.0, 49.3), -10: (0.6, 39.9), 0: (0.2, 30.1), 10: (0.2, 20.1),
         20: (0.2, 10.8), 30: (0.5, 2.5), 40: (0.6, 0.7), 50: (0.9, 1.3)}
BIN_RAMP = (-20, -10, 0, 10, 20)
BIN_LOSS = (-40, -30, -20, -10, 0, 10, 20, 30)
POLA_PING = re.compile(r'^\[(\d+\.\d+)\].*icmp_seq=(\d+)\b.*\btime=([\d.]+) ms(.*)$')


def baca_ping(path):
    """Kembalikan (waktu_kirim[], rtt_ms[] dengan None = hilang, jumlah_tertukar)."""
    terima, tertukar, putaran, terakhir, tertinggi = {}, 0, 0, None, -1
    with open(path, errors='replace') as fh:
        for baris in fh:
            m = POLA_PING.match(baris)
            if not m or 'DUP' in m.group(4):
                continue
            ts, seq, rtt = float(m.group(1)), int(m.group(2)), float(m.group(3))
            if terakhir is not None and seq - terakhir < -32768:
                putaran += 65536
            elif terakhir is not None and seq - terakhir > 32768:
                putaran -= 65536
            terakhir = seq
            s = seq + putaran
            tertukar += s < tertinggi
            tertinggi = max(tertinggi, s)
            terima[s] = (ts - rtt / 1000.0, rtt)
    if not terima:
        return [], [], 0
    urut = sorted(terima)
    kirim, rtt = [], []
    for a, b in zip(urut, urut[1:] + [None]):
        kirim.append(terima[a][0])
        rtt.append(terima[a][1])
        if b is not None and b - a > 1:          # probe hilang: waktu diinterpolasi
            for k in range(1, b - a):
                kirim.append(terima[a][0] + (terima[b][0] - terima[a][0]) * k / (b - a))
                rtt.append(None)
    return kirim, rtt, tertukar


def baca_rtts(path):
    with gzip.open(path) as fh:
        buf = fh.read()
    assert buf[:4] == b'RTTS', f'{path}: bukan berkas RTTS'
    jl = struct.unpack('<I', buf[8:12])[0]
    meta = json.loads(buf[12:12 + jl])
    n, o = meta['n'], 12 + jl
    dt = struct.unpack_from(f'<{n}I', buf, o)
    r = struct.unpack_from(f'<{n}H', buf, o + 4 * n)
    flag = buf[o + 6 * n:o + 7 * n]
    kirim, rtt, t = [], [], meta['t0_us']
    for i in range(n):
        t += 100 * dt[i]
        hilang = flag[i] & 1
        rtt.append(None if hilang else r[i] / 10.0)
        kirim.append(None if hilang else t / 1e6 - r[i] / 20000.0)
    ada = [i for i in range(n) if kirim[i] is not None]
    for a, b in zip(ada, ada[1:]):
        for k in range(a + 1, b):
            kirim[k] = kirim[a] + (kirim[b] - kirim[a]) * (k - a) / (b - a)
    pertama, akhir = ada[0], ada[-1]
    return kirim[pertama:akhir + 1], rtt[pertama:akhir + 1], 0


def profil(rekaman, periode=15.0, fase=12.0, jauh_s=1.0):
    """rekaman = daftar (kirim, rtt). Kembalikan (bins, jumlah_batas).

    RTT dasar tiap batas = median probe yang jauh dari batas (kedua sisi)."""
    bins = {lo: {'n': 0, 'hilang': 0, 'lebih': []} for lo in range(-150, 150, 10)}
    jumlah = 0
    for kirim, rtt in rekaman:
        slot = {}
        for t, r in zip(kirim, rtt):
            k = math.floor((t - fase + periode / 2) / periode)
            slot.setdefault(k, []).append(((t - fase - k * periode) * 1000.0, r))
        for isi in slot.values():
            jauh = [r for rel, r in isi if r is not None and abs(rel) > jauh_s * 1000.0]
            if len(jauh) < 5:
                continue
            dasar = statistics.median(jauh)
            if not any(-60 <= rel < 60 for rel, _ in isi):
                continue
            jumlah += 1
            for rel, r in isi:
                lo = int(math.floor(rel / 10.0)) * 10
                if lo not in bins:
                    continue
                b = bins[lo]
                b['n'] += 1
                if r is None:
                    b['hilang'] += 1
                else:
                    b['lebih'].append(r - dasar)
    return bins, jumlah


def level_slot(rekaman, periode=15.0, fase=12.0, tepi_s=1.0):
    """Median RTT tiap slot (dari batas ke batas), tanpa `tepi_s` di kedua ujung."""
    hasil = []
    for kirim, rtt in rekaman:
        slot = {}
        for t, r in zip(kirim, rtt):
            k = math.floor((t - fase) / periode)
            if r is not None and tepi_s <= t - fase - k * periode < periode - tepi_s:
                slot.setdefault(k, []).append(r)
        penuh = (periode - 2 * tepi_s) * 0.5 * len(kirim) / max(kirim[-1] - kirim[0], 1.0)
        hasil += [statistics.median(v) for _, v in sorted(slot.items()) if len(v) >= penuh]
    return hasil


def ringkas(bins, lo):
    b = bins[lo]
    if not b['n']:
        return None
    lebih = b['lebih']
    return {'loss': 100.0 * b['hilang'] / b['n'],
            'p50': statistics.median(lebih) if lebih else float('nan'),
            'p10ms': 100.0 * sum(x > 10 for x in lebih) / len(lebih) if lebih else float('nan')}


def nilai(bins, tertukar):
    """Kriteria uji terima. Kembalikan daftar (nama, lulus, keterangan)."""
    selisih = [abs(ringkas(bins, lo)['p50'] - ACUAN[lo][1]) for lo in BIN_RAMP if ringkas(bins, lo)]
    loss_ms = sum(ringkas(bins, lo)['loss'] * 0.1 for lo in BIN_LOSS if ringkas(bins, lo))
    terburuk = max(selisih) if len(selisih) == len(BIN_RAMP) else float('nan')
    return [('ramp delay (bin -20..+20 ms)', terburuk <= 5.0,
             f'selisih terbesar {terburuk:.1f} ms (batas 5)'),
            ('loss per batas', 5.0 <= loss_ms <= 9.0,
             f'setara {loss_ms:.1f} ms pengiriman (batas 5-9)'),
            ('urutan paket', tertukar == 0, f'{tertukar} balasan tertukar')]


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('ping', nargs='*', help='keluaran ping -D')
    p.add_argument('--rtts', action='append', default=[])
    p.add_argument('--periode', type=float, default=15.0)
    p.add_argument('--fase', type=float, default=12.0)
    p.add_argument('--jauh-s', type=float, default=1.0,
                   help='probe sejauh ini dari batas dipakai sebagai RTT dasar slot')
    p.add_argument('--sampel-keluar', help='tulis median RTT per slot ke JSON')
    a = p.parse_args()
    if not a.ping and not a.rtts:
        p.error('beri berkas ping atau --rtts')

    rekaman, tertukar = [], 0
    for path, baca in [(x, baca_ping) for x in a.ping] + [(x, baca_rtts) for x in a.rtts]:
        kirim, rtt, t = baca(path)
        if not kirim:
            sys.exit(f'{path}: tidak ada balasan ping ber-timestamp (pakai ping -D)')
        rekaman.append((kirim, rtt))
        tertukar += t

    bins, jumlah = profil(rekaman, a.periode, a.fase, a.jauh_s)
    if not jumlah:
        sys.exit('tidak ada batas yang bisa dinilai (rekaman terlalu pendek?)')
    print(f'batas dinilai: {jumlah}')
    print('ms_kirim  probe  loss%  kelebihan_RTT_p50  >10ms%  | acuan loss%  acuan p50')
    for lo in range(-60, 60, 10):
        r = ringkas(bins, lo)
        if r:
            print(f"{lo:5d} {bins[lo]['n']:8d} {r['loss']:6.1f} {r['p50']:14.1f} "
                  f"{r['p10ms']:10.1f}  | {ACUAN[lo][0]:8.1f} {ACUAN[lo][1]:11.1f}")
    for nama, lulus, ket in nilai(bins, tertukar):
        print(f"{'LULUS ' if lulus else 'TIDAK '} {nama}: {ket}")

    if a.sampel_keluar:
        median_slot = level_slot(rekaman, a.periode, a.fase, a.jauh_s)
        os.makedirs(os.path.dirname(a.sampel_keluar) or '.', exist_ok=True)
        with open(a.sampel_keluar, 'w') as fh:
            json.dump({'sumber': [os.path.basename(x) for x in a.ping + a.rtts],
                       'rtt_ms': [round(x, 2) for x in median_slot]}, fh)
        q = statistics.quantiles(median_slot, n=100)
        print(f'sampel {len(median_slot)} slot ditulis ke {a.sampel_keluar} (p1 {q[0]:.1f}, '
              f'p5 {q[4]:.1f}, p25 {q[24]:.1f}, p50 {q[49]:.1f}, p75 {q[74]:.1f}, '
              f'p95 {q[94]:.1f}, p99 {q[98]:.1f})')


if __name__ == '__main__':
    main()
