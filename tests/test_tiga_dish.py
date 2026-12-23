#!/usr/bin/env python3
"""Uji mode tiga dish tanpa sudo: pemilihan rute, aturan flow ditelusuri di atas
sambungan asli topo.py, filter netem, dan slot per wilayah.

Jalankan dengan python yang punya mininet dan networkx:
    /usr/bin/python3 tests/test_tiga_dish.py
"""

import os
import sys

AKAR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AKAR)

import networkx as nx

import constellation as C

C.aktifkan_tiga_dish()

import dish
import find_satellites
import handover
import pop_routing
from topo import StarlinkTopo

HOST = {'10.0.0.1': 'dish1', '10.0.0.2': 'dish2', '10.0.0.3': 'dish3',
        '10.0.0.254': 'pop', '10.0.0.253': 'pop2'}
IP = {nama: ip for ip, nama in HOST.items()}
BOLEH = [('dish1', 'pop'), ('dish2', 'pop'), ('dish3', 'pop2'),
         ('dish1', 'dish2'), ('dish1', 'dish3'), ('dish2', 'dish3')]
BOLEH += [(b, a) for a, b in BOLEH]
TIDAK_BOLEH = [('dish1', 'pop2'), ('dish2', 'pop2'), ('dish3', 'pop'),
               ('pop', 'dish3'), ('pop2', 'dish1'), ('pop', 'pop2')]


def _sambungan():
    peer = {}
    for _a, _b, info in StarlinkTopo().links(withInfo=True):
        u, p, v, q = info['node1'], info['port1'], info['node2'], info['port2']
        assert (u, p) not in peer and (v, q) not in peer, ('port ganda', u, p, v, q)
        peer[(u, p)] = (v, q)
        peer[(v, q)] = (u, p)
    return peer


PEER = _sambungan()


def telusur(flow, asal, tujuan):
    """Ikuti paket dari host asal. → (host penerima atau None, daftar switch)."""
    ip = IP[tujuan]
    node, masuk = PEER[(asal, 1)]
    jejak = []
    for _ in range(60):
        if not (node[0] == 's' and node[1:].isdigit()):
            return node, jejak
        jejak.append(node)
        dpid = int(node[1:])
        keluar = flow.get((dpid, masuk, ip), flow.get((dpid, None, ip)))
        if keluar is None:
            return None, jejak
        if keluar == pop_routing.IN_PORT:
            port = masuk
        else:
            port = keluar
            assert port != masuk, ('OpenFlow membuang output ke port asal', node)
        assert (node, port) in PEER, ('port tanpa kabel', node, port)
        node, masuk = PEER[(node, port)]
    raise AssertionError(('loop', asal, tujuan, jejak[:12]))


def periksa(paths, tanpa_rute=()):
    flow, bentrok = pop_routing.aturan(paths)
    assert not bentrok, bentrok
    for asal, tujuan in BOLEH:
        dapat, jejak = telusur(flow, asal, tujuan)
        putus = asal in tanpa_rute or tujuan in tanpa_rute
        assert dapat == (None if putus else tujuan), (asal, tujuan, dapat, jejak)
    for asal, tujuan in TIDAK_BOLEH:
        assert telusur(flow, asal, tujuan)[0] is None, (asal, tujuan)
    return flow


def _sat(nama, e1=-30, e2=-30, e3=-30, gs=3000, gs2=3000):
    return {'name': nama, 'trajectory': [{
        'latitude': 0.0, 'longitude': 110.0, 'altitude_km': 480.0,
        'elevation_deg': e1, 'elevation_ut2_deg': e2, 'elevation_ut3_deg': e3,
        'distance_gw_km': gs, 'distance_gw2_km': gs2}]}


def _pilih(satelit, edges=(), **kw):
    G = nx.Graph()
    G.add_nodes_from(satelit)
    for a, b in edges:
        G.add_edge(a, b, weight=1.0)
    hasil = handover.pilih_per_wilayah({'satellites': satelit}, G, {}, **kw)
    return {n: d['path'] for n, d in hasil['dish'].items()}


def test_penomoran():
    assert C.N_SAT == 80 and C.antenna_dpids() == (81, 82, 83, 84, 85)
    assert C.isl_port(1) == 6 and C.port_antar_gs() == 82
    assert list(C.sats_wilayah(2))[:2] == [41, 42]


def test_satu_satelit_dipakai_dua_dish():
    paths = _pilih({'s1': _sat('A', e1=70, e2=65, gs=600),
                    's41': _sat('B', e3=60, gs2=600)})
    assert paths == {1: ['s1'], 2: ['s1'], 3: ['s41']}
    periksa(paths)


def test_satelit_berbeda_tiap_dish():
    paths = _pilih({'s1': _sat('A', e1=70, e2=30, gs=600),
                    's7': _sat('B', e1=30, e2=70, gs=700),
                    's80': _sat('C', e3=80, gs2=500)})
    assert paths == {1: ['s1'], 2: ['s7'], 3: ['s80']}
    periksa(paths)


