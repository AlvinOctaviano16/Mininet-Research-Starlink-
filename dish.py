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

Tanpa dependensi (dipakai controller di Python 3.9).
"""

import math
from typing import NamedTuple

# Lokasi dish, sama dengan find_satellites.py (dijaga tests/test_dish.py).
LOKASI = {1: (-5.548, 120.196),           # Dish1 Bulukumba
          2: (-4.013778, 119.622667)}     # Dish2 Pare-Pare

TILT_DEG = 19.40          # miring dari tegak (90 - boresight elevation)
AZIMUTH_DEG = 226.56      # dari utara searah jarum jam (= -133.44)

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


def profil_dari_env(env):
    """(profil_dish1, profil_dish2) dari DISH, DISH1, DISH2, DISH_AZIMUTH, DISH_TILT."""
    umum = env.get('DISH') or 'off'
    az = env.get('DISH_AZIMUTH') or AZIMUTH_DEG
    tilt = env.get('DISH_TILT') or TILT_DEG
    return tuple(profil(env.get(f'DISH{n}') or umum, az, tilt) for n in (1, 2))


def terlihat(p, n, trajectory):
    """True bila satelit ada di dalam kerucut pandang dish ke-n (1 atau 2)."""
    elev = (trajectory['elevation_deg'] if n == 1
            else trajectory.get('elevation_ut2_deg', 0))
    lat, lon = LOKASI[n]
    az = azimuth_deg(lat, lon, trajectory['latitude'], trajectory['longitude'])
    return sudut_boresight(elev, az, p.tilt_deg, p.azimuth_deg) <= p.fov_deg / 2.0


def buat_filter(p1, p2):
    """dish_ok(n, trajectory) untuk handover.py; None bila keduanya 'off'."""
    if p1 is None and p2 is None:
        return None
    profils = {1: p1, 2: p2}

    def dish_ok(n, trajectory):
        p = profils[n]
        return True if p is None else terlihat(p, n, trajectory)

    return dish_ok


def ringkas(p1, p2):
    """Satu baris untuk log controller."""
    def teks(p):
        if p is None:
            return 'off (tanpa batas FOV)'
        return (f'{p.nama} (FOV {p.fov_deg:g}°, miring {p.tilt_deg:g}° '
                f'ke azimuth {p.azimuth_deg:g}°)')
    return f'Dish1: {teks(p1)}; Dish2: {teks(p2)}'
