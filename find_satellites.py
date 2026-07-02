#/home/octaviano16/Documents/Starlink-Research/mininet-implementation/find_satellites.py

from skyfield.api import load, wgs84
from datetime import datetime, timezone
import json
import os
import time

SLOT_STATE_FILE = "slot_assignment_state.json"

def run_live_tracker():
    print("Mendownload Data TLE Starlink terbaru dari CelesTrak...")
    ts = load.timescale()
    url = 'https://celestrak.org/NORAD/elements/gp.php?GROUP=starlink&FORMAT=tle'

    # ── Masalah 3 FIX: Re-download TLE tiap 2 jam ────────────────
    # TLE menjadi basi seiring waktu (posisi melenceng dari realita).
    # Kita simpan waktu unduh terakhir dan muat ulang tiap TLE_REFRESH_SEC.
    TLE_REFRESH_SEC = 2 * 3600   # 2 jam

    def _download_tle(force=False):
        # force=False → pakai cache lokal jika ada (hindari rate-limit 403).
        # force=True  → paksa download baru (dipakai saat refresh 2 jam).
        try:
            sats = load.tle_file(url, reload=force)
            print(f"Berhasil memuat {len(sats)} satelit Starlink"
                  f"{' (cache lokal)' if not force else ' (download baru)'}.\n")
            return sats, time.time()
        except Exception as e:
            print(f"Gagal memuat data TLE: {e}")
            return None, 0.0

    # Startup: pakai cache dulu (force=False). Kalau belum ada cache,
    # Skyfield otomatis download sekali.
    satellites, last_tle_download = _download_tle(force=False)
    if satellites is None:
        return
    # ─────────────────────────────────────────────────────────────

    # Lokasi User Terminal & Gateway (Makassar)
    makassar    = wgs84.latlon(-5.233164,  119.502933)
    parepare    = wgs84.latlon(-4.013778, 119.622667)
    gateway_loc = wgs84.latlon(-5.172707,  119.433159)

    json_filename = "mesh_ephemeris_dynamic.json"
    tmp_filename  = json_filename + ".tmp"

    print("Memulai Pelacakan Satelit Real-Time (Update setiap 1 detik)...")
    print("Tekan Ctrl+C untuk menghentikan program.\n")
    print("-" * 55)

    slot_assignment = {}
    try:
        with open(SLOT_STATE_FILE, 'r') as f:
            saved = json.load(f)
        if isinstance(saved, dict):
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

    try:
        while True:
            # ── Masalah 3: Re-download TLE jika sudah lewat 2 jam ────
            if time.time() - last_tle_download > TLE_REFRESH_SEC:
                print("\n[TLE] 2 jam berlalu — memuat ulang TLE terbaru...")
                new_sats, new_time = _download_tle(force=True)
                if new_sats is not None:
                    satellites = new_sats
                    last_tle_download = new_time
                    print("[TLE] Refresh berhasil.\n")
                else:
                    print("[TLE] Refresh gagal — pakai TLE lama, coba lagi nanti.\n")
                    last_tle_download = time.time()   # tunda percobaan berikutnya
            # ─────────────────────────────────────────────────────────

            waktu_sekarang_utc = datetime.now(timezone.utc)
            skyfield_t         = ts.from_datetime(waktu_sekarang_utc)

            visible_sats = []

            # 1. Pindai seluruh satelit dan hitung metrik (Elevasi & Jarak)
            MIN_ALTITUDE_KM = 400
            MAX_ALTITUDE_KM = 700
            # ──────────────────────────────────────────────────────────────

            # 1. Pindai seluruh satelit dan hitung metrik (Elevasi & Jarak)
            # ── Masalah 1 FIX: Filter OR (UT1 ATAU UT2) ──────────────────
            # Satelit relevan jika terlihat ≥25° dari MINIMAL satu UT.
            # Sebelumnya hanya cek UT1 (Makassar) → bias, satelit yang bagus
            # untuk UT2 (Pare-Pare) tapi rendah dari UT1 terbuang.
            for sat in satellites:
                if 'STARLINK' not in sat.name:
                    continue

                diff_user = sat - makassar
                alt_u, _, dist_user = diff_user.at(skyfield_t).altaz()

                diff_ut2 = sat - parepare
                alt_ut2_scan, _, dist_ut2_scan = diff_ut2.at(skyfield_t).altaz()

                # Visible jika elevasi ≥25° dari UT1 ATAU UT2
                if alt_u.degrees >= 25.0 or alt_ut2_scan.degrees >= 25.0:
                    # ── Validasi altitude orbital (tolak DTC/deorbit/basi) ─
                    subpoint = sat.at(skyfield_t).subpoint()
                    alt_km   = subpoint.elevation.km

                    if not (MIN_ALTITUDE_KM <= alt_km <= MAX_ALTITUDE_KM):
                        print(f"   [FILTER] {sat.name} ditolak — "
                            f"altitude {alt_km:.0f} km di luar range "
                            f"{MIN_ALTITUDE_KM}-{MAX_ALTITUDE_KM} km")
                        continue

                    # Skor untuk pengurutan slot = elevasi UT terbaik
                    # (Masalah 2: preemption tidak lagi bias UT1)
                    elev_best = max(alt_u.degrees, alt_ut2_scan.degrees)

                    visible_sats.append({
                        'sat':          sat,
                        'name':         sat.name,
                        'elevation':    alt_u.degrees,          # elevasi UT1 (untuk JSON)
                        'elevation_ut2': alt_ut2_scan.degrees,  # elevasi UT2 (untuk JSON)
                        'elev_best':    elev_best,              # skor slot (max UT1,UT2)
                        'dist_user':    dist_user.km
                    })

            # 2. Urutkan berdasarkan skor terbaik (max elevasi UT1/UT2)
            # ── Masalah 2 FIX: pakai elev_best, bukan hanya elevasi UT1 ──
            visible_sats.sort(key=lambda x: x['elev_best'], reverse=True)
            visible_by_name = {item['name']: item for item in visible_sats}

            # 3. STICKY SLOT LOGIC DENGAN PREEMPTION (PENGGUSURAN)
            
            # Langkah A: Hapus slot yang satelitnya sudah tenggelam (< 25 derajat)
            for s_id in list(slot_assignment.keys()):
                if slot_assignment[s_id] not in visible_by_name:
                    print(f"   [SLOT] {s_id} kosong — {slot_assignment[s_id]} di bawah horizon")
                    del slot_assignment[s_id]

            # Kumpulkan status saat ini
            assigned_names = set(slot_assignment.values())
            unassigned = [item for item in visible_sats if item['name'] not in assigned_names]

            # Langkah B: Isi slot yang kosong secara natural terlebih dahulu
            all_slots  = [f"s{i}" for i in range(1, 16)]   
            empty_slots = sorted(
                [s for s in all_slots if s not in slot_assignment],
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
                assigned_items = [(s_id, visible_by_name[sat_name]) for s_id, sat_name in slot_assignment.items()]
                assigned_items.sort(key=lambda x: x[1]['elev_best'])
                worst_s_id, worst_item = assigned_items[0]
                
                # Kandidat terbaik yang belum dapat slot
                best_unassigned = unassigned[0] 

                # Cek apakah kandidat baru mengalahkan satelit terburuk + margin hysteresis
                # ── Masalah 2 FIX: bandingkan elev_best (adil UT1 & UT2) ──
                if best_unassigned['elev_best'] > (worst_item['elev_best'] + PREEMPTION_MARGIN_DEG):
                    print(f"   [HANDOVER] {worst_s_id}: {worst_item['name']} ({worst_item['elev_best']:.1f}°) DIGUSUR oleh {best_unassigned['name']} ({best_unassigned['elev_best']:.1f}°)")
                    
                    # Lakukan transisi
                    slot_assignment[worst_s_id] = best_unassigned['name']
                    assigned_names.remove(worst_item['name'])
                    assigned_names.add(best_unassigned['name'])
                    
                    unassigned.pop(0) # Buang kandidat dari antrian unassigned
                    swap_occurred = True # Ulangi pengecekan jika masih ada kandidat lain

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
                    diff_isl  = sat - other_item['sat']
                    dist_isl  = diff_isl.at(skyfield_t).distance().km
                    isl_distances[other_id] = round(dist_isl, 2)

                ephemeris_db["satellites"][s_id] = {
                    "name": sat.name,
                    "trajectory": [{
                        "time_offset_sec":   0,
                        "elevation_deg":     round(item['elevation'], 2),   # dari UT1 (Makassar)
                        "distance_user_km":  round(item['dist_user'], 2),   # dari UT1 (Makassar)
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

            with open(tmp_filename, 'w') as f:
                json.dump(ephemeris_db, f, indent=4)
            os.replace(tmp_filename, json_filename)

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

            time.sleep(1)

    except KeyboardInterrupt:
        print("\nPelacakan dihentikan.")

if __name__ == '__main__':
    run_live_tracker()