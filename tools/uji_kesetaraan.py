#!/usr/bin/env python3
"""Uji kesetaraan controller Ryu dan OS-Ken di Mininet, dengan trace yang sama.

    sudo python3 tools/uji_kesetaraan.py --trace /path/ke/uji40.jsonl
    (tanpa sudo: bash tools/ruang_isolasi.sh python3 tools/uji_kesetaraan.py ...)

Empat run bergantian (ryu, osken, ryu, osken), masing-masing:
  1. Bertahap: suntik satu tick, tunggu controller selesai, rekam isi flow table.
     Di tengahnya satu port dan satu koneksi switch dimatikan lalu dipulihkan.
  2. Waktu nyata: satu tick per detik sambil ping dari dish1 dan dish2 ke pop.
Hasil: apakah flow identik, dan apakah selisih RTT/loss Ryu-OSKen lebih besar
daripada selisih Ryu-Ryu. Loss acak netem dimatikan (--noise-free) supaya paket
hilang yang tersisa berasal dari perpindahan rute.

Berkas mesh, sesi, dan state ditulis di folder repo ini: jangan jalankan bersama
simulator lain. Tanpa opsi --keluar, hasil masuk ke results/kesetaraan_<waktu>/.
"""
import argparse
import json
import os
import re
import signal
import statistics as st
import subprocess as sp
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import constellation as C

PORT = 6653
GANGGUAN = {8: ('port', 'down'), 11: ('port', 'up'),
            14: ('switch', False), 17: ('switch', True)}


def tulis_json(nama, isi):
    with open(nama + '.tmp', 'w') as f:
        json.dump(isi, f)
    os.replace(nama + '.tmp', nama)


def baca_state():
    try:
        with open('controller_state.json') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def flows(dpids):
    """Semua flow IPv4/ARP di semua switch, tanpa statistik."""
    procs = [(d, sp.Popen(['ovs-ofctl', '-O', 'OpenFlow13', 'dump-flows', f's{d}',
                           '--no-stats'], stdout=sp.PIPE, text=True)) for d in dpids]
    hasil = []
    for d, p in procs:
        for baris in p.communicate()[0].splitlines():
            if 'actions=' in baris and re.search(r'\b(ip|arp)\b', baris):
                hasil.append(f's{d} {baris.strip()}')
    return sorted(hasil)


def baca_ping(teks):
    """Keluaran `ping -D` -> {seq: (waktu terima, rtt ms)}."""
    return {int(m[2]): (float(m[1]), float(m[3])) for m in re.finditer(
        r'\[([\d.]+)\].*icmp_seq=(\d+).*time=([\d.]+)', teks)}


