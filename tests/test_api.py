#!/usr/bin/env python3
"""Uji api.py dengan file tiruan di direktori sementara (tanpa sudo).

Jalankan:  ./env/bin/python tests/test_api.py
"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import api

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       'fixtures', 'snapshot_00.json')


def siapkan(mesh=None, state=None, beat=None, umur=(0, 0, 0)):
    d = tempfile.mkdtemp()
    for attr, nama, isi, u in zip(
            ('EPHEMERIS_FILE', 'CONTROLLER_STATE', 'CONTROLLER_HEARTBEAT'),
            ('mesh.json', 'state.json', 'beat.json'), (mesh, state, beat), umur):
        path = os.path.join(d, nama)
        setattr(api, attr, path)
        if isi is None:
            continue
        with open(path, 'w') as f:
            f.write(isi if isinstance(isi, str) else json.dumps(isi))
        os.utime(path, (time.time() - u,) * 2)


def mesh(tick=7):
    with open(FIXTURE) as f:
        return {**json.load(f), 'tick': tick, 'session_id': 1.5}


def state(m, tick=7, **lain):
    return {'ingress': 's11', 'egress': 's11', 'egress_ut1': 's11',
            'active_route': ['s11'], 'ingress_ut2': 's15', 'egress_ut2': 's11',
            'active_route_ut2': ['s15', 's5', 's11'], 'routing_mode': 'bent-pipe',
            'mesh_tick': tick, 'mesh_session_id': 1.5, 'isl_model': 'version',
            'slot_names': {s: d['name'] for s, d in m['satellites'].items()},
            'handover_events': [{'id': 1}], **lain}


HIDUP = {'state_written': True}


def test_semua_hidup():
    m = mesh()
    siapkan(m, state(m), HIDUP)
    s = api.get_snapshot()
    assert s['radar']['status'] == s['controller']['status'] == 'online'
    assert s['in_sync'] is True and s['tick'] == 7 and s['mode'] == 'dua-dish'
    ut1, ut2 = s['terminals']
    t = m['satellites']['s15']['trajectory'][0]
    assert ut2['elevation_deg'] == t['elevation_ut2_deg']
    assert ut2['distance_km'] == t['distance_ut2_km']
    assert ut2['path'] == ['s15', 's5', 's11'] and ut1['egress'] == 's11'
    assert all('isl_max' in x and 'version' in x for x in s['satellites'].values())
    assert s['handover_events'] == [{'id': 1}]
    assert api.get_satellites() == m
    assert api.get_controller_state()['status'] == 'online'


def test_radar_berhenti_controller_hidup():
    m = mesh()
    siapkan(m, state(m), HIDUP, umur=(60, 60, 0))
    s = api.get_snapshot()
    assert s['radar']['status'] == 'waiting'
    assert s['controller']['status'] == 'online'
    assert s['satellites']                       # data terakhir tetap dikirim
    assert api.get_satellites()['status'] == 'waiting'
    assert api.get_controller_state()['status'] == 'online'


def test_controller_mati():
    m = mesh()
    siapkan(m, state(m), HIDUP, umur=(0, 60, 60))
    assert api.get_snapshot()['controller']['status'] == 'offline'
    assert api.get_controller_state()['status'] == 'offline'


def test_controller_versi_lama_tanpa_heartbeat():
    m = mesh()
    siapkan(m, state(m))
    assert api.get_controller_state()['status'] == 'online'


def test_controller_baru_tidak_memakai_state_lama():
    m = mesh()
    siapkan(m, state(m), {'state_written': False}, umur=(0, 3600, 0))
    s = api.get_snapshot()
    assert s['controller']['status'] == 'waiting' and s['network'] is None
    assert api.get_controller_state()['status'] == 'offline'


def test_file_tidak_ada_dan_rusak():
    siapkan()
    s = api.get_snapshot()
    assert (s['radar']['status'], s['controller']['status']) == ('waiting', 'offline')
    assert s['satellites'] == {} and s['terminals'][0]['ingress'] is None
    siapkan('{"satel', '{"ing', HIDUP)
    s = api.get_snapshot()
    assert s['radar']['status'] == s['controller']['status'] == 'error'
    assert api.get_satellites()['status'] == 'error'
    assert api.get_controller_state()['status'] == 'error'


def test_beda_tick_dan_slot_berganti():
    m = mesh(tick=8)
    st = state(m, tick=7)
    st['slot_names']['s15'] = 'STARLINK-LAMA'
    siapkan(m, st, HIDUP)
    s = api.get_snapshot()
    assert s['in_sync'] is False
    ut2 = s['terminals'][1]
    assert ut2['ingress_name'] == 'STARLINK-LAMA' and ut2['elevation_deg'] is None


def test_tiga_dish():
    m = mesh()
    for d in m['satellites'].values():
        d['trajectory'][0].update(elevation_ut3_deg=50.0, distance_ut3_km=600.0)
    siapkan(m, state(m, tiga_dish=True, ingress_ut3='s2', egress_ut3='s2',
                     active_route_ut3=['s2']), HIDUP)
    s = api.get_snapshot()
    assert s['mode'] == 'tiga-dish'
    assert [t['id'] for t in s['terminals']] == ['ut1', 'ut2', 'ut3']
    assert s['terminals'][2]['elevation_deg'] == 50.0
    assert len(s['gateways']) == len(s['pops']) == 2
    assert [t['gateway'] for t in s['terminals']] == ['gw1', 'gw1', 'gw2']
    assert {g['id'] for g in s['gateways']} == {'gw1', 'gw2'}


if __name__ == '__main__':
    tests = [(n, f) for n, f in list(globals().items()) if n.startswith('test_')]
    gagal = 0
    for nama, f in tests:
        try:
            f()
            print(f'PASS  {nama}')
        except Exception as e:
            gagal += 1
            print(f'FAIL  {nama}: {type(e).__name__}: {e}')
    print(f'\n{len(tests) - gagal}/{len(tests)} passed')
    sys.exit(bool(gagal))
