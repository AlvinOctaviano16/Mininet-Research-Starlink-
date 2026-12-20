#!/usr/bin/env python3
"""Uji dish.py: profil, geometri kerucut pandang, dan pengaruhnya ke ingress.

Jalankan: ./env/bin/python3 tests/test_dish.py
"""

import os
import re
import sys

AKAR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AKAR)

import networkx as nx

import dish
import handover

# Titik subsatelit di barat daya dan timur laut Dish1 (Bulukumba).
BARAT_DAYA = (-8.5, 117.2)
TIMUR_LAUT = (-2.6, 123.1)


def _sat(nama, titik, elev, gw_km=800.0):
    return {'name': nama, 'trajectory': [{
        'latitude': titik[0], 'longitude': titik[1], 'altitude_km': 480.0,
        'elevation_deg': elev, 'elevation_ut2_deg': 0.0,
        'distance_gw_km': gw_km}]}


def test_default_off():
    assert dish.profil_dari_env({}) == (None, None)
    assert dish.buat_filter(None, None) is None


def test_env():
    p1, p2 = dish.profil_dari_env({'DISH': 'v4', 'DISH2': 'off'})
    assert p1.fov_deg == 110.0 and p2 is None
    p1, p2 = dish.profil_dari_env({'DISH': 'V4', 'DISH2': 'hp', 'DISH_AZIMUTH': '-133.44'})
    assert p2.fov_deg == 140.0 and abs(p1.azimuth_deg - 226.56) < 1e-9
    try:
        dish.profil_dari_env({'DISH': 'v5'})
    except ValueError:
        pass
    else:
        raise AssertionError('nama profil salah harus ditolak')


def test_geometri():
    assert abs(dish.sudut_boresight(90, 10, 19.4, 226.56) - 19.4) < 1e-6
    assert dish.sudut_boresight(70.6, 226.56, 19.4, 226.56) < 1e-3
    assert abs(dish.azimuth_deg(0, 0, 1, 0) - 0.0) < 1e-6
    assert abs(dish.azimuth_deg(0, 0, 0, 1) - 90.0) < 1e-6
    az = dish.azimuth_deg(*dish.LOKASI[1], *BARAT_DAYA)
    assert 215 < az < 235, az


def test_kerucut_v4():
    v4 = dish.profil('v4')
    # Ke arah hadap: elevasi rendah masih masuk. Berlawanan arah: tidak.
    assert dish.terlihat(v4, 1, _sat('a', BARAT_DAYA, 30.0)['trajectory'][0])
    assert not dish.terlihat(v4, 1, _sat('b', TIMUR_LAUT, 40.0)['trajectory'][0])
    assert dish.terlihat(v4, 1, _sat('c', TIMUR_LAUT, 65.0)['trajectory'][0])


def test_ingress_melewati_satelit_di_luar_kerucut():
    snap = {'satellites': {'s1': _sat('LUAR', TIMUR_LAUT, 50.0),
                           's2': _sat('DALAM', BARAT_DAYA, 40.0, gw_km=700.0)}}
    G = nx.Graph()
    G.add_edge('s1', 's2', weight=1.0)
    tanpa = handover.select_handover_points(snap, G, {})
    dengan = handover.select_handover_points(
        snap, G, {}, dish_ok=dish.buat_filter(dish.profil('v4'), None))
    assert tanpa['ingress_ut1'] == 's1'
    assert dengan['ingress_ut1'] == 's2'
    assert dengan['egress'] == tanpa['egress']


def test_lokasi_sama_dengan_radar():
    teks = open(os.path.join(AKAR, 'find_satellites.py')).read()
    for n, nama in ((1, 'bulukumba'), (2, 'parepare')):
        m = re.search(nama + r'\s*=\s*wgs84\.latlon\(\s*(-?[\d.]+),\s*(-?[\d.]+)\)', teks)
        assert m, nama
        assert (float(m.group(1)), float(m.group(2))) == dish.LOKASI[n]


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
