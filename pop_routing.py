"""pop_routing.py — aturan flow mode tiga dish (murni, tanpa Ryu).

Jalur: dish → satelit → ground station wilayahnya → PoP. Antar wilayah lewat
satu link darat di antara kedua antena ground station (mewakili PoP → internet
→ PoP). Fungsi aturan() hanya menghitung flow yang SEHARUSNYA terpasang;
controller membandingkannya dengan yang sudah terpasang.

Yang boleh bicara: tiap dish dengan PoP wilayahnya dan dengan dish lain.
Dish ke PoP wilayah lain sengaja tidak dipasang (delay fiber akan terhitung dua kali).
"""

import constellation as C

IN_PORT = 'IN_PORT'                          # pantulkan ke port asal
IP_DISH = {1: '10.0.0.1', 2: '10.0.0.2', 3: '10.0.0.3'}
IP_POP = {1: '10.0.0.254', 2: '10.0.0.253'}
WILAYAH_DISH = {1: 1, 2: 1, 3: 2}
PORT_SAT_DISH = {1: C.PORT_UT1, 2: C.PORT_UT2, 3: C.PORT_UT3}
PORT_SAT_GS = {1: C.PORT_GW, 2: C.PORT_GW2}


def dpid_dish(n):
    return {1: C.ut1_dpid, 2: C.ut2_dpid, 3: C.ut3_dpid}[n]()


def dpid_gs(w):
    return {1: C.gw_dpid, 2: C.gw2_dpid}[w]()


def tujuan_naik(n):
    """IP yang boleh dikirim dish n."""
    return [IP_POP[WILAYAH_DISH[n]]] + [ip for m, ip in IP_DISH.items() if m != n]


def aturan(paths):
    """paths {n: [s_ingress, ..., s_egress] atau None}
    → ({(dpid, in_port atau None, ip_tujuan): out_port}, daftar kunci bentrok).

    Dish tanpa path tidak mendapat flow sama sekali, jadi terisolasi.
    """
    flow, bentrok = {}, []

    def pasang(kunci, keluar):
        if flow.setdefault(kunci, keluar) != keluar:
            bentrok.append(kunci)

    aktif = {n: [int(s[1:]) for s in p] for n, p in paths.items() if p}

    for n, sat in aktif.items():
        w = WILAYAH_DISH[n]
        for i, nomor in enumerate(sat):
            ke_dish = PORT_SAT_DISH[n] if i == 0 else C.isl_port(sat[i - 1])
            ke_gs = PORT_SAT_GS[w] if i == len(sat) - 1 else C.isl_port(sat[i + 1])
            for ip in tujuan_naik(n):
                pasang((nomor, ke_dish, ip), ke_gs)
            pasang((nomor, ke_gs, IP_DISH[n]), ke_dish)
        for ip in tujuan_naik(n):
            pasang((dpid_dish(n), None, ip), C.ant_port(sat[0]))
        pasang((dpid_dish(n), None, IP_DISH[n]), 1)

    antar = C.port_antar_gs()
    for w in (1, 2):
        gs = dpid_gs(w)
        egress = {n: C.ant_port(s[-1]) for n, s in aktif.items()
                  if WILAYAH_DISH[n] == w}
        luar = [ip for m, ip in IP_DISH.items() if WILAYAH_DISH[m] != w]
        for n, port in egress.items():
            pasang((gs, 1, IP_DISH[n]), port)          # dari PoP
            pasang((gs, antar, IP_DISH[n]), port)      # dari wilayah lain
        for masuk in set(egress.values()):             # naik dari satelit egress
            pasang((gs, masuk, IP_POP[w]), 1)
            for n, port in egress.items():
                pasang((gs, masuk, IP_DISH[n]), IN_PORT if port == masuk else port)
            for ip in luar:
                pasang((gs, masuk, ip), antar)

    return flow, bentrok


def buang_interface_tak_ada(tc_commands):
    """Buang perintah netem untuk link antena yang tidak ada di topo.py
    (satelit wilayah Penang tidak tersambung ke antena Dish1, Dish2, GS Makassar)."""
    hasil = []
    for iface, args in tc_commands:
        sw = int(iface.split('-eth', 1)[0][1:])
        port = C.port_of(iface)
        if C.is_sat(sw):
            tak_ada = C.wilayah(sw) == 2 and port in (C.PORT_UT1, C.PORT_GW, C.PORT_UT2)
        else:
            tak_ada = (sw in (C.ut1_dpid(), C.gw_dpid(), C.ut2_dpid())
                       and C.wilayah(port - 1) == 2)
        if not tak_ada:
            hasil.append((iface, args))
    return hasil
