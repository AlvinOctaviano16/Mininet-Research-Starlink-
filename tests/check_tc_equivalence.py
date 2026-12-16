"""check_tc_equivalence.py — qdisc hasil cara lama vs tc -batch harus SAMA.

Membuat dua kelompok veth sementara, memasang netem yang sama dengan
(A) satu proses `tc` per interface (cara lama controller) dan (B)
tc_batch.apply, melewati tick pertama (`add`) dan beberapa tick berikutnya
(`change`, termasuk loss yang hilang dan muncul lagi), lalu membandingkan
`tc qdisc show` tiap interface (kolom `seed` dibuang karena acak).

Butuh CAP_NET_ADMIN. Tanpa root, jalankan di namespace sendiri:
    unshare -Urn python3 tests/check_tc_equivalence.py
Atau dengan root:
    sudo python3 tests/check_tc_equivalence.py
Interface sementara bernama tcA*/tcB* dan dihapus di akhir.
"""

import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import tc_batch  # noqa: E402

N = 12
TC = tc_batch.TC


def sh(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def make_ifaces(prefix):
    names = []
    for i in range(N):
        a, b = f'{prefix}{i}', f'{prefix}{i}p'
        r = sh('ip', 'link', 'add', a, 'type', 'veth', 'peer', 'name', b)
        if r.returncode:
            sys.exit(f'ip link add gagal: {r.stderr.strip()}')
        sh('ip', 'link', 'set', a, 'up')
        names.append(a)
    return names


def tuples_for(names, tick):
    """Argumen netem berbentuk set_interface_metrics; loss kadang tidak ada."""
    out = []
    for k, ifc in enumerate(names):
        args = ['delay', f'{1000 + 13 * tick + 7 * k}us', 'rate', f'{20 if k % 2 else 150}mbit']
        if (tick + k) % 3:
            args += ['loss', f'{0.1 + 0.05 * ((tick + k) % 7):.4f}%']
        out.append((ifc, args))
    return out


def old_way(tuples):
    procs = []
    for ifc, args in tuples:
        procs.append((subprocess.Popen([TC, 'qdisc', 'change', 'dev', ifc, 'root', 'netem'] + args,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE), ifc, args))
    for p, ifc, args in procs:
        p.communicate(timeout=10)
        if p.returncode:
            r = sh(TC, 'qdisc', 'add', 'dev', ifc, 'root', 'netem', *args)
            assert r.returncode == 0, r.stderr


def snapshot(names, prefix_from, prefix_to):
    snap = {}
    for ifc in names:
        text = sh(TC, 'qdisc', 'show', 'dev', ifc).stdout
        text = re.sub(r'\bseed \d+', '', text)
        text = re.sub(r'\b[0-9a-f]+: root', 'X: root', text)
        key = ifc.replace(prefix_from, prefix_to)
        snap[key] = ' '.join(text.split())
    return snap


def main():
    a = make_ifaces('tcA')
    b = make_ifaces('tcB')
    try:
        for tick in range(0, 6):
            ta = tuples_for(a, tick)
            tb = [(i.replace('tcA', 'tcB'), args) for i, args in ta]
            old_way(ta)
            fails = tc_batch.apply(tb)
            assert not fails, f'batch gagal: {fails}'
            sa = snapshot(a, 'tcA', 'X')
            sb = snapshot(b, 'tcB', 'X')
            diff = {k: (sa[k], sb[k]) for k in sa if sa[k] != sb[k]}
            if diff:
                print(f'tick {tick}: BEDA di {len(diff)} interface, contoh:')
                k = next(iter(diff))
                print('  lama :', diff[k][0])
                print('  batch:', diff[k][1])
                return 1
            print(f'tick {tick}: identik ({len(sa)} interface)')
        print('\nPASS: qdisc cara lama == qdisc tc -batch')
        return 0
    finally:
        for ifc in a + b:
            sh('ip', 'link', 'del', ifc)


if __name__ == '__main__':
    sys.exit(main())
