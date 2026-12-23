#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jadwal15.py - gangguan slot 15 detik pada link user terminal (sim/jadwal-15s).

Meniru pola yang diukur di dish V4 Makassar (sesi p01-p04, ICMP ke PoP):
di sekitar detik 12/27/42/57 link MENAHAN paket ~60 ms lalu melepasnya
sekaligus, dengan loss singkat (~7 ms) di awal penahanan. Selain itu level
RTT berganti tiap slot.

Proses ini terpisah dari controller dan hanya menyentuh interface antena yang
menghadap host (default s41-eth1 untuk UT1 dan s43-eth1 untuk UT2), yang tidak
dipakai controller:
  downlink = egress interface itu        (netem)
  uplink   = ingress interface itu       (dialihkan ke IFB, lalu netem)

Netem SELALU diberi `rate`: tanpa itu paket tertukar saat delay diturunkan.

Pakai (setelah topo.py jalan, di terminal sendiri, Ctrl-C untuk berhenti):
  sudo python3 jadwal15.py                    # tahan arah uplink
  sudo python3 jadwal15.py --arah downlink    # tahan arah downlink
Waktu onset/lepas dinyatakan terhadap waktu KIRIM probe (cara data diukur).
Untuk downlink jendelanya digeser --geser-downlink-ms (kira-kira satu RTT),
karena balasan baru sampai di dish satu RTT sesudah dikirim.
  sudo python3 jadwal15.py --bersihkan        # buang sisa qdisc/IFB saja
Jalankan controller dengan --no-handover-loss agar loss 6% buatan lama mati.

