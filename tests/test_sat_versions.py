"""test_sat_versions.py — klasifikasi versi, batas ISL, dan pemilihan egress.

Jalankan: ./env/bin/python3 tests/test_sat_versions.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import handover          # noqa: E402
import sat_versions      # noqa: E402
import topology          # noqa: E402


def snap(sats):
    """sats: {s_id: (elev_ut1, jarak_gw_km, {target: jarak})}."""
    return {'satellites': {s: {'name': s, 'trajectory': [{
        'elevation_deg': e, 'elevation_ut2_deg': 0, 'distance_gw_km': gw,
        'altitude_km': 550.0, 'isl_distance_km': isl}]}
        for s, (e, gw, isl) in sats.items()}}


def test_classify():
    c = sat_versions.classify
    assert c('STARLINK-1008', '2019-074B') == 'v1.0'
    assert c('STARLINK-2400', '2021-044A') == 'v1.0'
    assert c('STARLINK-3000', '2021-059A') == 'v1.5'
    assert c('STARLINK-30100', '2023-026A') == 'v2mini'
    assert c('STARLINK-11072 [DTC]', '2024-002A') == 'v2mini'
    assert c('STARLINK-40001') == 'v3'
    assert c('STARLINK-3000') is None
    assert sat_versions.cap_of('STARLINK-3000', table={}) == 3   # tak dikenal


def test_no_isl_for_v10_and_cap_respected():
    hub = {f's{i}': 100.0 * i for i in range(2, 10)}
    s = snap({'s1': (50, 900, hub),
              **{t: (30, 900, {'s1': d}) for t, d in hub.items()}})
    g = topology.build_greedy_topology(s, caps={'s1': 6, 's2': 0})
    assert g.degree('s2') == 0
    assert g.degree('s1') == 6, g.degree('s1')
    assert topology.build_greedy_topology(s, caps={'s1': 0}).degree('s1') == 0


def test_v10_is_not_shared_egress_but_can_bent_pipe():
    # s1 (tanpa ISL) paling dekat GW; s2 dan s3 ber-ISL.
    s = snap({'s1': (80, 600, {}), 's2': (30, 900, {'s3': 500}),
              's3': (40, 700, {'s2': 500})})
    caps = {'s1': 0, 's2': 3, 's3': 3}
    g = topology.build_greedy_topology(s, caps=caps)
    r = handover.select_handover_points(s, g, {}, caps=caps)
    assert r['egress'] == 's3' and r['ingress_ut1'] == 's1'
    assert r['path_ut1'] == ['s1']                # bent-pipe lewat s1 sendiri
    # tanpa caps: perilaku lama, s1 menjadi egress shared
    assert handover.select_handover_points(s, g, {})['egress'] == 's1'


def test_v10_ingress_below_gw_horizon_has_no_route():
    s = snap({'s1': (80, 2000, {}), 's2': (30, 700, {})})
    r = handover.select_handover_points(s, topology.build_greedy_topology(s), {},
                                        caps={'s1': 0, 's2': 3})
    assert r['path_ut1'] is None, r['path_ut1']


def test_gw_elevation():
    assert abs(handover.gw_elevation_deg(
        {'distance_gw_km': 550.0, 'altitude_km': 550.0}) - 90) < 0.1


def test_omm_loader():
    try:
        from skyfield.api import load
    except ImportError:
        return
    import tempfile
    import find_satellites
    row = ('OBJECT_NAME,OBJECT_ID,EPOCH,MEAN_MOTION,ECCENTRICITY,INCLINATION,'
           'RA_OF_ASC_NODE,ARG_OF_PERICENTER,MEAN_ANOMALY,EPHEMERIS_TYPE,'
           'CLASSIFICATION_TYPE,NORAD_CAT_ID,ELEMENT_SET_NO,REV_AT_EPOCH,BSTAR,'
           'MEAN_MOTION_DOT,MEAN_MOTION_DDOT\n'
           'STARLINK-99999,2026-200A,2026-12-01T00:00:00.000000,15.06,0.0001,'
           '43.0,10.0,20.0,30.0,0,U,123456,999,100,0.0001,0.00001,0\n')
    with tempfile.NamedTemporaryFile('w', suffix='.csv', delete=False) as f:
        f.write(row)
    try:
        sats = find_satellites.load_omm(f.name, load.timescale())
        assert sats[0].name == 'STARLINK-99999'
        assert sats[0].model.satnum == 123456      # > batas 5 digit TLE
        assert sat_versions.read_elements(f.name) == [('STARLINK-99999', '2026-200A')]
    finally:
        os.remove(f.name)


def _main():
    tests = [v for k, v in globals().items() if k.startswith('test_')]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f'PASS  {fn.__name__}')
        except AssertionError as e:
            failed += 1
            print(f'FAIL  {fn.__name__}: {e}')
    print(f'\n{len(tests) - failed}/{len(tests)} passed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(_main())
