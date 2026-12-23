"""handover.py — Pemilihan ingress/egress + path (LANGKAH 1-3, §6).

SATU sumber kebenaran (§13.7): dipakai controller (via wrapper
calculate_handover_points) DAN harness offline. Ekstraksi VERBATIM LANGKAH 1-3
calculate_handover_points — TANPA logging & TANPA flow install/state update
(itu tetap di controller).

- LANGKAH 1: ingress per-UT = satelit elevasi tertinggi ≥25° (port hidup);
             egress shared = satelit jarak-GW minimum (port 2 hidup).
- LANGKAH 2: hysteresis egress 15 km (pakai state['active_egress_name']).
- LANGKAH 3: path = nx.shortest_path(ingress→egress) di graph satelit murni.

Golden test menjaga modul ini identik dengan tests/reference_impl.py.
"""

import math

import networkx as nx

import constellation as C

# Konstanta di-inline dari controller.__init__ (b.75, b.85).
MIN_ELEVATION_DEG    = 25.0
EGRESS_HYSTERESIS_KM = 15.0
EARTH_RADIUS_KM      = 6371.0


def gw_elevation_deg(trajectory, kolom='distance_gw_km'):
    """Elevasi satelit dilihat dari gateway (bumi bola), dari jarak miring & tinggi."""
    d = trajectory[kolom]
    r = EARTH_RADIUS_KM + trajectory['altitude_km']
    x = (r * r - EARTH_RADIUS_KM ** 2 - d * d) / (2 * EARTH_RADIUS_KM * d)
    return math.degrees(math.asin(max(-1.0, min(1.0, x))))


def select_handover_points(snapshot, G, state, is_port_alive=None, caps=None,
                           dish_ok=None):
    """Pilih ingress/egress + path untuk satu tick. → dict.

    snapshot      : dict ephemeris (satu tick).
    G             : nx.Graph topologi ISL (dari build_greedy_topology).
    state         : dict; membawa 'active_egress_name' (hysteresis antar tick).
    is_port_alive : callable(sat_num, port) -> bool; None → semua hidup (offline).
                    Controller memasok cek datapath nyata via dead_ports.

    caps          : {s_id: batas ISL}; None = semua satelit ber-ISL. Satelit
                    tanpa ISL (batas 0) tidak jadi egress shared; bila jadi
                    ingress ia melayani bent-pipe (path [ingress]) selama
                    elevasinya dari GW >= 25 derajat.

    dish_ok       : callable(n, trajectory) -> bool dari dish.py; satelit di luar
                    bidang pandang dish ke-n tidak jadi ingress. None = tanpa
                    batas. Egress (ground station) tidak terpengaruh.

    Return dict: ingress_ut1, ingress_ut1_elev, ingress_ut2, ingress_ut2_elev,
                 egress, egress_gw_km, path_ut1, path_ut2.
    """
    if is_port_alive is None:
        def is_port_alive(sat_num, port):
            return True

    if caps is not None:
        alive = is_port_alive

        def is_port_alive(sat_num, port):
            if port == 2 and caps.get(f's{sat_num}', 3) == 0:
                return False
            return alive(sat_num, port)
        port_gw_alive = alive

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
            if (elev > highest_elev_ut1 and elev >= MIN_ELEVATION_DEG
                    and (dish_ok is None or dish_ok(1, trajectory))):
                highest_elev_ut1      = elev
                best_ingress_ut1      = s_id
                best_ingress_ut1_name = sat_name

        # Ingress UT2: elevasi tertinggi dari Pare-Pare (port 3 hidup)
        if is_port_alive(sat_num, 3):
            elev_ut2 = trajectory.get('elevation_ut2_deg', 0)
            if (elev_ut2 > highest_elev_ut2 and elev_ut2 >= MIN_ELEVATION_DEG
                    and (dish_ok is None or dish_ok(2, trajectory))):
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
        if ingress and caps is not None and caps.get(ingress, 3) == 0:
            traj = snapshot['satellites'][ingress]['trajectory'][0]
            if (port_gw_alive(int(ingress[1:]), 2)
                    and gw_elevation_deg(traj) >= MIN_ELEVATION_DEG):
                return [ingress]
            return None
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


