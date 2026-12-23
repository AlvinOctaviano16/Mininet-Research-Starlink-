"""dish.py - bidang pandang (FOV) dish untuk pemilihan satelit ingress.

Default 'off': tidak ada pembatasan, routing sama persis dengan tanpa modul ini.
Dengan profil aktif, satelit hanya boleh jadi ingress bila elevasinya >= 25
derajat (aturan lama, di handover.py) DAN berada di dalam kerucut pandang:
sudut dari arah hadap dish (boresight) <= FOV / 2.

Sumber angka:
  FOV            : lembar spesifikasi resmi Starlink per jenis dish.
  miring/azimuth : satu pembacaan dish V4 (20 Des 2026, gRPC status:
                   boresight elevation 70.60, azimuth -133.44). Memakainya
                   untuk profil lain dan untuk kedua lokasi adalah ASUMSI.
  Dish bermotor tidak dimodelkan mengikuti satelit (ASUMSI: motor hanya
  mengatur arah saat pemasangan).

Hanya bergantung pada constellation.py (dipakai controller di Python 3.9).
"""

import math
from typing import NamedTuple

import constellation as C

# Lokasi mode dua dish, sama dengan find_satellites.py (dijaga tests/test_dish.py).
LOKASI = {1: (-5.548, 120.196),           # Dish1 Bulukumba
          2: (-4.013778, 119.622667)}     # Dish2 Pare-Pare

# Mode tiga dish.
LOKASI_TIGA = {1: (-5.233164, 119.502933),   # Dish1 Gowa (Teknik Unhas, kira-kira)
               2: (-4.013778, 119.622667),   # Dish2 Pare-Pare
               3: (5.3561, 100.3028)}        # Dish3 Penang (USM, kira-kira)
GS_LOKASI = {1: (-5.172707, 119.433159),     # GS Makassar
             2: (3.139, 101.687)}            # GS Malaysia: ASUMSI, Kuala Lumpur
POP_LOKASI = {1: (-7.2575, 112.7521),        # PoP Surabaya
              2: (3.139, 101.687)}           # PoP Malaysia: ASUMSI, Kuala Lumpur

KOLOM_ELEVASI = {1: 'elevation_deg', 2: 'elevation_ut2_deg', 3: 'elevation_ut3_deg'}

TILT_DEG = 19.40          # miring dari tegak (90 - boresight elevation)
AZIMUTH_DEG = 226.56      # dari utara searah jarum jam (= -133.44)
# Dish3: arah hadap tidak diketahui, jadi dianggap mendatar (menghadap zenit).
AZIMUTH3_DEG = 0.0
TILT3_DEG = 0.0

FOV_DEG = {
    'v4': 110.0,          # Standard 4X
    'mini': 110.0,
    'actuated': 100.0,    # Standard lama bermotor
    'hp': 140.0,          # High Performance
}


class Profil(NamedTuple):
    nama: str
    fov_deg: float
    tilt_deg: float
    azimuth_deg: float


def azimuth_deg(lat1, lon1, lat2, lon2):
    """Arah (0..360, dari utara) dari titik 1 ke titik subsatelit 2."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    d = math.radians(lon2 - lon1)
    y = math.sin(d) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(d)
    return math.degrees(math.atan2(y, x)) % 360.0


def sudut_boresight(elev, az, tilt, boresight_az):
    """Sudut (derajat) antara arah satelit (elev, az) dan arah hadap dish."""
    e, t = math.radians(elev), math.radians(tilt)
    c = (math.sin(e) * math.cos(t)
         + math.cos(e) * math.sin(t) * math.cos(math.radians(az - boresight_az)))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def profil(nama, azimuth=AZIMUTH_DEG, tilt=TILT_DEG):
    """Profil dari namanya; None untuk 'off'. Nama tak dikenal → ValueError."""
    nama = (nama or 'off').strip().lower()
    if nama == 'off':
        return None
    if nama not in FOV_DEG:
        raise ValueError(f"profil dish '{nama}' tidak dikenal; pilih off, "
                         + ', '.join(sorted(FOV_DEG)))
    return Profil(nama, FOV_DEG[nama], float(tilt), float(azimuth) % 360.0)


def lokasi(n):
    """(lat, lon) dish ke-n menurut mode yang aktif."""
    return (LOKASI_TIGA if C.TIGA_DISH else LOKASI)[n]


def profil_dari_env(env, nomor=(1, 2)):
    """Profil tiap dish di `nomor` dari DISH, DISH<n>, DISH_AZIMUTH, DISH_TILT.

    Dish3 memakai DISH3_AZIMUTH dan DISH3_TILT, bukan arah hadap dish di Gowa.
    """
    umum = env.get('DISH') or 'off'
    hasil = []
    for n in nomor:
        if n == 3:
            az = env.get('DISH3_AZIMUTH') or AZIMUTH3_DEG
            tilt = env.get('DISH3_TILT') or TILT3_DEG
        else:
            az = env.get('DISH_AZIMUTH') or AZIMUTH_DEG
            tilt = env.get('DISH_TILT') or TILT_DEG
        hasil.append(profil(env.get(f'DISH{n}') or umum, az, tilt))
    return tuple(hasil)


def terlihat(p, n, trajectory):
    """True bila satelit ada di dalam kerucut pandang dish ke-n."""
    elev = trajectory.get(KOLOM_ELEVASI[n], 0)
    lat, lon = lokasi(n)
    az = azimuth_deg(lat, lon, trajectory['latitude'], trajectory['longitude'])
    return sudut_boresight(elev, az, p.tilt_deg, p.azimuth_deg) <= p.fov_deg / 2.0


def buat_filter(*profils):
    """dish_ok(n, trajectory) untuk handover.py; None bila semuanya 'off'."""
    if all(p is None for p in profils):
        return None

    def dish_ok(n, trajectory):
        p = profils[n - 1]
        return True if p is None else terlihat(p, n, trajectory)

    return dish_ok


def ringkas(*profils):
    """Satu baris untuk log controller."""
    def teks(p):
        if p is None:
            return 'off (tanpa batas FOV)'
        return (f'{p.nama} (FOV {p.fov_deg:g}°, miring {p.tilt_deg:g}° '
                f'ke azimuth {p.azimuth_deg:g}°)')
    return '; '.join(f'Dish{n}: {teks(p)}' for n, p in enumerate(profils, 1))
