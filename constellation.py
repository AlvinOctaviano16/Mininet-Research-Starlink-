"""constellation.py — SATU sumber jumlah slot satelit dan penomoran turunannya.

Ganti N_SAT di sini (hanya di sini) untuk mengubah jumlah satelit. Setelah
diganti: restart topo.py, controller, dan find_satellites, lalu REKAM TRACE
BARU (trace menyimpan jumlah slot; replay menolak trace yang tidak cocok).

Tata letak (rumus lama, kini generik):
  satelit     : s1..sN            (dpid 1..N)
  antena UT1  : s(N+1), GW: s(N+2), UT2: s(N+3)
  port satelit: eth1=UT1, eth2=GW, eth3=UT2, eth(t+3)=ISL ke satelit t
  port antena : eth1=host, eth(i+1)=satelit i

Semua fungsi menerima n opsional (default N_SAT saat dipanggil) agar bisa diuji.
Tanpa dependensi (dipakai juga oleh Mininet dan Ryu).
"""

N_SAT = 40

# Ukuran asal. Pada ukuran ini model transient RELAY mempertahankan pencocokan
# nama lama apa adanya, agar hasil tetap sebanding dengan eksperimen lama.
LEGACY_N_SAT = 15

PORT_UT1, PORT_GW, PORT_UT2 = 1, 2, 3      # port sisi satelit ke antena

# Delay satu arah (ms) fiber ground station Makassar → PoP Surabaya, dipasang
# topo.py di link host 'pop'. ASUMSI: jarak lurus ~770 km / ~204 km/ms = 3,8 ms;
# rute fiber asli kemungkinan lebih panjang. Dipakai juga jadwal15.py dan
# healthcheck_run.py supaya RTT tidak dihitung dua kali.
POP_DELAY_MS = 4.0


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


def antenna_dpids(n=None):
    return (ut1_dpid(n), gw_dpid(n), ut2_dpid(n))


def isl_port(target_num):
    """Port di satelit mana pun yang menuju satelit target_num."""
    return target_num + 3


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
