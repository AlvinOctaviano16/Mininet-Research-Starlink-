#!/usr/bin/env python3
"""Uji jalur tiga dish di controller dengan switch tiruan (tanpa sudo).

Jalankan dengan python Ryu:  <ryu-env>/bin/python tests/test_tiga_dish_controller.py
Berjalan di direktori sementara: controller_state.json milik run lain tidak disentuh.
"""
import json
import logging
import os
import sys
import tempfile
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import constellation as C
C.aktifkan_tiga_dish()

from ryu.ofproto import ofproto_v1_3 as ofp, ofproto_v1_3_parser as ofp_parser

import controller as ctl
import pop_routing

logging.disable(logging.CRITICAL)


def switch(dpid):
    dp = NS(id=dpid, ofproto=ofp, ofproto_parser=ofp_parser, sent=[])
    dp.send_msg = dp.sent.append
    return dp


def buat():
    with mock.patch.object(ctl.hub, 'spawn'):
        c = ctl.StarlinkController()
    c.tc = []
    c._run_tc_batch = c.tc.extend
    sws = {d: switch(d) for d in list(C.sat_nums()) + list(C.antenna_dpids())}
    for dp in sws.values():
        c.switch_features_handler(NS(msg=NS(datapath=dp)))
    return c, sws


def sat(nama, e1=-30, e2=-30, e3=-30, gs=3000, gs2=3000, isl=()):
    return {'name': nama, 'trajectory': [{
        'latitude': 0.0, 'longitude': 110.0, 'altitude_km': 480.0,
        'elevation_deg': e1, 'distance_user_km': 800.0,
        'elevation_ut2_deg': e2, 'distance_ut2_km': 800.0,
        'elevation_ut3_deg': e3, 'distance_ut3_km': 700.0,
        'distance_gw_km': gs, 'distance_gw2_km': gs2,
        'isl_distance_km': dict(isl)}]}


def tabel(sws):
    """Flow prioritas 20 yang benar-benar ada di switch menurut urutan pesan."""
    hasil = {}
    for dpid, dp in sws.items():
        isi = {}
        for m in dp.sent:
            if not isinstance(m, ofp_parser.OFPFlowMod):
                continue
            kunci = (m.priority, tuple(sorted(m.match.items())))
            if m.command == ofp.OFPFC_ADD:
                isi[kunci] = m.instructions[0].actions
            elif m.command == ofp.OFPFC_DELETE_STRICT:
                isi.pop(kunci, None)
            else:                                   # DELETE per eth_type
                jenis = dict(m.match.items())['eth_type']
                isi = {k: v for k, v in isi.items() if dict(k[1])['eth_type'] != jenis}
        for (prio, match), aksi in isi.items():
            if prio != 20:
                continue
            d = dict(match)
            ip = d.get('ipv4_dst', d.get('arp_tpa'))
            hasil[(dpid, d.get('in_port'), ip, d['eth_type'])] = aksi[0].port
    return hasil


def seharusnya(paths):
    flow, bentrok = pop_routing.aturan(paths)
    assert not bentrok
    return {(d, p, ip, jenis): (ofp.OFPP_IN_PORT if keluar == pop_routing.IN_PORT else keluar)
            for (d, p, ip), keluar in flow.items() for jenis in (0x0800, 0x0806)}


def tick(c, satelit):
    c.ephemeris_data = {'timestamp_wita': '00:00:00', 'satellites': satelit}
    assert c._mesh_cocok_mode()
    c.update_network_graph()
    c._tick_tiga_dish()


AWAL = {'s1': sat('A', e1=70, e2=65, gs=600),
        's41': sat('P', e3=60, gs2=600)}
GANTI = {'s1': sat('A', e1=26, e2=65, gs=600),
         's2': sat('B', e1=80, gs=1500, isl={'s1': 900.0}),
         's42': sat('Q', e3=75, gs2=500)}
TANPA_PENANG = {'s1': sat('A', e1=70, e2=65, gs=600)}


def test_flow_dipasang_diganti_dan_dibersihkan():
    c, sws = buat()
    tick(c, AWAL)
    assert tabel(sws) == seharusnya({1: ['s1'], 2: ['s1'], 3: ['s41']})
    tick(c, GANTI)                       # dish1 lewat ISL, dish3 pindah satelit
    assert tabel(sws) == seharusnya({1: ['s2', 's1'], 2: ['s1'], 3: ['s42']})
    tick(c, TANPA_PENANG)                # dish3 kehilangan satelit: terisolasi
    assert tabel(sws) == seharusnya({1: ['s1'], 2: ['s1'], 3: None})
    jumlah = sum(len(d.sent) for d in sws.values())
    tick(c, TANPA_PENANG)                # tidak berubah: tidak ada pesan flow baru
    assert sum(len(d.sent) for d in sws.values()) == jumlah


def test_switch_daftar_ulang_dipasang_lagi():
    c, sws = buat()
    tick(c, AWAL)
    c.switch_features_handler(NS(msg=NS(datapath=sws[1])))
    assert not any(k[0] == 1 for k in c.flow_terpasang)
    assert c.force_handover
    tick(c, AWAL)
    assert tabel(sws) == seharusnya({1: ['s1'], 2: ['s1'], 3: ['s41']})


def test_netem_hanya_interface_yang_ada():
    c, _sws = buat()
    tick(c, dict(AWAL, s2=GANTI['s2']))
    ifaces = [i for i, _ in c.tc]
    ut1, gw, ut2, ut3, gw2 = C.antenna_dpids()
    harus = {f's{ut1}-eth2', 's1-eth1', f's{gw}-eth2', 's1-eth2', f's{ut2}-eth2',
             's1-eth3', f's{ut3}-eth42', 's41-eth4', f's{gw2}-eth42', 's41-eth5'}
    assert harus <= set(ifaces), harus - set(ifaces)
    terlarang = {f's{ut1}-eth42', 's41-eth1', f's{gw}-eth42', 's41-eth2',
                 's41-eth3', 's1-eth4', f's{ut3}-eth2'}
    assert not terlarang & set(ifaces), terlarang & set(ifaces)
    assert len(ifaces) == len(set(ifaces))


def test_state_dan_mode():
    c, _sws = buat()
    tick(c, AWAL)
    with open('controller_state.json') as f:
        s = json.load(f)
    assert s['tiga_dish'] and s['ingress_ut3'] == 's41' and s['egress_ut3'] == 's41'
    assert s['ingress'] == 's1' and s['ingress_ut2'] == 's1'
    assert s['routing_mode'] == 'bent-pipe' and s['lokasi']['dish']['3'][0] > 0
    assert set(s['dish']) == {'ut1', 'ut2', 'ut3'}
    lama = {'s1': sat('A')}
    del lama['s1']['trajectory'][0]['elevation_ut3_deg']
    c.ephemeris_data = {'satellites': lama}
    assert not c._mesh_cocok_mode()


if __name__ == '__main__':
    tes = [(k, v) for k, v in sorted(globals().items()) if k.startswith('test_')]
    lulus = 0
    asal = os.getcwd()
    with tempfile.TemporaryDirectory() as sementara, mock.patch.object(ctl.hub, 'sleep'):
        os.chdir(sementara)
        for nama, fungsi in tes:
            try:
                fungsi()
                print(f'LULUS {nama}')
                lulus += 1
            except Exception as e:
                print(f'GAGAL {nama}: {e!r}')
        os.chdir(asal)
    print(f'{lulus}/{len(tes)} lulus')
    sys.exit(0 if lulus == len(tes) else 1)
