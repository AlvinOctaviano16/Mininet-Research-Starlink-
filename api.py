"""api.py — REST API dashboard simulator (hanya membaca file, tidak menulis).

  GET /api/satellites   posisi satelit dari find_satellites.py
  GET /api/state        rute dan kondisi jaringan dari controller.py
  GET /api/snapshot     keduanya dalam satu respons, plus status tiap proses

Jalankan: uvicorn api:app --host 127.0.0.1 --port 8080
"""
import json
import os
import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import dish
import sat_versions

app = FastAPI(title="Starlink SDN API")

# Tanpa allow_credentials: browser menolak kombinasi itu dengan origin "*".
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Absolut, agar tidak bergantung pada direktori tempat uvicorn dijalankan.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EPHEMERIS_FILE = os.path.join(BASE_DIR, "mesh_ephemeris_dynamic.json")
CONTROLLER_STATE = os.path.join(BASE_DIR, "controller_state.json")
CONTROLLER_HEARTBEAT = os.path.join(BASE_DIR, "controller_heartbeat.json")

# Radar dan controller menulis tiap ~1 detik; lebih tua dari ini = berhenti.
TTL_SECONDS = 5

# id: (elevasi, jarak, field ingress, field egress, field rute)
TERMINAL_FIELDS = {
    1: ("elevation_deg", "distance_user_km",
        "ingress", "egress_ut1", "active_route"),
    2: ("elevation_ut2_deg", "distance_ut2_km",
        "ingress_ut2", "egress_ut2", "active_route_ut2"),
    3: ("elevation_ut3_deg", "distance_ut3_km",
        "ingress_ut3", "egress_ut3", "active_route_ut3"),
}
TERMINAL_NAMES = {False: {1: "Bulukumba", 2: "Pare-Pare"},
                  True: {1: "Gowa", 2: "Pare-Pare", 3: "Penang"}}
TERMINAL_GATEWAY = {1: "gw1", 2: "gw1", 3: "gw2"}      # sesuai pop_routing.WILAYAH_DISH
GATEWAY_NAMES = {1: "Makassar", 2: "Malaysia"}
POP_NAMES = {1: "Surabaya", 2: "Malaysia"}

_versions = (None, {})      # (mtime, isi satellite_versions.json)


def _read(path):
    """→ (isi, umur detik, pesan galat). isi None bila tidak ada atau rusak."""
    try:
        with open(path) as f:
            age = time.time() - os.fstat(f.fileno()).st_mtime
            return json.load(f), age, None
    except FileNotFoundError:
        return None, None, None
    except (OSError, ValueError) as e:
        return None, None, str(e)


def _version_table():
    """Tabel versi, dimuat ulang bila radar memperbaruinya."""
    global _versions
    try:
        mtime = os.path.getmtime(sat_versions.TABLE_PATH)
    except OSError:
        return {}
    if _versions[0] != mtime:
        _versions = (mtime, sat_versions.load_table())
    return _versions[1]


def _radar():
    """→ (mesh atau None, {status, age_seconds, message})."""
    mesh, age, error = _read(EPHEMERIS_FILE)
    if error:
        return None, {"status": "error", "age_seconds": None,
                      "message": f"Gagal membaca file: {error}"}
    if mesh is None:
        return None, {"status": "waiting", "age_seconds": None,
                      "message": "File JSON belum tersedia. Jalankan find_satellites.py"}
    if age > TTL_SECONDS:
        return mesh, {"status": "waiting", "age_seconds": round(age, 1),
                      "message": f"Data satelit tidak diperbarui ({age:.0f} detik "
                                 f"yang lalu). Pastikan find_satellites.py berjalan."}
    return mesh, {"status": "online", "age_seconds": round(age, 1), "message": None}


def _controller():
    """→ (state atau None, {status, age_seconds, message}).

    Hidup = heartbeat ATAU state masih baru. State berhenti ditulis saat data
    radar diam, jadi umur state saja tidak membuktikan controller mati.
    """
    state, age, error = _read(CONTROLLER_STATE)
    if error:
        return None, {"status": "error", "age_seconds": None, "message": error}
    beat, beat_age, _ = _read(CONTROLLER_HEARTBEAT)
    beating = beat is not None and beat_age <= TTL_SECONDS

    if beating and not beat.get("state_written"):
        # State di disk, bila ada, milik controller yang sebelumnya.
        return None, {"status": "waiting", "age_seconds": None,
                      "message": "Controller hidup, menunggu data radar"}
    if state is None:
        return None, {"status": "offline", "age_seconds": None,
                      "message": "Controller belum menulis state"}
    if not beating and age > TTL_SECONDS:
        return state, {"status": "offline", "age_seconds": round(age, 1),
                       "message": f"Controller tidak aktif "
                                  f"(data terakhir {age:.0f} detik yang lalu)"}
    return state, {"status": "online", "age_seconds": round(age, 1), "message": None}


