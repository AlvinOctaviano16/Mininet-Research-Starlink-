"""test_golden.py — Modul produksi (topology.py, handover.py) HARUS identik
dengan salinan beku tests/reference_impl.py untuk semua fixture (§13.7 Step 4).

Menjaga: jika suatu saat modul produksi diubah dan menyimpang dari algoritma
beku, test ini GAGAL (drift tertangkap).

Jalankan:
  ./env/bin/python3 tests/test_golden.py        (standalone, tanpa pytest)
  pytest tests/test_golden.py                    (bila pytest terpasang)
"""

import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)    # topology.py, handover.py
sys.path.insert(0, HERE)    # reference_impl.py

import constellation       # noqa: E402
constellation.N_SAT = 15   # fixture & reference_impl beku berukuran 15 slot
import topology            # noqa: E402
import handover            # noqa: E402
import reference_impl as ref  # noqa: E402


def _fixtures():
    fx = sorted(glob.glob(os.path.join(HERE, 'fixtures', 'snapshot_*.json')))
    assert fx, "fixtures tidak ditemukan"
    return fx


def _load(path):
    with open(path) as f:
        return json.load(f)


def _edge_map(G):
    """{frozenset({u,v}): weight} — bandingkan edge set + weight secara undirected."""
    return {frozenset((u, v)): d['weight'] for u, v, d in G.edges(data=True)}


def test_graph_matches_reference():
    """topology.build_greedy_topology == reference (node set, edge set, weight)."""
    for p in _fixtures():
        snap = _load(p)
        Gm = topology.build_greedy_topology(snap)
        Gr = ref.build_greedy_topology(snap)
        assert set(Gm.nodes()) == set(Gr.nodes()), f"nodes beda @ {p}"
        assert _edge_map(Gm) == _edge_map(Gr), f"edges/weight beda @ {p}"


def test_graph_matches_reference_with_dead_links():
    """Konsistensi juga saat ada dead_links (skip link tertentu)."""
    for p in _fixtures():
        snap = _load(p)
        # matikan satu pasangan yang kemungkinan terpilih (s1<->s2) sbg contoh
        dead = frozenset({('s1', 's2')})
        Gm = topology.build_greedy_topology(snap, dead_links=dead)
        Gr = ref.build_greedy_topology(snap, dead_links=dead)
        assert _edge_map(Gm) == _edge_map(Gr), f"edges beda (dead_links) @ {p}"
        assert frozenset(('s1', 's2')) not in _edge_map(Gm), f"dead link masih ada @ {p}"


def test_handover_matches_reference():
    """handover.select_handover_points == reference (semua field), state kosong."""
    for p in _fixtures():
        snap = _load(p)
        G = topology.build_greedy_topology(snap)
        dm = handover.select_handover_points(snap, G, {'active_egress_name': None})
        dr = ref.select_handover_points(snap, G, {'active_egress_name': None})
        assert dm == dr, f"handover dict beda @ {p}\n mod={dm}\n ref={dr}"


def test_handover_hysteresis_sequential_ticks():
    """State hysteresis terbawa antar tick berurutan → modul tetap == reference.

    Iterasi pasangan fixture berurutan; egress tick-N jadi active_egress_name
    tick-(N+1) → jalur hysteresis (LANGKAH 2) teruji.
    """
    fx = _fixtures()
    prev_egress_name = None
    for p in fx:
        snap = _load(p)
        Gm = topology.build_greedy_topology(snap)
        Gr = ref.build_greedy_topology(snap)
        state = {'active_egress_name': prev_egress_name}
        dm = handover.select_handover_points(snap, Gm, dict(state))
        dr = ref.select_handover_points(snap, Gr, dict(state))
        assert dm == dr, f"handover(hysteresis) beda @ {p}\n mod={dm}\n ref={dr}"
        # bawa egress (nama) ke tick berikutnya
        egr = dm['egress']
        prev_egress_name = snap['satellites'][egr]['name'] if egr else None


def _main():
    tests = [
        test_graph_matches_reference,
        test_graph_matches_reference_with_dead_links,
        test_handover_matches_reference,
        test_handover_hysteresis_sequential_ticks,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS  {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(_main())
