"""test_jadwal15.py — uji logika jadwal15.py dan tools/profil_batas.py tanpa root.

Jalankan:
  ./env/bin/python3 tests/test_jadwal15.py        (standalone)
  pytest tests/test_jadwal15.py                   (bila pytest terpasang)

Yang dijaga:
  1. batas slot jatuh di :12/:27/:42/:57;
  2. rencana satu batas: loss hanya di awal, delay turun sampai nol tepat di `lepas`;
  3. seed sama menghasilkan rencana sama;
  4. baris netem selalu memakai `rate` (tanpa itu paket tertukar);
  5. level per slot memakai berkas sampel atau kuantil bawaan;
  6. profil_batas membaca ping -D, menghitung loss, ramp, dan urutan tertukar.
"""

import os
import random
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tools'))

import jadwal15 as J          # noqa: E402
import profil_batas as P      # noqa: E402


def test_batas_di_detik_12_27_42_57():
    for sekarang in (0.0, 11.999, 12.0, 100.5, 1797320425.6):
        b = J.batas_berikut(sekarang)
        assert b > sekarang and b - sekarang <= 15.0
        assert b % 60 in (12.0, 27.0, 42.0, 57.0), b


def test_rencana_batas():
    langkah = J.rencana_batas(random.Random(1), -27.0, 30.0, 0.0, 7.0, 5.0)
    offset, tambah, loss = zip(*langkah)
    assert offset[0] == -27.0 and abs(offset[-1] - 30.0) < 1e-9
    assert loss[0] == 100.0 and set(loss[1:]) == {0.0}
    assert list(tambah) == sorted(tambah, reverse=True) and tambah[-1] == 0.0
    # setiap langkah: offset + tambahan delay = saat lepas
    assert all(abs(o + t - 30.0) < 1e-9 for o, t, _ in langkah[:-1])


def test_rencana_deterministik_dan_berjitter():
    a = J.rencana_batas(random.Random(3), -27.0, 30.0, 4.0, 7.0, 5.0)
    b = J.rencana_batas(random.Random(3), -27.0, 30.0, 4.0, 7.0, 5.0)
    c = J.rencana_batas(random.Random(4), -27.0, 30.0, 4.0, 7.0, 5.0)
    assert a == b and a != c


def test_baris_netem():
    b = J.baris_netem('s41-eth1', 57.0, 100.0)
    assert b == ('qdisc change dev s41-eth1 root handle 1: netem delay 57000us '
                 'rate 1000mbit limit 10000 loss 100%')
    assert 'loss' not in J.baris_netem('jdw-s41-eth1', 0.0)
    assert ' rate ' in J.baris_netem('jdw-s41-eth1', 0.0)
    assert len(J.nama_ifb('s41-eth1')) <= 15 and len(J.nama_ifb('interface-panjang-sekali')) == 15


def test_sampel_slot():
    bawaan = J.SampelSlot(random.Random(1))
    nilai = sorted(bawaan.ambil() for _ in range(4000))
    assert 16.4 <= nilai[0] and nilai[-1] <= 45.1
    assert 24.5 < nilai[2000] < 26.5
    berkas = J.SampelSlot(random.Random(1), [21.0, 33.0])
    assert {berkas.ambil() for _ in range(50)} == {21.0, 33.0}


def _ping_buatan(path, batas, awal=-29.0, lepas=35.0, drop=7.0, tukar=False):
    """Tiru ping -D: probe tiap 13 ms, RTT dasar 25 ms, stall di tiap batas."""
    baris, seq, t = [], 0, batas[0] - 3.0
    while t < batas[-1] + 3.0:
        seq += 1
        rtt, hilang = 25.0, False
        for b in batas:
            o = (t - b) * 1000.0
            if awal <= o < awal + drop:
                hilang = True
            elif awal <= o < lepas:
                rtt = 25.0 + (lepas - o)
        if not hilang:
            baris.append(f'[{t + rtt / 1000.0:.6f}] 64 bytes from 10.0.0.254: '
                         f'icmp_seq={seq} ttl=64 time={rtt:.3f} ms')
        t += 0.013
    if tukar:
        baris[10], baris[11] = baris[11], baris[10]
    with open(path, 'w') as fh:
        fh.write('PING 10.0.0.254\n' + '\n'.join(baris) + '\n')


def test_profil_dari_ping():
    batas = [J.batas_berikut(1797320000.0) + 15.0 * i for i in range(40)]
    with tempfile.TemporaryDirectory() as d:
        berkas = os.path.join(d, 'ping.txt')
        _ping_buatan(berkas, batas)
        kirim, rtt, tertukar = P.baca_ping(berkas)
        bins, jumlah = P.profil([(kirim, rtt)])
        assert jumlah == 40 and tertukar == 0
        assert abs(P.ringkas(bins, 0)['p50'] - 30.0) < 4.0      # lepas - tengah bin
        assert abs(P.ringkas(bins, 10)['p50'] - 20.0) < 4.0
        assert P.ringkas(bins, 40)['p50'] == 0.0
        loss_ms = sum(P.ringkas(bins, lo)['loss'] * 0.1 for lo in P.BIN_LOSS)
        assert 5.0 <= loss_ms <= 9.0, loss_ms
        assert [ok for _, ok, _ in P.nilai(bins, tertukar)] == [True, True, True]
        assert len(P.level_slot([(kirim, rtt)])) == 39
        _ping_buatan(berkas, batas, tukar=True)
        assert P.baca_ping(berkas)[2] == 1


if __name__ == '__main__':
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
    failed = 0
    for t in tests:
        try:
            t()
            print(f'OK    {t.__name__}')
        except AssertionError as e:
            failed += 1
            print(f'GAGAL {t.__name__}: {e}')
    print(f'\n{len(tests) - failed}/{len(tests)} passed')
    sys.exit(1 if failed else 0)
