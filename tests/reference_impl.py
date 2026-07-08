"""
========================================================================
FROZEN — JANGAN PERNAH EDIT FILE INI.
========================================================================

Salinan BEKU logika greedy-topology + handover-selection, diekstraksi
VERBATIM dari controller.py SEBELUM refactor modul (§13.7 Step 3).

Tujuan: golden reference untuk tests/test_golden.py. Modul produksi
(topology.py, handover.py) yang dipakai controller & harness DIBANDINGKAN
dengan file ini. Jika suatu saat modul produksi "diperbaiki"/diubah dan
outputnya menyimpang dari salinan beku ini, golden test GAGAL → drift
tertangkap (mendiagnosis algoritma yang benar, §13.7).

Sumber ekstraksi (controller.py, versi 1055 baris):
- build_greedy_topology  ← bagian graph update_network_graph (b.789-898),
                            TANPA bagian TC.
- select_handover_points ← LANGKAH 1-3 calculate_handover_points (b.937-1011),
                            TANPA logging. self.* → parameter.

Konstanta di-inline dari controller.__init__:
  speed_of_light = 299792.458   (b.83)
  max_isl_distance_km = 2500.0  (b.84)
  min_elevation_deg = 25.0      (b.85)
  EGRESS_HYSTERESIS_KM = 15.0   (b.75)

DILARANG mengubah: urutan iterasi dict, sorting, degree-cap break/continue,
weight = jarak/c×1000, order-dependence greedy (subjek diagnosis Tahap 2).
"""

import networkx as nx


def build_greedy_topology(snapshot, dead_links=frozenset()):
    """VERBATIM bagian graph update_network_graph (tanpa TC). → nx.Graph."""
    speed_of_light = 299792.458
    max_isl_distance_km = 2500.0

    G = nx.Graph()

    for i in range(1, 16):
        G.add_node(f"s{i}")

    for s_id, data in snapshot['satellites'].items():
        trajectory = data['trajectory'][0]

        isl_distances = trajectory['isl_distance_km']
        valid_neighbours = {}
        for target_id, distance_km in isl_distances.items():
            if distance_km <= max_isl_distance_km:
                if ((s_id, target_id) not in dead_links and
                        (target_id, s_id) not in dead_links):
                    valid_neighbours[target_id] = distance_km

        closest_neighbours = sorted(valid_neighbours.items(), key=lambda item: item[1])[:3]

        for target_id, distance_km in closest_neighbours:
            # ── FIX ISL 3-LASER CONSTRAINT ───────────────────────
            if G.degree(s_id) >= 3:
                break
            if G.degree(target_id) >= 3:
                continue
            # ─────────────────────────────────────────────────────

            delay_isl_ms = (distance_km / speed_of_light) * 1000
            G.add_edge(s_id, target_id, weight=delay_isl_ms)

    return G


def select_handover_points(snapshot, G, state, is_port_alive=None):
    """VERBATIM LANGKAH 1-3 calculate_handover_points (tanpa logging). → dict.

    state: dict berisi 'active_egress_name' (hysteresis §6 LANGKAH 2).
    is_port_alive(sat_num, port): callable; None → anggap semua hidup (offline).
    """
    if is_port_alive is None:
        def is_port_alive(sat_num, port):
            return True

    min_elevation_deg = 25.0
    EGRESS_HYSTERESIS_KM = 15.0

    # ── LANGKAH 1: Ingress per-UT (elevasi) + egress shared (jarak GW)
    best_ingress_ut1 = best_ingress_ut1_name = None
    best_ingress_ut2 = best_ingress_ut2_name = None
    best_egress      = best_egress_name      = None
    highest_elev_ut1 = -1.0
    highest_elev_ut2 = -1.0
    shortest_gw_dist = float('inf')

    for s_id, data in snapshot['satellites'].items():
        trajectory = data['trajectory'][0]
        sat_num    = int(s_id[1:])
        sat_name   = data['name']

        # Ingress UT1: elevasi tertinggi dari Makassar (port 1 hidup)
        if is_port_alive(sat_num, 1):
            elev = trajectory['elevation_deg']
            if elev > highest_elev_ut1 and elev >= min_elevation_deg:
                highest_elev_ut1      = elev
                best_ingress_ut1      = s_id
                best_ingress_ut1_name = sat_name

        # Ingress UT2: elevasi tertinggi dari Pare-Pare (port 3 hidup)
        if is_port_alive(sat_num, 3):
            elev_ut2 = trajectory.get('elevation_ut2_deg', 0)
            if elev_ut2 > highest_elev_ut2 and elev_ut2 >= min_elevation_deg:
                highest_elev_ut2      = elev_ut2
                best_ingress_ut2      = s_id
                best_ingress_ut2_name = sat_name

        # Egress SHARED: jarak GW minimum (port 2 hidup)
        if is_port_alive(sat_num, 2):
            dist_gw = trajectory['distance_gw_km']
            if dist_gw < shortest_gw_dist:
                shortest_gw_dist = dist_gw
                best_egress      = s_id
                best_egress_name = sat_name

    # ── LANGKAH 2: Egress hysteresis (anti ping-pong) ────────────
    active_egress_name = state.get('active_egress_name')
    if (active_egress_name and
            best_egress_name != active_egress_name):
        active_slot = None
        for s_id, data in snapshot['satellites'].items():
            if data['name'] == active_egress_name:
                active_slot = s_id
                break
        if active_slot is not None:
            sat_num = int(active_slot[1:])
            if is_port_alive(sat_num, 2):
                old_dist = snapshot['satellites'][active_slot][
                    'trajectory'][0]['distance_gw_km']
                if old_dist - shortest_gw_dist < EGRESS_HYSTERESIS_KM:
                    best_egress      = active_slot
                    best_egress_name = active_egress_name
                    shortest_gw_dist = old_dist

    # ── LANGKAH 3: Path Dijkstra ingress→egress (graph satelit) ──
    def _path(ingress, egress):
        """Shortest path ingress→egress. [S] jika sama (bent-pipe)."""
        if not ingress or not egress:
            return None
        if ingress == egress:
            return [ingress]
        if not G.has_node(ingress) or not G.has_node(egress):
            return None
        try:
            return nx.shortest_path(G, source=ingress,
                                    target=egress, weight='weight')
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None

    sat_path_ut1 = _path(best_ingress_ut1, best_egress)
    sat_path_ut2 = _path(best_ingress_ut2, best_egress)

    return {
        'ingress_ut1':      best_ingress_ut1,
        'ingress_ut1_elev': highest_elev_ut1 if best_ingress_ut1 else None,
        'ingress_ut2':      best_ingress_ut2,
        'ingress_ut2_elev': highest_elev_ut2 if best_ingress_ut2 else None,
        'egress':           best_egress,
        'egress_gw_km':     shortest_gw_dist if best_egress else None,
        'path_ut1':         sat_path_ut1,
        'path_ut2':         sat_path_ut2,
    }
