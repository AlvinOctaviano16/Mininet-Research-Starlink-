from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import json
import os
import time

app = FastAPI(title="Starlink SDN API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Konstanta TTL ────────────────────────────────────────────────────────────
# CHANGE ①: TTL diubah dari 15 → 5 detik.
# Controller kini menulis state setiap ~1 detik (simulation loop).
# Formula TTL = 3× interval penulisan untuk toleransi jitter/load spike.
# 5 detik = window aman sebelum dianggap controller sudah mati.
CONTROLLER_STATE_TTL_SECONDS = 5


@app.get("/api/satellites")
def get_satellites():
    file_path = "mesh_ephemeris_dynamic.json"

    if os.path.exists(file_path):
        try:
            with open(file_path, "r") as f:
                data = json.load(f)
            return data
        except Exception as e:
            return {"status": "error", "message": f"Gagal membaca file: {str(e)}"}
    else:
        return {"status": "waiting", "message": "File JSON belum tersedia. Jalankan find_satellite.py"}


@app.get("/")
def read_root():
    return {"status": "online", "message": "Starlink API Server is running!"}


@app.get("/api/state")
def get_controller_state():
    """
    Mengembalikan kondisi aktual dari controller Mininet.

    TTL check — jika file lebih tua dari CONTROLLER_STATE_TTL_SECONDS,
    kembalikan status 'offline' meskipun file masih ada di disk.
    Ini mencegah HTML menampilkan data stale setelah controller.py
    dan topo.py dimatikan.
    """
    file_path = "controller_state.json"

    if not os.path.exists(file_path):
        # File belum pernah dibuat sama sekali
        return {"status": "offline", "message": "Controller belum menulis state"}

    # ── TTL CHECK ────────────────────────────────────────────────────────────
    # Bandingkan waktu modifikasi file dengan waktu sekarang.
    # Controller menulis atomic setiap ~1 detik. Jika sudah > 5 detik
    # tidak diperbarui → controller pasti sudah mati.
    file_age_seconds = time.time() - os.path.getmtime(file_path)
    if file_age_seconds > CONTROLLER_STATE_TTL_SECONDS:
        return {
            "status": "offline",
            "message": f"Controller tidak aktif (data terakhir {file_age_seconds:.0f} detik yang lalu)"
        }
    # ────────────────────────────────────────────────────────────────────────

    try:
        with open(file_path, "r") as f:
            data = json.load(f)

        # Pastikan field 'status' selalu ada agar HTML bisa membedakannya.
        if "status" not in data:
            data["status"] = "online"

        return data

    except Exception as e:
        return {"status": "error", "message": str(e)}