Yang BELUM diketahui dari data: arah yang tertahan (ping tidak bisa
membedakannya) dan apakah trafik data hilang sebanyak probe ICMP.
"""

import argparse
import collections
import json
import math
import os
import random
import signal
import socket
import subprocess
import sys
import threading
import time

import constellation as C

RATE = '1000mbit'      # jauh di atas link satelit, jadi bukan bottleneck
LIMIT = 10000          # paket; cukup untuk menampung antrean selama stall
IFB_PREFIX = 'jdw-'

# Kuantil median RTT per slot (ms) dari 1.920 slot p01-p04, dipakai bila berkas
# sampel tidak ada. Ujungnya p1 dan p99. Berkas sampel dibuat oleh
# tools/profil_batas.py --sampel-keluar.
KUANTIL_RTT = ((0.0, 16.4), (0.05, 20.4), (0.25, 21.7), (0.50, 25.5),
               (0.75, 28.3), (0.95, 32.4), (1.0, 45.1))


# ── Logika murni (diuji tanpa root) ──────────────────────────────────────────

def batas_berikut(sekarang, periode=15.0, fase=12.0):
    """Detik epoch batas slot pertama sesudah `sekarang` (default :12/:27/:42/:57)."""
    return (math.floor((sekarang - fase) / periode) + 1) * periode + fase


def rencana_batas(rng, onset_ms, lepas_ms, jitter_ms, drop_ms, step_ms):
    """Langkah untuk satu batas: daftar (offset_ms, tambahan_delay_ms, loss_pct).

    offset relatif terhadap batas. Antara onset dan lepas, tambahan delay turun
    seiring waktu sehingga semua paket yang masuk keluar bersamaan di `lepas`.
    """
    onset = onset_ms + rng.gauss(0.0, jitter_ms)
    lepas = lepas_ms + rng.gauss(0.0, jitter_ms)
    tahan = max(lepas - onset, drop_ms + step_ms)
    langkah = [(onset, tahan, 100.0 if drop_ms > 0 else 0.0)]
    x = drop_ms if drop_ms > 0 else step_ms
    while x < tahan:
        langkah.append((onset + x, tahan - x, 0.0))
        x += step_ms
    langkah.append((onset + tahan, 0.0, 0.0))
    return langkah


class SampelSlot:
    """Level RTT per slot: dari berkas sampel, atau dari KUANTIL_RTT."""

    def __init__(self, rng, sampel=None):
        self.rng = rng
        self.sampel = list(sampel) if sampel else None

    def ambil(self):
        if self.sampel:
            return self.rng.choice(self.sampel)
        u = self.rng.random()
        for (p0, v0), (p1, v1) in zip(KUANTIL_RTT, KUANTIL_RTT[1:]):
            if u <= p1:
                return v0 + (v1 - v0) * (u - p0) / (p1 - p0)
        return KUANTIL_RTT[-1][1]


def baris_netem(dev, delay_ms, loss_pct=0.0, aksi='change'):
    baris = (f'qdisc {aksi} dev {dev} root handle 1: netem '
             f'delay {max(0, int(round(delay_ms * 1000)))}us rate {RATE} limit {LIMIT}')
    if loss_pct > 0:
        baris += f' loss {loss_pct:g}%'
    return baris


def nama_ifb(iface):
    return (IFB_PREFIX + iface)[:15]


# ── Pemasangan (butuh root) ──────────────────────────────────────────────────

def _jalankan(*argv, boleh_gagal=False):
    r = subprocess.run(argv, capture_output=True, text=True)
    if r.returncode != 0 and not boleh_gagal:
        raise RuntimeError(f"{' '.join(argv)}: {r.stderr.strip()}")
    return r.stdout


def _ada(dev):
    return os.path.exists(f'/sys/class/net/{dev}') or \
        subprocess.run(['ip', 'link', 'show', 'dev', dev],
                       capture_output=True).returncode == 0


def bersihkan(iface):
    """Buang qdisc dan IFB buatan skrip ini. Hanya bila IFB-nya ada (tanda milik kita)."""
    ifb = nama_ifb(iface)
    if not _ada(ifb):
        return False
    if _ada(iface):
        _jalankan('tc', 'qdisc', 'del', 'dev', iface, 'root', boleh_gagal=True)
        _jalankan('tc', 'qdisc', 'del', 'dev', iface, 'ingress', boleh_gagal=True)
    _jalankan('ip', 'link', 'del', ifb, boleh_gagal=True)
    return True


def pasang(iface):
    """Siapkan netem egress (downlink) dan IFB + netem (uplink) pada `iface`."""
    if not _ada(iface):
        raise RuntimeError(f'interface {iface} tidak ada (topo.py sudah jalan?)')
    bersihkan(iface)                       # sisa dari run yang terputus
    lama = _jalankan('tc', 'qdisc', 'show', 'dev', iface)
    for jenis in ('netem', 'htb', 'tbf', 'hfsc', 'ingress', 'clsact'):
        if f'qdisc {jenis} ' in lama:
            raise RuntimeError(f'{iface} sudah punya qdisc {jenis} milik pihak lain; '
                               'tidak saya timpa')
    ifb = nama_ifb(iface)
    _jalankan('ip', 'link', 'add', ifb, 'type', 'ifb')
    try:
        _jalankan('ip', 'link', 'set', ifb, 'up')
        _jalankan('tc', *baris_netem(ifb, 0, aksi='add').split())
        _jalankan('tc', *baris_netem(iface, 0, aksi='add').split())
        _jalankan('tc', 'qdisc', 'add', 'dev', iface, 'handle', 'ffff:', 'ingress')
        _jalankan('tc', 'filter', 'add', 'dev', iface, 'parent', 'ffff:',
                  'protocol', 'all', 'matchall',
                  'action', 'mirred', 'egress', 'redirect', 'dev', ifb)
    except Exception:
        bersihkan(iface)
        raise


class TcBatch:
    """Satu proses `tc -force -batch -` yang hidup terus; latensi per perintah kecil."""

    def __init__(self):
        self.p = subprocess.Popen(['tc', '-force', '-batch', '-'],
                                  stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.galat = collections.deque(maxlen=20)
        self.n_galat = 0
        threading.Thread(target=self._baca_galat, daemon=True).start()

    def _baca_galat(self):
        for baris in self.p.stderr:
            self.n_galat += 1
            self.galat.append(baris.strip())

    def kirim(self, baris):
        self.p.stdin.write('\n'.join(baris) + '\n')
        self.p.stdin.flush()

    def tutup(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=5)
        except Exception:
            self.p.kill()


def tidur_sampai(t):
    while True:
        sisa = t - time.time()
        if sisa <= 0:
            return
        time.sleep(sisa - 0.002 if sisa > 0.003 else 0.0002)


def jalankan(a, ifaces, sampel, log):
    rng = random.Random(a.seed)
    level = SampelSlot(random.Random(a.seed + 1), sampel)
    for iface in ifaces:
        pasang(iface)
    tc = TcBatch()
    mulai = time.time()
    n = 0
    try:
        while True:
            batas = batas_berikut(time.time() + 0.1, a.periode, a.fase)
            if a.durasi and batas - mulai > a.durasi:
                break
            geser = a.geser_downlink_ms if a.arah == 'downlink' else 0.0
            langkah = rencana_batas(rng, a.onset_ms + geser, a.lepas_ms + geser,
                                    a.jitter_ms, a.drop_ms, a.step_ms)
            kena = rng.random() < a.peluang
            slot, dasar = {}, {}
            for iface in ifaces:
                slot[iface] = level.ambil()
                # selisih level slot terhadap RTT emulator, dibagi dua arah
                dasar[iface] = 0.0 if a.tanpa_level else \
                    max(0.0, slot[iface] - a.rtt_ref_ms) / 2.0
            arah = {i: (nama_ifb(i), i) if a.arah == 'uplink' else (i, nama_ifb(i))
                    for i in ifaces}          # (dev ditahan, dev lawan arah)

            if not kena:
                tidur_sampai(batas)
                tc.kirim([baris_netem(d, dasar[i]) for i in ifaces for d in arah[i]])
                telat = 0.0
            else:
                telat = None
                for k, (offset, tambah, loss) in enumerate(langkah):
                    tidur_sampai(batas + offset / 1000.0)
                    baris = [baris_netem(arah[i][0], dasar[i] + tambah, loss) for i in ifaces]
                    if k == 0:
                        # level slot baru berlaku sejak awal penahanan
                        baris += [baris_netem(arah[i][1], dasar[i]) for i in ifaces]
                        telat = (time.time() - batas) * 1000.0 - offset
                    tc.kirim(baris)
            n += 1
            catatan = {'batas': batas, 'kena': kena, 'arah': a.arah,
                       'onset_ms': round(langkah[0][0], 2),
                       'lepas_ms': round(langkah[-1][0], 2),
                       'telat_kirim_ms': round(telat, 2),
                       'rtt_slot_ms': {i: round(slot[i], 2) for i in ifaces},
                       'delay_dasar_ms': {i: round(dasar[i], 2) for i in ifaces},
                       'galat_tc': tc.n_galat}
            log.write(json.dumps(catatan) + '\n')
            log.flush()
            if n <= 3 or n % 20 == 0:
                print(f"[jadwal15] batas ke-{n}: onset {catatan['onset_ms']:+.1f} ms, "
                      f"lepas {catatan['lepas_ms']:+.1f} ms, telat kirim {telat:.2f} ms, "
                      f"galat tc {tc.n_galat}", flush=True)
            if tc.p.poll() is not None or not all(_ada(i) for i in ifaces):
                print('[jadwal15] tc berhenti atau interface hilang; keluar.', flush=True)
                break
    finally:
        tc.tutup()
        for iface in ifaces:
            bersihkan(iface)
        for baris in tc.galat:
            print(f'[jadwal15] tc: {baris}', file=sys.stderr)
        print(f'[jadwal15] selesai: {n} batas, {tc.n_galat} galat tc, qdisc dan IFB dibersihkan.')


def baca_argumen(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--iface', action='append',
                   help='interface antena yang menghadap host (boleh diulang; default semua dish)')
    p.add_argument('--arah', choices=('uplink', 'downlink'), default='uplink')
    p.add_argument('--onset-ms', type=float, default=-30.0, help='awal penahanan terhadap batas')
    p.add_argument('--lepas-ms', type=float, default=32.0, help='antrean dilepas, terhadap batas')
    p.add_argument('--geser-downlink-ms', type=float, default=25.0,
                   help='tambahan untuk onset dan lepas bila --arah downlink')
    p.add_argument('--jitter-ms', type=float, default=4.0, help='simpangan baku onset dan lepas')
    p.add_argument('--drop-ms', type=float, default=7.0, help='loss 100%% di awal penahanan')
    p.add_argument('--step-ms', type=float, default=5.0)
    p.add_argument('--peluang', type=float, default=1.0, help='peluang satu batas terganggu')
    p.add_argument('--rtt-ref-ms', type=float, default=7.0 + 2.0 * C.POP_DELAY_MS,
                   help='RTT khas emulator tanpa skrip ini; level slot = sampel dikurangi ini. '
                        'Default sudah termasuk fiber PoP; pakai 7 bila topo.py --pop-delay-ms 0')
    p.add_argument('--tanpa-level', action='store_true', help='jangan ubah level RTT per slot')
    p.add_argument('--sampel', default='data/rtt_slot_sample.json')
    p.add_argument('--periode', type=float, default=15.0)
    p.add_argument('--fase', type=float, default=12.0)
    p.add_argument('--durasi', type=float, default=0.0, help='detik; 0 = sampai Ctrl-C')
    p.add_argument('--seed', type=int, default=1)
    p.add_argument('--log', default=None)
    p.add_argument('--bersihkan', action='store_true')
    p.add_argument('--tiga-dish', action='store_true',
                   help='mode tiga dish: default juga mengganggu antena Dish3')
    return p.parse_args(argv)


def main():
    a = baca_argumen()
    if a.tiga_dish:
        C.aktifkan_tiga_dish()
    antena = [C.ut1_dpid(), C.ut2_dpid()] + ([C.ut3_dpid()] if C.TIGA_DISH else [])
    ifaces = a.iface or [f's{d}-eth1' for d in antena]
    if os.geteuid() != 0:
        sys.exit('jadwal15.py butuh root: sudo python3 jadwal15.py')
    if a.bersihkan:
        for iface in ifaces:
            print(f"{iface}: {'dibersihkan' if bersihkan(iface) else 'tidak ada sisa'}")
        return
    sampel = None
    if os.path.exists(a.sampel):
        with open(a.sampel) as fh:
            sampel = json.load(fh)['rtt_ms']
    kunci = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        kunci.bind('\0jadwal15')           # hilang sendiri saat proses mati
    except OSError:
        sys.exit('jadwal15.py lain masih jalan; hentikan dulu')
    nama_log = a.log or time.strftime('logs/jadwal15_%Y%m%d-%H%M%S.jsonl')
    os.makedirs(os.path.dirname(nama_log) or '.', exist_ok=True)

    def berhenti(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGINT, berhenti)        # juga bila dijalankan dengan `&`
    signal.signal(signal.SIGTERM, berhenti)
    signal.signal(signal.SIGHUP, berhenti)       # terminal ditutup

    geser = a.geser_downlink_ms if a.arah == 'downlink' else 0.0
    print(f"[jadwal15] {', '.join(ifaces)} | arah {a.arah} | stall {a.onset_ms + geser:+.0f}.."
          f"{a.lepas_ms + geser:+.0f} ms, drop {a.drop_ms:.0f} ms | level slot: "
          f"{'mati' if a.tanpa_level else (a.sampel if sampel else 'kuantil bawaan')}")
    print(f'[jadwal15] log: {nama_log} (Ctrl-C untuk berhenti)', flush=True)
    with open(nama_log, 'w') as log:
        log.write(json.dumps({'argumen': vars(a), 'ifaces': ifaces,
                              'n_sampel': len(sampel) if sampel else 0}) + '\n')
        try:
            jalankan(a, ifaces, sampel, log)
        except KeyboardInterrupt:
            pass
        except RuntimeError as e:
            sys.exit(f'[jadwal15] GAGAL: {e}')


if __name__ == '__main__':
    main()