def test_ingress_tak_terlihat_gs_lewat_isl():
    sat = {'s2': _sat('A', e1=80, gs=1500),
           's3': _sat('B', e1=30, gs=500),
           's4': _sat('C', e2=50, gs=900),
           's41': _sat('D', e3=60, gs2=1500),
           's42': _sat('E', e3=30, gs2=600)}
    paths = _pilih(sat, edges=[('s2', 's4'), ('s4', 's3'), ('s41', 's42')])
    assert paths == {1: ['s2', 's4', 's3'], 2: ['s4'], 3: ['s41', 's42']}, paths
    periksa(paths)


def test_dish_tanpa_satelit_terisolasi():
    paths = _pilih({'s1': _sat('A', e1=70, e2=65, gs=600)})
    assert paths[3] is None
    flow = periksa(paths, tanpa_rute=('dish3', 'pop2'))
    assert not any(k[0] in (C.ut3_dpid(), C.gw2_dpid()) for k in flow)
    paths = _pilih({'s41': _sat('B', e3=60, gs2=600)})
    periksa(paths, tanpa_rute=('dish1', 'dish2', 'pop'))


def test_port_mati_dan_batas_isl():
    sat = {'s1': _sat('A', e1=70, gs=600), 's2': _sat('B', e1=60, gs=600),
           's3': _sat('C', e1=20, gs=400)}
    paths = _pilih(sat, is_port_alive=lambda n, port: not (n == 1 and port == C.PORT_UT1))
    assert paths[1] == ['s2']
    # tanpa ISL (batas 0) dan tidak terlihat GS: tidak ada rute
    sat = {'s1': _sat('A', e1=70, gs=1500), 's3': _sat('C', gs=400)}
    assert _pilih(sat, edges=[('s1', 's3')], caps={'s1': 0, 's3': 3})[1] is None


def test_filter_netem_sesuai_kabel():
    ut1, gw, ut2 = C.ut1_dpid(), C.gw_dpid(), C.ut2_dpid()
    perintah = []
    for i in C.sat_nums():
        a = C.ant_port(i)
        perintah += [(f's{d}-eth{a}', []) for d in (ut1, gw, ut2)]
        perintah += [(f's{i}-eth{p}', []) for p in (1, 2, 3)]
    hasil = pop_routing.buang_interface_tak_ada(perintah)
    ada = {f'{node}-eth{port}' for node, port in PEER}
    assert all(iface in ada for iface, _ in hasil)
    assert len(hasil) == C.SLOT_PER_WILAYAH * 6


def test_isl_hanya_satu_wilayah():
    isl = [(u, v) for (u, p), (v, q) in PEER.items()
           if u[1:].isdigit() and v[1:].isdigit()
           and C.is_sat(int(u[1:])) and C.is_sat(int(v[1:]))]
    assert len(isl) == 2 * 2 * (40 * 39 // 2)     # dua arah, dua wilayah
    assert all(C.wilayah(int(u[1:])) == C.wilayah(int(v[1:])) for u, v in isl)


def test_slot_wilayah_tidak_saling_gusur():
    def item(nama, elev):
        return {'name': nama, 'elev_best': elev}
    slot = {}
    find_satellites.perbarui_slot(slot, ['s1', 's2'], [item('A', 50), item('B', 40)], 15.0)
    find_satellites.perbarui_slot(slot, ['s3', 's4'], [item('P', 89), item('Q', 88)], 15.0)
    assert slot == {'s1': 'A', 's2': 'B', 's3': 'P', 's4': 'Q'}
    find_satellites.perbarui_slot(slot, ['s1', 's2'],
                                  [item('C', 80), item('A', 50), item('B', 40)], 15.0)
    assert slot == {'s1': 'A', 's2': 'C', 's3': 'P', 's4': 'Q'}


def test_fov_dish3():
    p = dish.profil_dari_env({'DISH': 'v4'}, (1, 2, 3))
    assert [x.fov_deg for x in p] == [110.0] * 3 and p[2].tilt_deg == 0.0
    assert dish.lokasi(1) == dish.LOKASI_TIGA[1]
    ok = dish.buat_filter(*p)
    t = {'latitude': 5.4, 'longitude': 100.3, 'elevation_ut3_deg': 40.0}
    assert ok(3, t)
    assert not ok(3, dict(t, elevation_ut3_deg=30.0))


if __name__ == '__main__':
    tes = [(k, v) for k, v in sorted(globals().items()) if k.startswith('test_')]
    lulus = 0
    for nama, fungsi in tes:
        try:
            fungsi()
            print(f'LULUS {nama}')
            lulus += 1
        except Exception as e:
            print(f'GAGAL {nama}: {e!r}')
    print(f'{lulus}/{len(tes)} lulus')
    sys.exit(0 if lulus == len(tes) else 1)
