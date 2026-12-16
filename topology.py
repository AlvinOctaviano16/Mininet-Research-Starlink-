"""topology.py — Konstruksi topologi ISL greedy (3-NN, degree-cap 3, ≤2500 km).

SATU sumber kebenaran (§13.7): dipakai harness offline (replay_harness.py) —
dan disiapkan agar controller bisa memakainya di Tahap 3+ (saat emulator perlu
swap algoritma). Ekstraksi VERBATIM dari controller.update_network_graph
(bagian graph, TANPA bagian TC).

Semantik HARUS identik persis dengan controller: urutan iterasi dict, sorting,
degree-cap break/continue, weight = jarak/c×1000 ms. DILARANG "memperbaiki"
order-dependence / menambah hysteresis — bug itu SUBJEK DIAGNOSIS Tahap 2,
bukan target perbaikan. Golden test (tests/test_golden.py) menjaga modul ini
tetap identik dengan tests/reference_impl.py (salinan beku).
"""

import networkx as nx

import constellation

# Konstanta di-inline dari controller.__init__ (b.83-84).
SPEED_OF_LIGHT_KMS   = 299792.458
MAX_ISL_DISTANCE_KM  = 2500.0


def build_greedy_topology(snapshot, dead_links=frozenset(), caps=None):
    """Bangun graph ISL greedy dari satu snapshot ephemeris. → nx.Graph.

    snapshot   : dict ephemeris (satu tick) — struktur mesh_ephemeris_dynamic.json.
    dead_links : set pasangan (s_id, target_id) yang di-skip (link mati).
    caps       : {s_id: batas ISL} per versi satelit; None = 3 untuk semua.

    Node = s1..sN (SELALU; N dari constellation.py). Edge = 3 tetangga terdekat per satelit
    ≤2500 km, degree-cap 3, weight = delay ms.
    """
    G = nx.Graph()

    for s_name in constellation.sat_ids():
        G.add_node(s_name)

    for s_id, data in snapshot['satellites'].items():
        trajectory = data['trajectory'][0]

        isl_distances = trajectory['isl_distance_km']
        cap = 3 if caps is None else caps.get(s_id, 3)
        valid_neighbours = {}
        for target_id, distance_km in isl_distances.items():
            if caps is not None and caps.get(target_id, 3) == 0:
                continue                      # tetangga tanpa terminal laser
            if distance_km <= MAX_ISL_DISTANCE_KM:
                if ((s_id, target_id) not in dead_links and
                        (target_id, s_id) not in dead_links):
                    valid_neighbours[target_id] = distance_km

        closest_neighbours = sorted(valid_neighbours.items(), key=lambda item: item[1])[:cap]

        for target_id, distance_km in closest_neighbours:
            # ── FIX ISL 3-LASER CONSTRAINT ───────────────────────
            if G.degree(s_id) >= cap:
                break
            if G.degree(target_id) >= (3 if caps is None else caps.get(target_id, 3)):
                continue
            # ─────────────────────────────────────────────────────

            delay_isl_ms = (distance_km / SPEED_OF_LIGHT_KMS) * 1000
            G.add_edge(s_id, target_id, weight=delay_isl_ms)

    return G
