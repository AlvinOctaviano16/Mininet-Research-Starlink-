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

    try:
        satellites = load.tle_file(url)
        print(f"Berhasil mengunduh {len(satellites)} satelit Starlink.\n")
    except Exception as e:
        print(f"Gagal mengunduh data TLE: {e}")
        return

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
            waktu_sekarang_utc = datetime.now(timezone.utc)
            skyfield_t         = ts.from_datetime(waktu_sekarang_utc)

            visible_sats = []

            # 1. Pindai seluruh satelit dan hitung metrik (Elevasi & Jarak)
            MIN_ALTITUDE_KM = 400
            MAX_ALTITUDE_KM = 700
            # ──────────────────────────────────────────────────────────────

            # 1. Pindai seluruh satelit dan hitung metrik (Elevasi & Jarak)
            for sat in satellites:
                if 'STARLINK' not in sat.name:
                    continue

                diff_user = sat - makassar
                alt_u, _, dist_user = diff_user.at(skyfield_t).altaz()

                if alt_u.degrees >= 25.0:
                    # ── FIX: Validasi altitude orbital ───────────────────
                    # MASALAH: Beberapa "STARLINK-*" di TLE Celestrak adalah
                    # satelit DTC, eksperimen, atau yang sudah deorbit dengan
                    # TLE basi. SGP4 menghasilkan altitude extreme (15000+ km)
                    # yang membuat Cesium render marker di luar angkasa dan
                    # garis ingress menunjuk ke "langit".
                    #
                    # SOLUSI: Cek altitude subpoint sebelum menerima satelit.
                    # Skip jika di luar range LEO Starlink standar.
                    subpoint = sat.at(skyfield_t).subpoint()
                    alt_km   = subpoint.elevation.km

                    if not (MIN_ALTITUDE_KM <= alt_km <= MAX_ALTITUDE_KM):
                        print(f"   [FILTER] {sat.name} ditolak — "
                            f"altitude {alt_km:.0f} km di luar range "
                            f"{MIN_ALTITUDE_KM}-{MAX_ALTITUDE_KM} km")
                        continue
                    # ────────────────────────────────────────────────────

                    visible_sats.append({
                        'sat':       sat,
                        'name':      sat.name,
                        'elevation': alt_u.degrees,
                        'dist_user': dist_user.km
                    })

            # 2. Urutkan berdasarkan elevasi tertinggi (atau jarak terdekat)
            visible_sats.sort(key=lambda x: x['elevation'], reverse=True)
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
            all_slots  = [f"s{i}" for i in range(1, 10)]
            empty_slots = sorted(
                [s for s in all_slots if s not in slot_assignment],
                key=lambda x: int(x[1:])
            )
            
            while empty_slots and unassigned:
                s_id = empty_slots.pop(0)
                best_new = unassigned.pop(0)
                slot_assignment[s_id] = best_new['name']
                assigned_names.add(best_new['name'])
                print(f"   [SLOT] {s_id} ← {best_new['name']} (Masuk slot kosong, elev: {best_new['elevation']:.1f}°)")

            # Langkah C: PREEMPTION LOGIC (Menggusur satelit yang mulai menjauh)
            # Selama masih ada kandidat satelit unassigned, kita cek apakah ada yang 
            # kemampuannya jauh melampaui satelit terburuk yang sedang memegang slot.
            swap_occurred = True
            while swap_occurred and unassigned:
                swap_occurred = False
                
                # Cari satelit dengan performa paling buruk (elevasi terendah) di slot saat ini
                assigned_items = [(s_id, visible_by_name[sat_name]) for s_id, sat_name in slot_assignment.items()]
                assigned_items.sort(key=lambda x: x[1]['elevation'])
                worst_s_id, worst_item = assigned_items[0]
                
                # Kandidat terbaik yang belum dapat slot
                best_unassigned = unassigned[0] 

                # Cek apakah kandidat baru mengalahkan satelit terburuk + margin hysteresis
                if best_unassigned['elevation'] > (worst_item['elevation'] + PREEMPTION_MARGIN_DEG):
                    print(f"   [HANDOVER] {worst_s_id}: {worst_item['name']} ({worst_item['elevation']:.1f}°) DIGUSUR oleh {best_unassigned['name']} ({best_unassigned['elevation']:.1f}°)")
                    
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

                # ── UT2 FIX: Hitung metrik dari Pare-Pare ────────────
                # MASALAH: Sebelumnya hanya UT1 (Makassar) yang punya
                # data elevation dan distance. UT2 di Pare-Pare butuh
                # data sendiri untuk handover dan TC netem.
                #
                # SOLUSI: Hitung diff_ut2 untuk setiap satelit.
                # Elevation dan distance UT2 ditulis ke JSON agar
                # controller bisa pilih ingress berbeda per UT.
                diff_ut2 = sat - parepare
                alt_ut2, _, dist_ut2 = diff_ut2.at(skyfield_t).altaz()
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
                        # ── UT2 FIX: Field baru untuk UT2 (Pare-Pare) ────
                        "elevation_ut2_deg":  round(alt_ut2.degrees, 2),
                        "distance_ut2_km":    round(dist_ut2.km, 2),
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