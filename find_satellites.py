#/home/octaviano16/Documents/Starlink-Research/mininet-implementation/find_satellites.py

from datetime import datetime, timezone, timedelta
import argparse
import csv
import hashlib
import json
import math
import os
import subprocess
import sys
import time

import constellation
import dish
import sat_versions

SLOT_STATE_FILE = "slot_assignment_state.json"
SESSION_FILE    = "radar_session.json"   # token sesi radar (§15.10)


def _write_session_marker(mode):
    """Tulis token sesi baru ke radar_session.json TIAP find_satellites START.

    Controller membaca file ini; token berubah → controller reset state routing
    in-memory (§15.10) → tiap run mulai bersih tanpa carry-over dari run lalu.
    File TERPISAH dari mesh → skema trace TIDAK berubah (determinisme aman).
    Atomic (tmp + os.replace)."""
    marker = {"session_id": time.time(), "mode": mode, "pid": os.getpid()}
    tmp = SESSION_FILE + ".tmp"
    with open(tmp, 'w') as f:
        json.dump(marker, f)
    os.replace(tmp, SESSION_FILE)
    print(f"   [SESSION] Token sesi baru ({mode}) → {SESSION_FILE} "
          f"(id={marker['session_id']:.3f})")
    return marker["session_id"]

# WITA (UTC+8) untuk timestamp ISO8601 lengkap (tanggal+timezone) di trace
# manifest — menambal kelemahan timestamp_wita snapshot yang hanya HH:MM:SS
# tanpa tanggal (§13.3).
WITA_TZ = timezone(timedelta(hours=8))


# ─────────────────────────────────────────────────────────────────────────
# Helper record/replay (§13) — TIDAK menyentuh logika live.
# ─────────────────────────────────────────────────────────────────────────

