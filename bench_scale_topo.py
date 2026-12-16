#!/usr/bin/env python3
"""bench_scale_topo.py — ukur beban emulator untuk N satelit (OVS + Mininet + TC).

TUJUAN: memutuskan jumlah slot satelit (25 / 40 / 60) SEBELUM kode controller
diubah. Read-only terhadap kode proyek: hanya membangun topologi uji sendiri,
tidak menyentuh controller.py / topo.py / find_satellites.py.

YANG DIUKUR (satu N per proses):
  1. waktu Mininet() + net.start()   — bangun N+3 switch OVS dan semua link
  2. memori tersedia sebelum/sesudah, RSS & CPU ovs-vswitchd (idle 10 s)
  3. pemasangan flow default-DROP ISL (meniru switch_features_handler) —
     N*(N-1)*2 flow lewat ovs-ofctl
  4. beban TC per tick di interface NYATA (root namespace), dua cara:
       proc  = 1 proses `tc` per interface (cara controller sekarang)
       batch = 1 proses `tc -force -batch`
  5. waktu net.stop()

TIDAK DIUKUR: Ryu / pemasangan flow oleh controller / ping end-to-end
(controller masih hard-coded 15 satelit; itu fase B setelah patch).

PAKAI (butuh root; hentikan dulu stack proyek yang sedang jalan):
    sudo mn -c
    sudo python3 bench_scale_topo.py --sats 40
    sudo mn -c
Cek tanpa root:  python3 bench_scale_topo.py --sats 40 --dry-run
"""
import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time


def link_plan(n):
    """Daftar link (switch_a, port_a, switch_b, port_b) — rumus port = topo.py."""
    ut1, gw, ut2 = f's{n+1}', f's{n+2}', f's{n+3}'
    links = []
    for i in range(1, n + 1):
        links.append((ut1, i + 1, f's{i}', 1))
        links.append((gw, i + 1, f's{i}', 2))
        links.append((ut2, i + 1, f's{i}', 3))
    for i in range(1, n + 1):
        for j in range(i + 1, n + 1):
            links.append((f's{i}', j + 3, f's{j}', i + 3))
    return links


def tc_interfaces(n):
    """Interface yang di-set tiap tick: 6 akses per satelit + ~1,4 ISL (sepihak)."""
    ut1, gw, ut2 = f's{n+1}', f's{n+2}', f's{n+3}'
    ifaces = []
    for i in range(1, n + 1):
        ifaces += [f'{ut1}-eth{i+1}', f's{i}-eth1', f'{gw}-eth{i+1}', f's{i}-eth2',
                   f'{ut2}-eth{i+1}', f's{i}-eth3']
        for t in (((i + 1) % n) + 1, ((i + 4) % n) + 1)[: 1 + (i % 5 < 2)]:
            if t != i:
                ifaces.append(f's{i}-eth{t+3}')
    return ifaces


def meminfo_available_mb():
    for line in open('/proc/meminfo'):
        if line.startswith('MemAvailable:'):
            return int(line.split()[1]) / 1024
    return float('nan')


def ovs_vswitchd_stats():
    """(pid, rss_MB, cpu_seconds_total) ovs-vswitchd, atau None."""
    r = subprocess.run(['pgrep', '-x', 'ovs-vswitchd'], capture_output=True, text=True)
    if not r.stdout.split():
        return None
    pid = int(r.stdout.split()[0])
    stat = open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()
    cpu = (int(stat[11]) + int(stat[12])) / os.sysconf('SC_CLK_TCK')
    rss = 0.0
    for line in open(f'/proc/{pid}/status'):
        if line.startswith('VmRSS:'):
            rss = int(line.split()[1]) / 1024
    return pid, rss, cpu


def tc_tick_proc(tc, ifaces, tick, verb):
    procs = []
    for k, ifc in enumerate(ifaces):
        args = ['delay', f'{3000 + tick * 7 + k % 50}us', 'rate', '20mbit',
                'loss', f'{0.2 + (k % 5) / 10:.4f}%']
        procs.append(subprocess.Popen([tc, 'qdisc', verb, 'dev', ifc, 'root', 'netem'] + args,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE))
    bad = 0
    for p in procs:
        p.communicate(timeout=60)
        bad += p.returncode != 0
    return bad


def tc_tick_batch(tc, ifaces, tick, verb, path):
    with open(path, 'w') as f:
        for k, ifc in enumerate(ifaces):
            f.write(f'qdisc {verb} dev {ifc} root netem delay {3000 + tick * 7 + k % 50}us '
                    f'rate 20mbit loss {0.2 + (k % 5) / 10:.4f}%\n')
    r = subprocess.run([tc, '-force', '-batch', path], capture_output=True, text=True)
    return 1 if r.returncode else 0


