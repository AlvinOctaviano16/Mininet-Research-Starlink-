# /home/octaviano16/Documents/Starlink-Research/mininet-implementation/topo.py

import argparse

from mininet.topo import Topo
from mininet.link import TCLink
from mininet.net import Mininet
from mininet.node import RemoteController, OVSKernelSwitch
from mininet.cli import CLI
from mininet.log import setLogLevel, info

import constellation as C

def _fiber(delay_ms):
    """Parameter link darat ber-delay; {} bila delay 0."""
    if delay_ms <= 0:
        return {}
    return dict(cls=TCLink, delay=f'{delay_ms:g}ms', max_queue_size=10000)


class StarlinkTopo(Topo):
    def build(self, pop_delay_ms=C.POP_DELAY_MS, antar_pop_ms=C.ANTAR_POP_MS):
        # ── Dish 1 (Bulukumba) ──────────────────────────────────
        dish1 = self.addHost('dish1', ip='10.0.0.1/24',   mac='00:00:00:00:00:01')

        # ── Dish 2 (Pare-Pare) ──────────────────────────────────
        dish2 = self.addHost('dish2', ip='10.0.0.2/24',   mac='00:00:00:00:00:02')

        # ── PoP Surabaya: di belakang ground station Makassar ───
        pop = self.addHost('pop', ip='10.0.0.254/24', mac='00:00:00:00:00:fe')

        # ── Satelit LEO (s1-sN) ────────────────────────────────
        satellites = {}
        for i in C.sat_nums():
            satellites[f's{i}'] = self.addSwitch(
                f's{i}', protocols='OpenFlow13', failMode='secure'
            )

        # ── Switch Antena (dpid N+1..N+3, setelah satelit) ─
        s_ut1 = self.addSwitch(f's{C.ut1_dpid()}', protocols='OpenFlow13', failMode='secure')  # UT1 Bulukumba
        s_gw  = self.addSwitch(f's{C.gw_dpid()}',  protocols='OpenFlow13', failMode='secure')  # Gateway
        s_ut2 = self.addSwitch(f's{C.ut2_dpid()}', protocols='OpenFlow13', failMode='secure')  # UT2 Pare-Pare

        # ── Koneksi Host ke Antena ──────────────────────────────
        self.addLink(dish1, s_ut1, port1=1, port2=1)
        # Antena GS → PoP lewat fiber darat (controller tidak menyentuh port ini).
        self.addLink(pop, s_gw, port1=1, port2=1, **_fiber(pop_delay_ms))
        self.addLink(dish2, s_ut2, port1=1, port2=1)

        # ── Koneksi Antena ke Semua Satelit ────────────────────────
        # Port satelit (TETAP sama, antena selalu 3 port pertama):
        #   eth1 → antena UT1, eth2 → antena GW, eth3 → antena UT2
        #   eth4 dst → ISL ke satelit lain (formula target+3)
        # Mode tiga dish: eth4 → UT3, eth5 → GS Malaysia, ISL mulai eth6.
        for i in C.sats_wilayah(1):
            self.addLink(s_ut1, satellites[f's{i}'], port1=C.ant_port(i), port2=1)
            self.addLink(s_gw,  satellites[f's{i}'], port1=C.ant_port(i), port2=2)
            self.addLink(s_ut2, satellites[f's{i}'], port1=C.ant_port(i), port2=3)

        # ── Wilayah Penang (mode tiga dish) ────────────────────────
        if C.TIGA_DISH:
            dish3 = self.addHost('dish3', ip='10.0.0.3/24',   mac='00:00:00:00:00:03')
            pop2  = self.addHost('pop2',  ip='10.0.0.253/24', mac='00:00:00:00:00:fd')
            s_ut3 = self.addSwitch(f's{C.ut3_dpid()}', protocols='OpenFlow13', failMode='secure')
            s_gw2 = self.addSwitch(f's{C.gw2_dpid()}', protocols='OpenFlow13', failMode='secure')
            self.addLink(dish3, s_ut3, port1=1, port2=1)
            self.addLink(pop2, s_gw2, port1=1, port2=1,
                         **_fiber(C.POP_DELAY_MY_MS if pop_delay_ms > 0 else 0))
            for i in C.sats_wilayah(2):
                self.addLink(s_ut3, satellites[f's{i}'], port1=C.ant_port(i), port2=C.PORT_UT3)
                self.addLink(s_gw2, satellites[f's{i}'], port1=C.ant_port(i), port2=C.PORT_GW2)
            # Jalur darat antar wilayah: GS Makassar → PoP Surabaya → internet
            # → PoP Malaysia → GS Malaysia.
            darat = antar_pop_ms
            if pop_delay_ms > 0:
                darat += pop_delay_ms + C.POP_DELAY_MY_MS
            self.addLink(s_gw, s_gw2, port1=C.port_antar_gs(), port2=C.port_antar_gs(),
                         **_fiber(darat))

        # ── ISL Full-Mesh (mode tiga dish: hanya dalam satu wilayah) ──
        # Formula port: port ke node-x = x + 3
        # (eth1=UT1, eth2=GW, eth3=UT2, eth4+ = ISL)
        for i in C.sat_nums():
            for j in range(i + 1, C.N_SAT + 1):
                if C.wilayah(i) != C.wilayah(j):
                    continue
                port_on_i = C.isl_port(j)
                port_on_j = C.isl_port(i)
                self.addLink(
                    satellites[f's{i}'],
                    satellites[f's{j}'],
                    port1=port_on_i,
                    port2=port_on_j
                )