def satu_run(nama, framework, trace, opsi, folder):
    from mininet.net import Mininet
    from mininet.node import OVSSwitch, RemoteController
    from topo import StarlinkTopo

    for f in ('controller_state.json', 'mesh_ephemeris_dynamic.json'):
        if os.path.exists(f):
            os.remove(f)
    sesi = time.time()
    tulis_json('radar_session.json', {'session_id': sesi})

    def suntik(i):
        tulis_json('mesh_ephemeris_dynamic.json',
                   {**trace[i], 'tick': i, 'session_id': sesi})

    def tunggu(i, batas=20):
        akhir = time.time() + batas
        while time.time() < akhir:
            s = baca_state()
            if s.get('mesh_tick') == i and s.get('mesh_session_id') == sesi:
                return s
            time.sleep(0.05)
        raise RuntimeError(f'{nama}: controller tidak menyelesaikan tick {i} '
                           f'dalam {batas} s, lihat {folder}/{nama}.log')

    perintah = ['bash', 'run_controller.sh', '--noise-free'] + opsi.controller
    if framework == 'osken':
        perintah.append('--osken')
    log = open(f'{folder}/{nama}.log', 'w')
    ctl = net = None
    rekam = []
    try:
        suntik(0)
        ctl = sp.Popen(perintah, stdout=log, stderr=sp.STDOUT, start_new_session=True)
        net = Mininet(topo=StarlinkTopo(), autoSetMacs=True,
                      switch=lambda n, **k: OVSSwitch(n, **{**k, **opsi.switch}),
                      controller=lambda n: RemoteController(n, ip='127.0.0.1', port=PORT))
        net.start()
        dpids = list(C.sat_nums()) + list(C.antenna_dpids())
        akhir = time.time() + 60
        while len(baca_state().get('active_nodes', [])) < C.N_SAT:
            if time.time() > akhir:
                raise RuntimeError(f'{nama}: switch tidak semua tersambung, '
                                   f'lihat {folder}/{nama}.log')
            # Sesi baru memaksa controller menghitung ulang tick yang sama.
            sesi = time.time()
            tulis_json('radar_session.json', {'session_id': sesi})
            suntik(0)
            time.sleep(1)
        time.sleep(3)

        # ── 1. Bertahap ──
        for i in range(1, opsi.bertahap + 1):
            aksi = GANGGUAN.get(i)
            if aksi and aksi[0] == 'port':
                sp.run(['ovs-ofctl', '-O', 'OpenFlow13', 'mod-port', 's5', '2',
                        aksi[1]], check=True)
            elif aksi and aksi[1]:
                sp.run(['ovs-vsctl', 'set-controller', 's7',
                        f'tcp:127.0.0.1:{PORT}'], check=True)
            elif aksi:
                sp.run(['ovs-vsctl', 'del-controller', 's7'], check=True)
            if aksi:
                time.sleep(2)
            suntik(i)
            tunggu(i)
            time.sleep(1.0)
            s = baca_state()
            rekam.append({'tick': i, 'flows': flows(dpids), 'rute': [
                s.get('active_route'), s.get('active_route_ut2'), s.get('egress')],
                'isl': sorted(sorted(e) for e in s.get('active_isl_edges', []))})
        print(f'  {nama}: {len(rekam)} tick bertahap selesai', flush=True)

        # ── 2. Waktu nyata ──
        detik = opsi.nyata
        tujuan = net.get('pop').IP()
        jeda = 0.05
        # Ke berkas, bukan pipe: pipe 64 KB penuh membuat ping macet.
        keluaran = {h: f'{folder}/{nama}_ping_{h}.txt' for h in ('dish1', 'dish2')}
        pings = {}
        for h, berkas in keluaran.items():
            with open(berkas, 'w') as f:
                pings[h] = net.get(h).popen(
                    ['ping', '-D', '-i', str(jeda), '-c', str(int(detik / jeda)),
                     '-W', '2', tujuan], stdout=f, stderr=sp.STDOUT)
        mulai = time.time()
        for n in range(detik):
            time.sleep(max(0, mulai + n - time.time()))
            suntik(opsi.bertahap + 1 + n)
        ping = {}
        for h, p in pings.items():
            p.wait(timeout=30)
            with open(keluaran[h]) as f:
                sampel = baca_ping(f.read())
            ping[h] = {'mulai': mulai, 'jeda': jeda, 'kirim': int(detik / jeda),
                       'rtt': {s: v[1] for s, v in sampel.items()},
                       'kirim_pada': {s: v[0] - v[1] / 1000 for s, v in sampel.items()}}
        print(f'  {nama}: ' + ', '.join(
            f'{h} loss {100 * (1 - len(p["rtt"]) / p["kirim"]):.2f}%'
            for h, p in ping.items()), flush=True)
        pindah = [e for e in baca_state().get('handover_events', [])
                  if e['mesh_tick'] > opsi.bertahap]
        hasil = {'nama': nama, 'framework': framework, 'bertahap': rekam, 'ping': ping,
                 'pindah': pindah}
        tulis_json(f'{folder}/{nama}.json', hasil)
        return hasil
    finally:
        if net:
            net.stop()
        if ctl:
            for sinyal in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(ctl.pid, sinyal)
                    ctl.wait(5)
                    break
                except sp.TimeoutExpired:
                    continue
                except ProcessLookupError:
                    break
        log.close()


def beda_run(a, b):
    """Selisih RTT median per detik (ms) dan loss (poin persen) antara dua run."""
    selisih, loss = [], []
    for h in a['ping']:
        pa, pb = a['ping'][h], b['ping'][h]

        def per_detik(p):       # menurut jam, bukan nomor urut: ping bisa tertahan
            isi = {}
            for s, rtt in p['rtt'].items():
                isi.setdefault(int(p['kirim_pada'][s] - p['mulai']), []).append(rtt)
            return {d: st.median(r) for d, r in isi.items()}
        ma, mb = per_detik(pa), per_detik(pb)
        for d in sorted(set(ma) | set(mb)):
            x, y = ma.get(d), mb.get(d)
            if x is not None and y is not None:
                selisih.append(abs(x - y))
        loss.append(abs(len(pa['rtt']) - len(pb['rtt'])) / pa['kirim'] * 100)
    if not selisih:
        return None
    return {'rtt_median': st.median(selisih),
            'rtt_p95': sorted(selisih)[int(0.95 * (len(selisih) - 1))],
            'loss': max(loss)}