def _git_commit():
    """`git rev-parse HEAD`; None jika gagal (di luar repo, git tak ada, dll)."""
    try:
        out = subprocess.run(
            ['git', 'rev-parse', 'HEAD'],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()
    except Exception:
        return None


def _sha256_and_lines(path):
    """Kembalikan (sha256_hex, jumlah_baris) file, dibaca sekali (streaming)."""
    h = hashlib.sha256()
    nlines = 0
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
            nlines += chunk.count(b'\n')
    return h.hexdigest(), nlines


def _ground_manifest():
    """Koordinat darat untuk manifest trace, menurut mode."""
    ground = {"ut1": list(dish.lokasi(1)), "ut2": list(dish.lokasi(2)),
              "gw": list(dish.GS_LOKASI[1])}
    if constellation.TIGA_DISH:
        ground["ut3"] = list(dish.lokasi(3))
        ground["gw2"] = list(dish.GS_LOKASI[2])
    return ground


def perbarui_slot(slot_assignment, slot_ids, visible_sats, margin_deg):
    """Sticky slot + preemption (Langkah A-C) untuk satu kelompok slot.

    visible_sats: kandidat kelompok ini, terurut elev_best menurun. Slot di luar
    slot_ids tidak disentuh (mode tiga dish memanggil ini sekali per wilayah).
    """
    visible_by_name = {item['name']: item for item in visible_sats}
    kelompok = set(slot_ids)

    # Langkah A: Hapus slot yang satelitnya sudah tenggelam (< 25 derajat)
    for s_id in list(slot_assignment.keys()):
        if s_id in kelompok and slot_assignment[s_id] not in visible_by_name:
            print(f"   [SLOT] {s_id} kosong — {slot_assignment[s_id]} di bawah horizon")
            del slot_assignment[s_id]

    # Kumpulkan status saat ini
    assigned_names = {name for s_id, name in slot_assignment.items() if s_id in kelompok}
    unassigned = [item for item in visible_sats if item['name'] not in assigned_names]

    # Langkah B: Isi slot yang kosong secara natural terlebih dahulu
    empty_slots = sorted(
        [s for s in slot_ids if s not in slot_assignment],
        key=lambda x: int(x[1:])
    )

    while empty_slots and unassigned:
        s_id = empty_slots.pop(0)
        best_new = unassigned.pop(0)
        slot_assignment[s_id] = best_new['name']
        assigned_names.add(best_new['name'])
        print(f"   [SLOT] {s_id} ← {best_new['name']} (Masuk slot kosong, elev_best: {best_new['elev_best']:.1f}°)")

    # Langkah C: PREEMPTION LOGIC (Menggusur satelit yang mulai menjauh)
    # Selama masih ada kandidat satelit unassigned, kita cek apakah ada yang
    # kemampuannya jauh melampaui satelit terburuk yang sedang memegang slot.
    swap_occurred = True
    while swap_occurred and unassigned:
        swap_occurred = False

        # Cari satelit dengan performa paling buruk (elevasi terendah) di slot saat ini
        assigned_items = [(s_id, visible_by_name[sat_name])
                          for s_id, sat_name in slot_assignment.items()
                          if s_id in kelompok]
        assigned_items.sort(key=lambda x: x[1]['elev_best'])
        worst_s_id, worst_item = assigned_items[0]

        # Kandidat terbaik yang belum dapat slot
        best_unassigned = unassigned[0]

        # Cek apakah kandidat baru mengalahkan satelit terburuk + margin hysteresis
        # ── Masalah 2 FIX: bandingkan elev_best (adil UT1 & UT2) ──
        if best_unassigned['elev_best'] > (worst_item['elev_best'] + margin_deg):
            print(f"   [HANDOVER] {worst_s_id}: {worst_item['name']} ({worst_item['elev_best']:.1f}°) DIGUSUR oleh {best_unassigned['name']} ({best_unassigned['elev_best']:.1f}°)")

            # Lakukan transisi
            slot_assignment[worst_s_id] = best_unassigned['name']
            assigned_names.remove(worst_item['name'])
            assigned_names.add(best_unassigned['name'])

            unassigned.pop(0) # Buang kandidat dari antrian unassigned
            swap_occurred = True # Ulangi pengecekan jika masih ada kandidat lain


def _trace_manifest_path(trace_path):
    """Sidecar manifest path: <trace tanpa ext>.manifest.json (§13.1)."""
    base, _ = os.path.splitext(trace_path)
    return base + '.manifest.json'


def _write_trace_manifest(record_path, recorded_start, recorded_end,
                          tle_fetched_at):
    """Tulis sidecar `<trace>.manifest.json` (§13.3).

    num_ticks & sha256 dihitung dari file trace itu sendiri (otoritatif,
    konsisten dengan hash). Dipanggil di blok finally saat perekaman berhenti
    (normal exit / KeyboardInterrupt) — jika manifest tak ada, harness menolak
    trace (fail-fast §13.3).
    """
    sha, num_ticks = _sha256_and_lines(record_path)
    manifest = {
        "schema_version": 1,
        "type": "trace",
        "trace_file": os.path.basename(record_path),
        "sha256": sha,
        "num_ticks": num_ticks,
        "tick_interval_s": 1,
        "recorded_start": recorded_start,
        "recorded_end": recorded_end,
        "recorder_git_commit": _git_commit(),
        "tle_source": "CelesTrak starlink group",
        "tle_fetched_at": tle_fetched_at,   # null jika pakai cache saat startup
        "ground": _ground_manifest(),
        "constants": {
            "min_elevation_deg": 25.0,
            "slots": constellation.N_SAT,
            "preemption_margin_deg": 15.0,
            "altitude_km": [300, 700],
        },
        "notes": "",
    }
    if constellation.TIGA_DISH:
        manifest["constants"]["tiga_dish"] = True
    manifest_path = _trace_manifest_path(record_path)
    tmp = manifest_path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(manifest, f, indent=2)
    os.replace(tmp, manifest_path)
    return manifest_path, sha, num_ticks


OMM_FILE = 'starlink_omm.csv'   # cache CSV/OMM CelesTrak


def load_omm(path, ts):
    """File CSV/OMM → list EarthSatellite. Gagal keras bila bukan CSV OMM."""
    from skyfield.api import EarthSatellite
    with open(path, newline='') as f:
        rows = list(csv.DictReader(f))
    if not rows or 'OBJECT_NAME' not in rows[0]:
        raise ValueError(f'{path} bukan CSV OMM')
    return [EarthSatellite.from_omm(ts, row) for row in rows]


def run_live_tracker(record_path=None, duration=None):
    # Lazy-import Skyfield: hanya mode live yang butuh. Replay/harness offline
    # tidak menyentuh Skyfield sama sekali (§13.4). Semantik live tidak berubah.
    from skyfield.api import load, wgs84

    print("Mendownload Data TLE Starlink terbaru dari CelesTrak...")
    ts = load.timescale()
    # CSV/OMM, bukan TLE: format TLE tidak memuat nomor katalog >= 100000.
    url = 'https://celestrak.org/NORAD/elements/gp.php?GROUP=starlink&FORMAT=csv'

    # ── Masalah 3 FIX: Re-download TLE tiap 2 jam ────────────────
    # TLE menjadi basi seiring waktu (posisi melenceng dari realita).
    # Kita simpan waktu unduh terakhir dan muat ulang tiap TLE_REFRESH_SEC.
    TLE_REFRESH_SEC = 2 * 3600   # 2 jam

    def _download_tle(force=False):
        # Unduh bila dipaksa, cache belum ada, atau cache lebih tua dari
        # TLE_REFRESH_SEC. Gagal unduh (mis. 403 rate-limit) → pakai cache.
        downloaded = False
        stale = (not os.path.exists(OMM_FILE)
                 or time.time() - os.path.getmtime(OMM_FILE) > TLE_REFRESH_SEC)
        if force or stale:
            try:
                load.download(url, filename=OMM_FILE)
                downloaded = True
            except Exception as e:
                print(f"Gagal mengunduh data orbit: {e}")
        try:
            sats = load_omm(OMM_FILE, ts)
        except Exception as e:
            print(f"Gagal memuat {OMM_FILE}: {e}")
            return None, 0.0
        age_h = (time.time() - os.path.getmtime(OMM_FILE)) / 3600
        print(f"Berhasil memuat {len(sats)} satelit Starlink "
              f"({'download baru' if downloaded else 'cache lokal'}, umur {age_h:.1f} jam).\n")
        try:
            n = sat_versions.update_table(OMM_FILE)
            if n:
                print(f"[VERSI] {n} satelit baru/berubah di satellite_versions.json")
        except Exception as e:
            print(f"[VERSI] tabel tidak diperbarui: {e}")
        return sats, time.time()

    # Startup: pakai cache dulu (force=False). Kalau belum ada cache,
    # Skyfield otomatis download sekali.
    satellites, last_tle_download = _download_tle(force=False)
    if satellites is None:
        return
    # ─────────────────────────────────────────────────────────────

    # Lokasi User Terminal & Gateway (UT1 Bulukumba, UT2 Pare-Pare, GW Makassar)
    # UT1 direlokasi dari Makassar (co-located GW → bent-pipe) ke Bulukumba
    # (~94km tenggara GW) agar mengeksekusi ISL multi-hop (diskusi 12 Jul).
    bulukumba   = wgs84.latlon(-5.548,     120.196)
    parepare    = wgs84.latlon(-4.013778, 119.622667)
    gateway_loc = wgs84.latlon(-5.172707,  119.433159)
    if constellation.TIGA_DISH:
        # Dish1 pindah ke Gowa; tambah Dish3 Penang dan GS Malaysia (dish.py).
        bulukumba = wgs84.latlon(*dish.lokasi(1))      # nama lama, isinya Dish1
        penang    = wgs84.latlon(*dish.lokasi(3))
        gs_my     = wgs84.latlon(*dish.GS_LOKASI[2])

    json_filename = "mesh_ephemeris_dynamic.json"
    tmp_filename  = json_filename + ".tmp"

    # ── Setup RECORD (§13.4) — side-effect dari mode live ────────
    # Tidak mengubah alur live; hanya menyalin snapshot yang SAMA (yang
    # dilihat controller) ke trace JSONL. Manifest ditulis di finally.
    record_file    = None
    recorded_start = None
    tle_fetched_at = None   # cache saat startup → null (§13.3)
    tick_count     = 0
    if record_path is not None:
        os.makedirs(os.path.dirname(record_path) or '.', exist_ok=True)
        record_file = open(record_path, 'a')
        print(f"   [RECORD] Merekam trace → {record_path}"
              + (f" (durasi {duration} tick)" if duration else " (sampai Ctrl+C)"))
    # ─────────────────────────────────────────────────────────────

    print("Memulai Pelacakan Satelit Real-Time (Update setiap 1 detik)...")
    print("Tekan Ctrl+C untuk menghentikan program.\n")
    print("-" * 55)

    # ── Sesi radar baru (§15.10): tandai START agar controller reset state ──
    session_id = _write_session_marker('record' if record_path else 'live')

    slot_assignment = {}
    # RECORD = eksperimen baru → slot FRESH (jangan lanjutkan sesi lama; trace
    # mulai bersih). Live tanpa record TETAP restore (ketahanan restart mid-sesi,
    # §5 QF1). Reset via hapus file lama agar tick 0 tak lanjut penugasan basi.
    if record_path is not None:
        try:
            os.remove(SLOT_STATE_FILE)
        except FileNotFoundError:
            pass
        print(f"   [SLOT] Mode record → slot FRESH (state lama diabaikan, §15.10)")
    else:
        try:
            with open(SLOT_STATE_FILE, 'r') as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                # Buang slot di luar jumlah sekarang (N_SAT bisa diturunkan).
                saved = {k: v for k, v in saved.items()
                         if k in constellation.sat_ids()}
                slot_assignment = saved
                print(f"   [SLOT] State lama di-restore: {len(saved)} slot dari {SLOT_STATE_FILE}")
                for s_id, name in sorted(saved.items()):
                    print(f"          {s_id} ← {name}")
        except (FileNotFoundError, json.JSONDecodeError):
            print(f"   [SLOT] Tidak ada state lama — mulai dari kosong")
    # ─────────────────────────────────────────────────────────────

    # --- KONFIGURASI PREEMPTION / HYSTERESIS ---
    # Satelit baru hanya bisa menggusur satelit lama jika elevasinya
    # LEBIH TINGGI sebesar margin ini. Ini menjaga stabilitas topologi
    # sekaligus memangkas link delay saat ada satelit yang jauh lebih dekat.
    PREEMPTION_MARGIN_DEG = 15.0

    if record_file is not None:
        recorded_start = datetime.now(WITA_TZ).isoformat(timespec='seconds')

    try:
        while True:
            loop_start = time.time()   # ← compensated sleep (§15): ukur durasi iterasi
            # ── Masalah 3: Re-download TLE jika sudah lewat 2 jam ────
            if time.time() - last_tle_download > TLE_REFRESH_SEC:
                print("\n[TLE] 2 jam berlalu — memuat ulang TLE terbaru...")
                new_sats, new_time = _download_tle(force=True)
                if new_sats is not None:
                    satellites = new_sats
                    last_tle_download = new_time
                    tle_fetched_at = datetime.now(WITA_TZ).isoformat(timespec='seconds')
                    print("[TLE] Refresh berhasil.\n")
                else:
                    print("[TLE] Refresh gagal — pakai TLE lama, coba lagi nanti.\n")
                    last_tle_download = time.time()   # tunda percobaan berikutnya
            # ─────────────────────────────────────────────────────────

            waktu_sekarang_utc = datetime.now(timezone.utc)
            skyfield_t         = ts.from_datetime(waktu_sekarang_utc)

            visible_sats = []

            # 1. Pindai seluruh satelit dan hitung metrik (Elevasi & Jarak)
            MIN_ALTITUDE_KM = 300
            MAX_ALTITUDE_KM = 700
            # ──────────────────────────────────────────────────────────────

            # 1. Pindai seluruh satelit dan hitung metrik (Elevasi & Jarak)
            # ── Masalah 1 FIX: Filter OR (UT1 ATAU UT2) ──────────────────
            # Satelit relevan jika terlihat ≥25° dari MINIMAL satu UT.
            # Sebelumnya hanya cek UT1 (Bulukumba) → bias, satelit yang bagus
            # untuk UT2 (Pare-Pare) tapi rendah dari UT1 terbuang.
            # ── Tier 1 (profiling §15): posisi pengamat di-HOIST keluar loop.
            # Sama untuk semua satelit di tick ini (skyfield_t tetap) → cukup
            # dihitung sekali, bukan 10.700×. Tanpa SGP4 (murah).
            bulukumba_at_t = bulukumba.at(skyfield_t)
            parepare_at_t = parepare.at(skyfield_t)
            penang_at_t = penang.at(skyfield_t) if constellation.TIGA_DISH else None
            for sat in satellites:
                if 'STARLINK' not in sat.name:
                    continue
                # Direct to Cell melayani ponsel, bukan dish: jangan jadi ingress.
                if '[DTC]' in sat.name:
                    continue

                # ── Tier 1: propagasi SGP4 SEKALI per satelit, lalu turunkan
                # UT1/UT2/subpoint dari geosentrik yang sama (dulu 2-3× SGP4).
                # Byte-identik dgn idiom lama (t tetap → geo identik); terbukti
                # |Δelev|=|Δdist|=0.00e+00 saat validasi.
                geo = sat.at(skyfield_t)
                alt_u, _, dist_user = (geo - bulukumba_at_t).altaz()
                alt_ut2_scan, _, dist_ut2_scan = (geo - parepare_at_t).altaz()
                elev_ut3, dist_ut3 = -90.0, None
                if penang_at_t is not None:
                    alt_ut3, _, jarak_ut3 = (geo - penang_at_t).altaz()
                    elev_ut3, dist_ut3 = alt_ut3.degrees, jarak_ut3.km

                # Visible jika elevasi ≥25° dari UT1 ATAU UT2 (atau UT3)
                if (alt_u.degrees >= 25.0 or alt_ut2_scan.degrees >= 25.0
                        or elev_ut3 >= 25.0):
                    # ── Validasi altitude orbital (tolak deorbit/basi; DTC sudah dibuang di atas) ─
                    subpoint = geo.subpoint()   # reuse geo (dulu sat.at(t) lagi)
                    alt_km   = subpoint.elevation.km

                    if not (MIN_ALTITUDE_KM <= alt_km <= MAX_ALTITUDE_KM):
                        print(f"   [FILTER] {sat.name} ditolak — "
                            f"altitude {alt_km:.0f} km di luar range "
                            f"{MIN_ALTITUDE_KM}-{MAX_ALTITUDE_KM} km")
                        continue

                    # Skor untuk pengurutan slot = elevasi UT terbaik
                    # (Masalah 2: preemption tidak lagi bias UT1)
                    elev_best = max(alt_u.degrees, alt_ut2_scan.degrees, elev_ut3)

                    visible_sats.append({
                        'sat':          sat,
                        'name':         sat.name,
                        'elevation':    alt_u.degrees,          # elevasi UT1 (untuk JSON)
                        'elevation_ut2': alt_ut2_scan.degrees,  # elevasi UT2 (untuk JSON)
                        'elev_best':    elev_best,              # skor slot (max UT1,UT2)
                        'dist_user':    dist_user.km,
                        'elevation_ut3': elev_ut3,              # mode tiga dish
                        'dist_ut3':     dist_ut3,
                    })

            # 2. Urutkan berdasarkan skor terbaik (max elevasi UT1/UT2)
            # ── Masalah 2 FIX: pakai elev_best, bukan hanya elevasi UT1 ──
            visible_sats.sort(key=lambda x: x['elev_best'], reverse=True)
            visible_by_name = {item['name']: item for item in visible_sats}

            # 3. STICKY SLOT LOGIC DENGAN PREEMPTION (PENGGUSURAN)

            if constellation.TIGA_DISH:
                # Slot dipisah per wilayah agar satelit Sulawesi dan Penang
                # tidak saling menggusur.
                for w, kunci in ((1, ('elevation', 'elevation_ut2')),
                                 (2, ('elevation_ut3',))):
                    perbarui_slot(
                        slot_assignment,
                        [f"s{i}" for i in constellation.sats_wilayah(w)],
                        [x for x in visible_sats if any(x[k] >= 25.0 for k in kunci)],
                        PREEMPTION_MARGIN_DEG)
            else:
                perbarui_slot(slot_assignment, constellation.sat_ids(),
                              visible_sats, PREEMPTION_MARGIN_DEG)

            # Langkah D: Susun selected_sats dari hasil akhir slot_assignment
            selected_sats = []
            for s_id in sorted(slot_assignment.keys(), key=lambda x: int(x[1:])):
                selected_sats.append((s_id, visible_by_name[slot_assignment[s_id]]))

            jumlah_tersedia = len(selected_sats)
            waktu_wita = (waktu_sekarang_utc.astimezone()).strftime('%H:%M:%S')

            print(f"[{waktu_wita}] Topologi saat ini: {jumlah_tersedia} node (Stabil dengan evaluasi jarak dinamis).")

            # 4. Bangun JSON Snapshot
            ephemeris_db = {
                "timestamp_wita":   waktu_wita,
                "timestep_seconds": 1,
                "satellites":       {}
            }

            # Mode tiga dish: posisi tiap satelit dihitung sekali (80 slot, jarak
            # ISL hanya antar satelit satu wilayah).
            posisi = ({s: it['sat'].at(skyfield_t).position.km for s, it in selected_sats}
                      if constellation.TIGA_DISH else None)

            for s_id, item in selected_sats:
                sat  = item['sat']

                diff_gw = sat - gateway_loc
                _, _, dist_gw = diff_gw.at(skyfield_t).altaz()

                # ── UT2: Reuse elevasi dari scan (Langkah 1) ─────────
                # Elevasi UT2 sudah dihitung saat filter OR. Kita ambil
                # dari item agar tidak menghitung ulang. Jarak UT2 tetap
                # dihitung di sini (tidak disimpan di scan).
                diff_ut2 = sat - parepare
                alt_ut2, _, dist_ut2 = diff_ut2.at(skyfield_t).altaz()
                ut2_visible = bool(alt_ut2.degrees >= 25.0)   # bool() cegah numpy.bool_ non-serializable
                # ─────────────────────────────────────────────────────

                subpoint = sat.at(skyfield_t).subpoint()
                lat_deg = subpoint.latitude.degrees
                lon_deg = subpoint.longitude.degrees
                alt_km  = subpoint.elevation.km

                isl_distances = {}
                for other_id, other_item in selected_sats:
                    if other_id == s_id:
                        continue
                    if posisi is not None:
                        if (constellation.wilayah(int(other_id[1:]))
                                != constellation.wilayah(int(s_id[1:]))):
                            continue
                        dist_isl = math.dist(posisi[s_id], posisi[other_id])
                    else:
                        diff_isl  = sat - other_item['sat']
                        dist_isl  = diff_isl.at(skyfield_t).distance().km
                    isl_distances[other_id] = round(float(dist_isl), 2)

                ephemeris_db["satellites"][s_id] = {
                    "name": sat.name,
                    "trajectory": [{
                        "time_offset_sec":   0,
                        "elevation_deg":     round(item['elevation'], 2),   # dari UT1 (Bulukumba)
                        "distance_user_km":  round(item['dist_user'], 2),   # dari UT1 (Bulukumba)
                        "distance_gw_km":    round(dist_gw.km, 2),
                        # ── UT2 FIX: Field untuk UT2 (Pare-Pare) ─────────
                        "elevation_ut2_deg":  round(alt_ut2.degrees, 2),
                        "distance_ut2_km":    round(dist_ut2.km, 2),
                        "ut2_visible":        ut2_visible,   # Masalah 5
                        # ─────────────────────────────────────────────────
                        "latitude":          round(lat_deg, 4),
                        "longitude":         round(lon_deg, 4),
                        "altitude_km":       round(alt_km, 2),
                        "isl_distance_km":   isl_distances
                    }]
                }
                if constellation.TIGA_DISH:
                    _, _, dist_gs2 = (sat - gs_my).at(skyfield_t).altaz()
                    ephemeris_db["satellites"][s_id]["trajectory"][0].update({
                        "elevation_ut3_deg": round(item['elevation_ut3'], 2),
                        "distance_ut3_km":   round(item['dist_ut3'], 2),
                        "distance_gw2_km":   round(dist_gs2.km, 2),
                    })

            with open(tmp_filename, 'w') as f:
                # tick & session_id hanya di file mesh, TIDAK di trace.
                json.dump({**ephemeris_db, "tick": tick_count,
                           "session_id": session_id}, f, indent=4)
            os.replace(tmp_filename, json_filename)

            # ── Hook RECORD (§13.4): tulis snapshot ke trace JSONL ──
            # Tepat setelah os.replace agar trace = PERSIS apa yang dilihat
            # controller (produk jadi). Compact (json.dumps tanpa indent) +
            # \n, append + flush per baris (crash-safe: rugi maks 1 baris).
            tick_count += 1
            if record_file is not None:
                record_file.write(json.dumps(ephemeris_db) + "\n")
                record_file.flush()
            # ────────────────────────────────────────────────────────

            # ── QF1 FIX: Simpan slot_assignment ke file ─────────
            # Atomic write agar controller tidak baca file setengah jadi.
            try:
                slot_tmp = SLOT_STATE_FILE + ".tmp"
                with open(slot_tmp, 'w') as f:
                    json.dump(slot_assignment, f)
                os.replace(slot_tmp, SLOT_STATE_FILE)
            except Exception as e:
                print(f"   [SLOT] Gagal simpan state: {e}")
            # ────────────────────────────────────────────────────

            # ── Batas durasi record (§13.4) — opsional ──────────
            if duration is not None and tick_count >= duration:
                print(f"   [RECORD] Durasi {duration} tick tercapai — berhenti.")
                break
            # ────────────────────────────────────────────────────

            # ── Compensated sleep: target ~1.0 s per tick ───────
            # time.sleep(1) LAMA selalu menambah 1 s DI ATAS waktu
            # komputasi (scan Skyfield ~1.2-2 s) → tick live jadi 2-3 s,
            # tak sinkron dgn replay (presisi 1.0 s) → drift saat compare
            # (§15). Ukur durasi iterasi, tidur hanya SISA-nya sampai genap
            # 1.0 s. Bila komputasi > 1.0 s → sleep 0 (tick apa adanya, tak
            # "mengejar"/burst — hindari akumulasi drift & beban CPU spike).
            elapsed = time.time() - loop_start
            time.sleep(max(0.0, 1.0 - elapsed))

    except KeyboardInterrupt:
        print("\nPelacakan dihentikan.")
    finally:
        # ── Finalisasi RECORD: tulis manifest (§13.3) ───────────
        if record_file is not None:
            try:
                record_file.flush()
            finally:
                record_file.close()
            recorded_end = datetime.now(WITA_TZ).isoformat(timespec='seconds')
            manifest_path, sha, num_ticks = _write_trace_manifest(
                record_path, recorded_start, recorded_end, tle_fetched_at)
            print(f"   [RECORD] Selesai: {num_ticks} tick, sha256={sha[:8]}…")
            print(f"   [RECORD] Manifest → {manifest_path}")
        # ────────────────────────────────────────────────────────


def run_replay(trace_path, start_tick=0, num_ticks=None, speed=1.0):
    """Injeksi trace JSONL ke mesh_ephemeris_dynamic.json (§13.4).

    TANPA Skyfield / download TLE / logika slot / tulis slot_assignment_state.
    Verifikasi manifest + sha256 SEBELUM mulai (fail-fast); mismatch → exit
    keras. Pola tulis mesh = tmp + os.replace yang SAMA dengan mode live.
    """
    if not os.path.exists(trace_path):
        print(f"[REPLAY] ERROR: trace tidak ditemukan: {trace_path}",
              file=sys.stderr)
        sys.exit(1)

    # Sesi radar baru (§15.10): tiap replay START → controller reset state,
    # jadi run A vs run B (replay-vs-replay) mulai dgn controller bersih.
    session_id = _write_session_marker('replay')

    manifest_path = _trace_manifest_path(trace_path)
    if not os.path.exists(manifest_path):
        print(f"[REPLAY] ERROR: manifest tidak ditemukan: {manifest_path}\n"
              f"         Trace ditolak (fail-fast §13.3).", file=sys.stderr)
        sys.exit(1)

    with open(manifest_path) as f:
        manifest = json.load(f)
    expected_sha = manifest.get("sha256")
    actual_sha, total_lines = _sha256_and_lines(trace_path)
    if expected_sha != actual_sha:
        print(f"[REPLAY] ERROR: sha256 trace TIDAK cocok dengan manifest!\n"
              f"         manifest: {expected_sha}\n"
              f"         file    : {actual_sha}\n"
              f"         Trace berubah sejak direkam — replay dibatalkan.",
              file=sys.stderr)
        sys.exit(1)

    slots = manifest.get("constants", {}).get("slots", constellation.LEGACY_N_SAT)
    if slots != constellation.N_SAT:
        print(f"[REPLAY] ERROR: trace direkam dengan {slots} slot, sedangkan "
              f"constellation.N_SAT = {constellation.N_SAT}. Trace tiga dish "
              f"diputar dengan --tiga-dish; selain itu samakan N_SAT atau rekam "
              f"trace baru.", file=sys.stderr)
        sys.exit(1)

    # Muat baris trace (abaikan baris kosong di ekor, mis. crash mid-write).
    with open(trace_path) as f:
        lines = [ln for ln in f if ln.strip()]
    total = len(lines)

    if start_tick < 0 or start_tick >= total:
        print(f"[REPLAY] ERROR: --start-tick {start_tick} di luar range "
              f"[0, {total}).", file=sys.stderr)
        sys.exit(1)
    end = total if num_ticks is None else min(start_tick + num_ticks, total)

    if speed <= 0:
        print(f"[REPLAY] ERROR: --speed harus > 0 (diberi {speed}).",
              file=sys.stderr)
        sys.exit(1)
    interval = 1.0 / speed

    json_filename = "mesh_ephemeris_dynamic.json"
    tmp_filename  = json_filename + ".tmp"

    print(f"[REPLAY] Trace  : {trace_path}")
    print(f"[REPLAY] sha256 : {actual_sha[:16]}… (cocok dengan manifest ✅)")
    print(f"[REPLAY] Window : tick {start_tick}..{end - 1} "
          f"({end - start_tick} tick), speed {speed}x")
    print(f"[REPLAY] Target : {json_filename}")
    print("-" * 55)

    injected = 0
    try:
        for tick in range(start_tick, end):
            snapshot = json.loads(lines[tick])
            # Tulis compact (parse→dump) via pola tmp + os.replace yang SAMA
            # dengan live (memuaskan guard JSONDecodeError controller).
            with open(tmp_filename, 'w') as f:
                json.dump({**snapshot, "tick": tick, "session_id": session_id}, f)
            os.replace(tmp_filename, json_filename)
            injected += 1
            print(f"[REPLAY] tick {tick:>5}  →  {json_filename}  "
                  f"(ts={snapshot.get('timestamp_wita')}, "
                  f"nodes={len(snapshot.get('satellites', {}))})")
            if tick < end - 1:
                time.sleep(interval)
    except KeyboardInterrupt:
        print("\n[REPLAY] Dihentikan.")
    print(f"[REPLAY] Selesai: {injected} tick di-inject.")


def build_parser():
    p = argparse.ArgumentParser(
        prog='find_satellites.py',
        description='Radar satelit Starlink — mode live / record / replay '
                    '(§13.4). Mode WAJIB eksplisit (fail-fast).')
    p.add_argument('--tiga-dish', action='store_true',
                   help='Tambah Dish3 Penang dan GS Malaysia; Dish1 di Gowa '
                        '(80 slot). Harus sama dengan topo.py dan controller.')
    p.add_argument('--live', action='store_true',
                   help='Mode live tracking (TLE + wall clock).')
    p.add_argument('--record', metavar='PATH',
                   help='Rekam trace JSONL (HANYA valid bersama --live).')
    p.add_argument('--duration', type=int, metavar='N',
                   help='Batas jumlah tick untuk record (opsional; '
                        'tanpa ini rekam sampai Ctrl+C).')
    p.add_argument('--replay', metavar='PATH',
                   help='Mode replay: injeksi trace JSONL ke mesh file.')
    p.add_argument('--start-tick', type=int, default=0, metavar='N',
                   help='Tick awal window replay (default 0).')
    p.add_argument('--num-ticks', type=int, metavar='M',
                   help='Jumlah tick window replay (opsional; default s/d akhir).')
    p.add_argument('--speed', type=float, default=1.0, metavar='X',
                   help='Kecepatan replay (default 1.0; in-emulator WAJIB 1.0).')
    return p


def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.tiga_dish:
        constellation.aktifkan_tiga_dish()

    # ── Validasi mode (fail-fast §13.4) — parser.error → exit code 2 ──
    if args.live and args.replay:
        parser.error('--live dan --replay tidak boleh dipakai bersamaan.')
    if args.record and not args.live:
        parser.error('--record hanya valid bersama --live.')
    if args.duration is not None and not args.live:
        parser.error('--duration hanya valid bersama --live.')
    if not args.live and not args.replay:
        parser.error('harus pilih salah satu mode: --live atau --replay '
                     '(tidak ada mode default).')

    if args.live:
        run_live_tracker(record_path=args.record, duration=args.duration)
    else:
        run_replay(args.replay, start_tick=args.start_tick,
                   num_ticks=args.num_ticks, speed=args.speed)


if __name__ == '__main__':
    main()