def run(pop_delay_ms=C.POP_DELAY_MS, antar_pop_ms=C.ANTAR_POP_MS):
    topo = StarlinkTopo(pop_delay_ms=pop_delay_ms, antar_pop_ms=antar_pop_ms)
    net  = Mininet(
        topo=topo,
        controller=lambda name: RemoteController(name, ip='127.0.0.1', port=6653),
        switch=OVSKernelSwitch,
        autoSetMacs=True
    )
    net.start()
    info('* Starlink Topology Started *\n')
    info(f"* Dish 1          : dish1 (10.0.0.1)   {'Gowa' if C.TIGA_DISH else 'Bulukumba'} *\n")
    info('* Dish 2          : dish2 (10.0.0.2)   Pare-Pare *\n')
    info(f'* PoP             : pop (10.0.0.254)   Surabaya, fiber {pop_delay_ms:g} ms satu arah *\n')
    info(f'* Satellites      : s1 - s{C.N_SAT} ({C.N_SAT} OVS Switches - Full Mesh) *\n')
    info(f'* UT1 Antenna     : s{C.ut1_dpid()}  *\n')
    info(f'* GS Antenna      : s{C.gw_dpid()}  (Makassar) *\n')
    info(f'* UT2 Antenna     : s{C.ut2_dpid()}  *\n')
    if C.TIGA_DISH:
        info('* Mode tiga dish  : ISL hanya dalam satu wilayah *\n')
        info(f'* Dish 3          : dish3 (10.0.0.3)   Penang, antena s{C.ut3_dpid()} *\n')
        info(f'* PoP Malaysia    : pop2 (10.0.0.253), antena GS s{C.gw2_dpid()} *\n')
        info(f'* Slot satelit    : s1-s{C.N_SAT // 2} Sulawesi, s{C.N_SAT // 2 + 1}-s{C.N_SAT} Penang *\n')
    CLI(net)
    net.stop()


# ✅ BUG FIX #5: _name=='main_' → __name__ == '__main__' (double underscore + format benar)
if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='Topologi Mininet Starlink')
    ap.add_argument('--pop-delay-ms', type=float, default=C.POP_DELAY_MS,
                    help='delay satu arah fiber GS-PoP (0 = tanpa delay, seperti dulu)')
    ap.add_argument('--tiga-dish', action='store_true',
                    help='tambah dish3 Penang, GS dan PoP Malaysia (80 slot satelit)')
    ap.add_argument('--antar-pop-ms', type=float, default=C.ANTAR_POP_MS,
                    help='delay satu arah PoP Surabaya - PoP Malaysia (mode tiga dish)')
    args = ap.parse_args()
    if args.tiga_dish:
        C.aktifkan_tiga_dish()
    setLogLevel('info')
    run(args.pop_delay_ms, args.antar_pop_ms)