"""test_constellation.py — penomoran turunan tidak bentrok pada berbagai N.

Jalankan: ./env/bin/python3 tests/test_constellation.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import constellation as C  # noqa: E402


def test_legacy_numbering():
    assert C.antenna_dpids(15) == (16, 17, 18)
    assert (C.isl_port(1), C.isl_port(15), C.ant_port(15)) == (4, 18, 16)


def test_no_collision():
    for n in (15, 25, 40, 60):
        assert not any(C.is_sat(d, n) for d in C.antenna_dpids(n))
        ports = [C.isl_port(t) for t in C.sat_nums(n)]
        assert len(set(ports)) == n and not set(ports) & {1, 2, 3}
        assert len(C.sat_ids(n)) == n


def test_relay_legacy_rule_unchanged_at_15():
    assert C.relay_affected('s1-eth4', 15)
    assert not C.relay_affected('s1-eth12', 15)     # celah lama, dipertahankan
    assert C.relay_affected('s18-eth4', 15)         # idem


def test_relay_only_isl_for_other_sizes():
    for p in (4, 12, 19, 25, 43):
        assert C.relay_affected(f's1-eth{p}', 40), p
    for iface in ('s1-eth1', 's1-eth2', 's1-eth3', 's41-eth5', 's43-eth9'):
        assert not C.relay_affected(iface, 40), iface


def test_default_follows_n_sat():
    old = C.N_SAT
    try:
        C.N_SAT = 40
        assert C.antenna_dpids() == (41, 42, 43) and C.sat_ids()[-1] == 's40'
    finally:
        C.N_SAT = old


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