def _terminals(mesh, state, three_dish):
    satellites = (mesh or {}).get("satellites", {})
    names = (state or {}).get("slot_names", {})
    locations = dish.LOKASI_TIGA if three_dish else dish.LOKASI
    result = []
    for n, (lat, lon) in locations.items():
        elev_key, dist_key, ingress_key, egress_key, path_key = TERMINAL_FIELDS[n]
        path = (state or {}).get(path_key) or []
        ingress = (state or {}).get(ingress_key) if path else None
        entry = satellites.get(ingress)
        # Slot bisa sudah berisi satelit lain di mesh yang lebih baru.
        if entry and names.get(ingress, entry["name"]) != entry["name"]:
            entry = None
        now = entry["trajectory"][0] if entry else {}
        result.append({
            "id": f"ut{n}", "name": TERMINAL_NAMES[three_dish][n],
            "lat": lat, "lon": lon, "gateway": TERMINAL_GATEWAY[n],
            "ingress": ingress, "ingress_name": names.get(ingress),
            "egress": (state or {}).get(egress_key) if path else None,
            "path": path,
            "elevation_deg": now.get(elev_key),
            "distance_km": now.get(dist_key),
        })
    return result


def _sites(prefix, names, locations, three_dish):
    return [{"id": f"{prefix}{n}", "name": names[n], "lat": lat, "lon": lon}
            for n, (lat, lon) in locations.items() if three_dish or n == 1]


@app.get("/")
def read_root():
    return {"status": "online", "message": "Starlink API Server is running!"}


@app.get("/api/satellites")
def get_satellites():
    """Mesh apa adanya, atau {status, message} bila tidak ada atau basi."""
    mesh, info = _radar()
    if info["status"] != "online":
        return {"status": info["status"], "message": info["message"]}
    return mesh


@app.get("/api/state")
def get_controller_state():
    """State controller, atau {status, message} bila controller tidak aktif."""
    state, info = _controller()
    if info["status"] != "online":
        # Frontend lama hanya mengenal 'offline' dan 'error'.
        status = "error" if info["status"] == "error" else "offline"
        return {"status": status, "message": info["message"]}
    state.setdefault("status", "online")
    try:
        if os.path.getmtime(CONTROLLER_STATE) < os.path.getmtime(EPHEMERIS_FILE) - 2.0:
            state["state_stale"] = True
    except OSError:
        pass
    return state


@app.get("/api/snapshot")
def get_snapshot():
    """Satelit dan state dalam satu respons.

    Data terakhir tetap dikirim saat sebuah proses berhenti; lihat `radar` dan
    `controller` untuk statusnya. `in_sync` true bila state dihitung dari tick
    mesh yang sama; null bila salah satunya tidak punya nomor tick.
    """
    state, controller = _controller()
    mesh, radar = _radar()
    # Mesh dibaca SETELAH state: state tidak pernah lebih baru dari mesh.
    three_dish = bool((state or {}).get("tiga_dish")) or any(
        "elevation_ut3_deg" in s["trajectory"][0]
        for s in (mesh or {}).get("satellites", {}).values())

    tick, session = (mesh or {}).get("tick"), (mesh or {}).get("session_id")
    state_tick = (state or {}).get("mesh_tick")
    in_sync = None
    if tick is not None and state_tick is not None:
        in_sync = (tick, session) == (state_tick, state.get("mesh_session_id"))

    uniform = (state or {}).get("isl_model") == "uniform"
    table = _version_table()
    satellites = {}
    for s_id, data in (mesh or {}).get("satellites", {}).items():
        satellites[s_id] = {
            **data,
            "version": sat_versions.version_of(data["name"], table),
            "isl_max": 3 if uniform else sat_versions.cap_of(data["name"], table),
        }

    return {
        "server_time": time.time(),
        "session_id": session,
        "tick": tick,
        "timestamp_wita": (mesh or {}).get("timestamp_wita"),
        "in_sync": in_sync,
        "radar": radar,
        "controller": {**controller, "mesh_tick": state_tick,
                       "started_at": (state or {}).get("controller_started_at")},
        "mode": "tiga-dish" if three_dish else "dua-dish",
        "satellites": satellites,
        "terminals": _terminals(mesh, state, three_dish),
        "gateways": _sites("gw", GATEWAY_NAMES, dish.GS_LOKASI, three_dish),
        "pops": _sites("pop", POP_NAMES, dish.POP_LOKASI, three_dish),
        "network": state and {k: state.get(k) for k in (
            "routing_mode", "active_isl_edges", "active_nodes", "dead_links",
            "dead_ports", "handover_transient", "handover_type", "isl_model",
            "dish")},
        "handover_events": (state or {}).get("handover_events", []),
    }
