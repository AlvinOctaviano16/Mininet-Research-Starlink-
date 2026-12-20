#!/usr/bin/env python3
"""Generator visualisasi topologi Mininet → file .mn untuk MiniEdit.

MiniEdit (mininet/examples/miniedit.py) adalah GUI editor/visualizer BAWAAN
Mininet. Ia membaca topologi dari file .mn (JSON). Script ini mengekstrak
topologi LANGSUNG dari StarlinkTopo di topo.py (SUMBER TUNGGAL — anti-drift),
menghitung layout kanvas otomatis, lalu menulis starlink.mn.

Read-only terhadap topo.py; tidak menjalankan Mininet (tanpa sudo).

Pakai:
    ./env/bin/python3 make_miniedit_topo.py            # → starlink.mn
    ./env/bin/python3 make_miniedit_topo.py --logical  # hanya 3-ISL/sat (bersih)

Buka di MiniEdit:
    sudo python3 /usr/lib/python3.14/site-packages/mininet/examples/miniedit.py
    # File → Open → starlink.mn
"""

import argparse
import json
import math
import os

from topo import StarlinkTopo

OUT_DEFAULT = "starlink.mn"

# ── Layout kanvas (piksel, y ke bawah — konvensi Tk) ────────────────────────
SAT_CX, SAT_CY, SAT_R = 780, 360, 300          # lingkaran 15 satelit
ANT_Y, HOST_Y = 760, 880                        # baris antena & host di bawah
ANT_X = {"s16": 300, "s17": 780, "s18": 1260}   # UT1 / GW / UT2
HOST_POS = {"dish1": (300, HOST_Y),             # Dish 1 Bulukumba
            "pop": (780, HOST_Y),               # PoP Surabaya (di belakang GS)
            "dish2": (1260, HOST_Y)}            # Dish 2 Pare-Pare
CTRL_POS = (90, 90)                             # Ryu c0


def _sat_xy(idx, n):
    """Posisi satelit ke-idx (0-based) pada lingkaran, mulai dari atas."""
    ang = -math.pi / 2 + 2 * math.pi * idx / n
    return SAT_CX + SAT_R * math.cos(ang), SAT_CY + SAT_R * math.sin(ang)


def build_positions():
    """Peta nama-node → (x, y)."""
    pos = {}
    for i in range(1, 16):
        pos[f"s{i}"] = _sat_xy(i - 1, 15)
    for name, x in ANT_X.items():
        pos[name] = (x, ANT_Y)
    pos.update(HOST_POS)
    return pos


def logical_isl_edges(topo):
    """Subset 'logis': tiap satelit maks 3 ISL terdekat (mendekati controller
    self.G, §3). Karena topo.py TIDAK menyimpan jarak ISL (itu dari ephemeris),
    di sini kita pakai jarak KANVAS sebagai proksi visual agar hasil bersih.
    HANYA untuk mode --logical (bukan topologi fisik sebenarnya)."""
    pos = build_positions()
    sats = [f"s{i}" for i in range(1, 16)]
    want = set()
    for a in sats:
        dists = sorted(
            (math.dist(pos[a], pos[b]), b) for b in sats if b != a
        )
        for _, b in dists[:3]:
            want.add(tuple(sorted((a, b))))
    return want


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=OUT_DEFAULT, help=f"file keluaran (default {OUT_DEFAULT})")
    ap.add_argument("--logical", action="store_true",
                    help="hanya tampilkan 3-ISL/satelit (proksi kanvas) — kurangi hairball")
    args = ap.parse_args()

    topo = StarlinkTopo()
    pos = build_positions()

    hosts, switches, links_out = [], [], []

    # ── Hosts ───────────────────────────────────────────────────────────────
    for n, name in enumerate(topo.hosts(), start=1):
        info = topo.nodeInfo(name)
        x, y = pos[name]
        opts = {"hostname": name, "nodeNum": n, "sched": "host"}
        if info.get("ip"):
            opts["ip"] = info["ip"].split("/")[0]
        hosts.append({"number": str(n), "x": str(x), "y": str(y), "opts": opts})

    # ── Switches (satelit s1-s15 + antena s16/s17/s18) ───────────────────────
    for name in topo.switches():
        num = int(name[1:])
        x, y = pos[name]
        opts = {"controllers": ["c0"], "switchType": "ovs",
                "hostname": name, "nodeNum": num, "netflow": "0",
                "sflow": "0", "dpctl": ""}
        switches.append({"number": str(num), "x": str(x), "y": str(y), "opts": opts})

    # ── Links ─────────────────────────────────────────────────────────────
    keep = logical_isl_edges(topo) if args.logical else None
    n_full = n_drawn = 0
    for a, b in topo.links():
        n_full += 1
        # Mode logical: buang ISL sat-sat yang bukan 3-terdekat (antena & host tetap)
        if keep is not None and a.startswith("s") and b.startswith("s"):
            an, bn = int(a[1:]), int(b[1:])
            if an <= 15 and bn <= 15 and tuple(sorted((a, b))) not in keep:
                continue
        links_out.append({"src": a, "dest": b, "opts": {}})
        n_drawn += 1

    controllers = [{
        "x": str(CTRL_POS[0]), "y": str(CTRL_POS[1]),
        "opts": {"controllerType": "remote", "hostname": "c0",
                 "remoteIP": "127.0.0.1", "remotePort": 6653},
    }]

    doc = {
        "version": "2",
        "controllers": controllers,
        "hosts": hosts,
        "switches": switches,
        "links": links_out,
        "application": {
            "ipBase": "10.0.0.0/24", "startCLI": "0", "terminalType": "xterm",
            "switchType": "ovs", "dpctl": "",
            "openFlowVersions": {"ovsOf10": "0", "ovsOf11": "0",
                                 "ovsOf12": "0", "ovsOf13": "1"},
        },
    }

    with open(args.out, "w") as f:
        json.dump(doc, f, sort_keys=True, indent=4, separators=(",", ": "))

    mode = "LOGIS (3-ISL/sat)" if args.logical else "FISIK (full-mesh)"
    print(f"✔ {args.out} ditulis — mode {mode}")
    print(f"  node : {len(hosts)} host + {len(switches)} switch + 1 controller")
    print(f"  link : {n_drawn} digambar (dari {n_full} fisik di topo.py)")
    print(f"\nBuka di MiniEdit:")
    print(f"  sudo python3 /usr/lib/python3.14/site-packages/mininet/examples/miniedit.py")
    print(f"  → File → Open → {os.path.abspath(args.out)}")


if __name__ == "__main__":
    main()