# ── Mode tiga dish (skenario A) ──────────────────────────────────────────────
# Beda dari aturan dua dish di atas: tidak ada egress bersama yang sengaja
# dipisah dari ingress. Tiap dish turun lewat ground station WILAYAHNYA; bila
# satelit ingress terlihat dari ground station itu, turun langsung tanpa ISL.
DISH_TIGA = {1: ('elevation_deg', C.PORT_UT1, 1),        # kolom, port satelit, wilayah
             2: ('elevation_ut2_deg', C.PORT_UT2, 1),
             3: ('elevation_ut3_deg', C.PORT_UT3, 2)}
GS_TIGA = {1: ('distance_gw_km', C.PORT_GW),             # kolom jarak, port satelit
           2: ('distance_gw2_km', C.PORT_GW2)}


def pilih_per_wilayah(snapshot, G, state, is_port_alive=None, caps=None,
                      dish_ok=None):
    """Ingress, egress, dan path tiap dish untuk satu tick.

    state: {'egress_name': {wilayah: nama satelit}} untuk hysteresis egress
    cadangan (dipakai hanya bila ingress tidak terlihat dari ground station).

    Return {'dish': {n: {'ingress', 'elev', 'path'}},
            'egress_wilayah': {wilayah: s_id cadangan atau None}}.
    """
    if is_port_alive is None:
        def is_port_alive(sat_num, port):
            return True

    satelit = snapshot['satellites']
    lama = state.get('egress_name', {})

    def terlihat_gs(s_id, w):
        kolom, port = GS_TIGA[w]
        return (is_port_alive(int(s_id[1:]), port)
                and gw_elevation_deg(satelit[s_id]['trajectory'][0], kolom)
                >= MIN_ELEVATION_DEG)

    cadangan = {}
    for w, (kolom, _port) in GS_TIGA.items():
        jarak = {s: d['trajectory'][0][kolom] for s, d in satelit.items()
                 if C.wilayah(int(s[1:])) == w
                 and (caps is None or caps.get(s, 3) > 0)
                 and terlihat_gs(s, w)}
        pilih = min(jarak, key=jarak.get, default=None)
        sebelum = next((s for s in jarak if satelit[s]['name'] == lama.get(w)), None)
        if sebelum and jarak[sebelum] - jarak[pilih] < EGRESS_HYSTERESIS_KM:
            pilih = sebelum
        cadangan[w] = pilih

    hasil = {}
    for n, (kolom, port, w) in DISH_TIGA.items():
        ingress, tertinggi = None, -1.0
        for s_id, data in satelit.items():
            trajectory = data['trajectory'][0]
            nomor = int(s_id[1:])
            if C.wilayah(nomor) != w or not is_port_alive(nomor, port):
                continue
            elev = trajectory.get(kolom, 0.0)
            if (elev > tertinggi and elev >= MIN_ELEVATION_DEG
                    and (dish_ok is None or dish_ok(n, trajectory))):
                ingress, tertinggi = s_id, elev

        path = None
        if ingress and terlihat_gs(ingress, w):
            path = [ingress]
        elif (ingress and cadangan[w]
              and (caps is None or caps.get(ingress, 3) > 0)
              and G.has_node(ingress) and G.has_node(cadangan[w])):
            try:
                path = nx.shortest_path(G, source=ingress, target=cadangan[w],
                                        weight='weight')
            except nx.NetworkXNoPath:
                pass
        hasil[n] = {'ingress': ingress,
                    'elev': tertinggi if ingress else None,
                    'path': path}

    return {'dish': hasil, 'egress_wilayah': cadangan}