def summarize(times):
    s = sorted(times)
    return {'median_ms': round(statistics.median(s) * 1000, 1),
            'p95_ms': round(s[max(0, int(0.95 * len(s)) - 1)] * 1000, 1),
            'max_ms': round(s[-1] * 1000, 1)}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--sats', type=int, required=True, help='jumlah satelit N (mis. 25/40/60)')
    ap.add_argument('--ticks', type=int, default=30, help='jumlah tick TC per metode')
    ap.add_argument('--dry-run', action='store_true', help='hitung ukuran topologi saja (tanpa root)')
    args = ap.parse_args()
    n = args.sats

    links = link_plan(n)
    ifaces = tc_interfaces(n)
    isl_flows = n * (n - 1) * 2
    print(f'[PLAN] N={n}: switch={n+3} link={len(links)+3} (ISL {n*(n-1)//2}) '
          f'interface_TC/tick={len(ifaces)} flow_drop_ISL={isl_flows}')
    if args.dry_run:
        return

    if os.geteuid() != 0:
        sys.exit('Harus root: jalankan dengan sudo python3 bench_scale_topo.py --sats N')
    tc = shutil.which('tc') or '/sbin/tc'

    from mininet.net import Mininet
    from mininet.node import OVSKernelSwitch
    from mininet.topo import Topo

    class ScaleTopo(Topo):
        def build(self):
            u1 = self.addHost('user', ip='10.0.0.1/24', mac='00:00:00:00:00:01')
            u2 = self.addHost('user2', ip='10.0.0.2/24', mac='00:00:00:00:00:02')
            g = self.addHost('gateway', ip='10.0.0.254/24', mac='00:00:00:00:00:fe')
            for i in range(1, n + 4):
                self.addSwitch(f's{i}', protocols='OpenFlow13', failMode='secure')
            self.addLink(u1, f's{n+1}', port1=1, port2=1)
            self.addLink(g, f's{n+2}', port1=1, port2=1)
            self.addLink(u2, f's{n+3}', port1=1, port2=1)
            for a, pa, b, pb in links:
                self.addLink(a, b, port1=pa, port2=pb)

    result = {'sats': n, 'links': len(links) + 3, 'tc_ifaces_per_tick': len(ifaces)}
    result['mem_avail_before_mb'] = round(meminfo_available_mb())
    net = None
    try:
        t0 = time.time()
        net = Mininet(topo=ScaleTopo(), controller=None, switch=OVSKernelSwitch,
                      autoSetMacs=True, build=True)
        result['t_build_s'] = round(time.time() - t0, 1)
        t0 = time.time()
        net.start()
        result['t_start_s'] = round(time.time() - t0, 1)
        print(f"[OK] build {result['t_build_s']} s, start {result['t_start_s']} s")
        time.sleep(2)
        result['mem_avail_after_mb'] = round(meminfo_available_mb())

        # ── ovs-vswitchd idle 10 s ──
        a = ovs_vswitchd_stats()
        time.sleep(10)
        b = ovs_vswitchd_stats()
        if a and b:
            result['ovs_rss_mb'] = round(b[1])
            result['ovs_idle_cpu_pct_of_1core'] = round((b[2] - a[2]) / 10 * 100, 1)

        # ── flow default-DROP ISL (meniru switch_features_handler) ──
        t0 = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(1, n + 1):
                path = os.path.join(tmp, f's{i}.flows')
                with open(path, 'w') as f:
                    for j in range(1, n + 1):
                        if j != i:
                            f.write(f'priority=1,ip,in_port={j+3},actions=drop\n')
                            f.write(f'priority=1,arp,in_port={j+3},actions=drop\n')
                subprocess.run(['ovs-ofctl', '-O', 'OpenFlow13', 'add-flows', f's{i}', path],
                               check=True, capture_output=True)
        result['t_flows_s'] = round(time.time() - t0, 1)
        result['flows_installed'] = isl_flows

        # ── TC per tick ──
        with tempfile.TemporaryDirectory() as tmp:
            bpath = os.path.join(tmp, 'tc.batch')
            tc_tick_batch(tc, ifaces, 0, 'add', bpath)   # qdisc awal
            fails = 0
            t_proc, t_batch = [], []
            for tick in range(1, args.ticks + 1):
                t0 = time.time()
                fails += tc_tick_proc(tc, ifaces, tick, 'change')
                t_proc.append(time.time() - t0)
            for tick in range(1, args.ticks + 1):
                t0 = time.time()
                fails += tc_tick_batch(tc, ifaces, tick, 'change', bpath)
                t_batch.append(time.time() - t0)
        result['tc_proc'] = summarize(t_proc)
        result['tc_batch'] = summarize(t_batch)
        result['tc_failures'] = fails
    finally:
        if net is not None:
            t0 = time.time()
            net.stop()
            result['t_stop_s'] = round(time.time() - t0, 1)
    print('[HASIL-JSON] ' + json.dumps(result))


if __name__ == '__main__':
    main()