def laporan(runs):
    baris = ['# Uji kesetaraan Ryu dan OS-Ken', '']
    acuan = runs[0]
    baris.append(f'## Flow table, rute, ISL (acuan: {acuan["nama"]})')
    for r in runs[1:]:
        for kolom in ('flows', 'rute', 'isl'):
            beda = [a['tick'] for a, b in zip(acuan['bertahap'], r['bertahap'])
                    if a[kolom] != b[kolom]]
            baris.append(f'- {r["nama"]} {kolom}: '
                         + (f'BEDA di tick {beda}' if beda else 'identik'))
    baris += ['', '## Perpindahan satelit selama fase waktu nyata']
    for r in runs:
        baris.append(f'- {r["nama"]}: {len(r["pindah"])} (tick '
                     + ', '.join(str(t) for t in sorted({e["mesh_tick"] for e in r["pindah"]}))
                     + ')')
    baris += ['', '## RTT dan loss (selisih mutlak per detik antar pasangan run)',
              '| Pasangan | selisih RTT median (ms) | selisih RTT p95 (ms) | selisih loss (poin %) |',
              '|---|---|---|---|']
    for i, a in enumerate(runs):
        for b in runs[i + 1:]:
            jenis = 'SAMA' if a['framework'] == b['framework'] else 'silang'
            d = beda_run(a, b)
            isi = ('| tidak ada balasan ping | | |' if d is None else
                   f'| {d["rtt_median"]:.3f} | {d["rtt_p95"]:.3f} | {d["loss"]:.2f} |')
            baris.append(f'| {a["nama"]} vs {b["nama"]} ({jenis}) {isi}')
    baris += ['', 'Bandingkan baris "silang" dengan baris "SAMA". Dua run per framework '
              'hanya cukup untuk melihat selisih besar, bukan membuktikan setara.']
    return '\n'.join(baris)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--trace', required=True)
    p.add_argument('--bertahap', type=int, default=20, help='jumlah tick bertahap')
    p.add_argument('--nyata', type=int, default=120, help='detik waktu nyata per run')
    p.add_argument('--urutan', default='ryu,osken,ryu,osken')
    p.add_argument('--keluar')
    p.add_argument('--controller', nargs='*', default=[],
                   help='opsi tambahan run_controller.sh tanpa tanda --, mis. tc-batch')
    p.add_argument('--userspace', action='store_true',
                   help='datapath OVS userspace (mesin tanpa modul kernel OVS)')
    opsi = p.parse_args()
    opsi.controller = ['--' + o for o in opsi.controller]
    opsi.switch = {'datapath': 'user'} if opsi.userspace else {}
    trace_path = os.path.abspath(opsi.trace)

    if os.geteuid() != 0:
        sys.exit('Jalankan dengan sudo.')
    if C.TIGA_DISH:
        sys.exit('Uji ini hanya untuk mode dua dish.')
    with open(trace_path) as f:
        trace = [json.loads(x) for x in f if x.strip()]
    if len(trace) < opsi.bertahap + opsi.nyata + 1:
        sys.exit(f'Trace hanya {len(trace)} tick.')
    if max(int(s[1:]) for t in trace for s in t['satellites']) > C.N_SAT:
        sys.exit('Jumlah slot trace melebihi constellation.N_SAT.')
    ada = sp.run(['ovs-vsctl', 'list-br'], capture_output=True, text=True)
    if ada.returncode:
        sys.exit('Open vSwitch belum jalan: ' + ada.stderr.strip())
    if any(re.fullmatch(r's\d+', b) for b in ada.stdout.split()):
        sys.exit('Masih ada switch Mininet aktif. Tutup topo.py dulu (atau sudo mn -c).')
    if sp.run(['pgrep', '-f', 'ryu-manager|run_osken.py'], capture_output=True).stdout:
        sys.exit('Controller lain masih jalan. Hentikan dulu.')

    os.chdir(ROOT)
    folder = os.path.abspath(opsi.keluar) if opsi.keluar else os.path.join(
        ROOT, 'results', time.strftime('kesetaraan_%Y%m%d-%H%M%S'))
    os.makedirs(folder, exist_ok=True)
    runs = []
    for n, framework in enumerate(opsi.urutan.split(','), 1):
        print(f'[{n}] {framework}...', flush=True)
        runs.append(satu_run(f'{n}_{framework}', framework, trace, opsi, folder))
    teks = laporan(runs)
    with open(f'{folder}/laporan.md', 'w') as f:
        f.write(teks + '\n')
    print('\n' + teks + f'\n\nTersimpan di {folder}')


if __name__ == '__main__':
    main()
