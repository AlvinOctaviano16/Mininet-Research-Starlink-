"""constellation.py — SATU sumber jumlah slot satelit dan penomoran turunannya.

Ganti N_SAT di sini (hanya di sini) untuk mengubah jumlah satelit. Setelah
diganti: restart topo.py, controller, dan find_satellites, lalu REKAM TRACE
BARU (trace menyimpan jumlah slot; replay menolak trace yang tidak cocok).

Tata letak (rumus lama, kini generik):
  satelit     : s1..sN            (dpid 1..N)
  antena UT1  : s(N+1), GW: s(N+2), UT2: s(N+3)
  port satelit: eth1=UT1, eth2=GW, eth3=UT2, eth(t+3)=ISL ke satelit t
  port antena : eth1=host, eth(i+1)=satelit i

Mode tiga dish (--tiga-dish atau env TIGA_DISH=1) menambah, tanpa mengubah
mode dua dish:
  satelit     : s1..s40 wilayah Sulawesi, s41..s80 wilayah Penang
  antena      : ... UT3: s(N+4), GS Malaysia: s(N+5)
  port satelit: eth4=UT3, eth5=GS Malaysia, eth(t+5)=ISL ke satelit t
  antar-GS    : port N+2 di kedua antena ground station (jalur darat PoP-PoP)
ISL hanya di dalam satu wilayah.

Semua fungsi menerima n opsional (default N_SAT saat dipanggil) agar bisa diuji.
Tanpa dependensi (dipakai juga oleh Mininet dan Ryu).
"""

import os

N_SAT = 40
SLOT_PER_WILAYAH = 40      # hanya dipakai mode tiga dish
TIGA_DISH = False

# Ukuran asal. Pada ukuran ini model transient RELAY mempertahankan pencocokan
# nama lama apa adanya, agar hasil tetap sebanding dengan eksperimen lama.
LEGACY_N_SAT = 15

PORT_UT1, PORT_GW, PORT_UT2 = 1, 2, 3      # port sisi satelit ke antena
PORT_UT3, PORT_GW2 = 4, 5                   # mode tiga dish

# Delay satu arah (ms) fiber ground station Makassar → PoP Surabaya, dipasang
# topo.py di link host 'pop'. ASUMSI: jarak lurus ~770 km / ~204 km/ms = 3,8 ms;
# rute fiber asli kemungkinan lebih panjang. Dipakai juga jadwal15.py dan
# healthcheck_run.py supaya RTT tidak dihitung dua kali.
POP_DELAY_MS = 4.0
# Mode tiga dish. ASUMSI: GS dan PoP Malaysia sama-sama di sekitar Kuala Lumpur.
POP_DELAY_MY_MS = 1.0
# Satu arah PoP Surabaya → PoP Malaysia lewat internet. ASUMSI: separuh selisih
# RTT mtr PoP Surabaya → www.usm.my (20 Des 2026, ~44 ms RTT); lebih tepat
# disebut batas atas karena server itu di Penang, bukan di PoP.
ANTAR_POP_MS = 22.0


def aktifkan_tiga_dish():
    """Ubah modul ke mode tiga dish. Panggil sebelum membangun apa pun."""
    global TIGA_DISH, N_SAT
    TIGA_DISH = True
    N_SAT = 2 * SLOT_PER_WILAYAH


def _n(n):
    return N_SAT if n is None else n


def sat_nums(n=None):
    return range(1, _n(n) + 1)


def sat_ids(n=None):
    return [f"s{i}" for i in sat_nums(n)]


def is_sat(dpid, n=None):
    return 1 <= dpid <= _n(n)


def ut1_dpid(n=None):
    return _n(n) + 1


def gw_dpid(n=None):
    return _n(n) + 2


def ut2_dpid(n=None):
    return _n(n) + 3


def ut3_dpid(n=None):
    return _n(n) + 4


def gw2_dpid(n=None):
    return _n(n) + 5


def antenna_dpids(n=None):
    dasar = (ut1_dpid(n), gw_dpid(n), ut2_dpid(n))
    return dasar + (ut3_dpid(n), gw2_dpid(n)) if TIGA_DISH else dasar


def wilayah(sat_num, n=None):
    """1 = Sulawesi, 2 = Penang. Mode dua dish: selalu 1."""
    return 2 if TIGA_DISH and sat_num > _n(n) // 2 else 1


def sats_wilayah(w, n=None):
    """Nomor satelit di wilayah w. Mode dua dish: semua satelit."""
    if not TIGA_DISH:
        return sat_nums(n)
    separuh = _n(n) // 2
    return range(1, separuh + 1) if w == 1 else range(separuh + 1, _n(n) + 1)


def isl_port(target_num):
    """Port di satelit mana pun yang menuju satelit target_num."""
    return target_num + (5 if TIGA_DISH else 3)


def port_antar_gs(n=None):
    """Port di antena ground station menuju antena ground station wilayah lain."""
    return _n(n) + 2


def ant_port(sat_num):
    """Port di switch antena yang menuju satelit sat_num."""
    return sat_num + 1


def port_of(iface):
    """'s3-eth12' → 12."""
    return int(iface.rsplit('-eth', 1)[1])


def relay_affected(iface, n=None):
    """Interface yang kena loss transient tipe RELAY.

    n == LEGACY_N_SAT: aturan lama PERSIS (pencocokan substring). Aturan itu
    melewatkan ISL port 10-18 dan ikut mengenai sX-eth3 serta antena UT2.
    Ukuran lain: hanya port ISL (>= 4) pada switch satelit.
    """
    n = _n(n)
    if n == LEGACY_N_SAT:
        return ('-eth' in iface and 'eth1' not in iface and 'eth2' not in iface
                and 's16' not in iface and 's17' not in iface)
    sw = int(iface.split('-eth', 1)[0][1:])
    return is_sat(sw, n) and port_of(iface) >= isl_port(1)


if os.environ.get('TIGA_DISH', '').strip() == '1':
    aktifkan_tiga_dish()
