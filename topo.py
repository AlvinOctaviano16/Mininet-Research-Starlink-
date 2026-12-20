# /home/octaviano16/Documents/Starlink-Research/mininet-implementation/topo.py

import argparse

from mininet.topo import Topo
from mininet.link import TCLink
from mininet.net import Mininet
from mininet.node import RemoteController, OVSKernelSwitch
from mininet.cli import CLI
from mininet.log import setLogLevel, info

import constellation as C

class StarlinkTopo(Topo):
    def build(self, pop_delay_ms=C.POP_DELAY_MS):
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
        fiber = {}
        if pop_delay_ms > 0:
            fiber = dict(cls=TCLink, delay=f'{pop_delay_ms:g}ms', max_queue_size=10000)
        self.addLink(pop, s_gw, port1=1, port2=1, **fiber)
        self.addLink(dish2, s_ut2, port1=1, port2=1)

        # ── Koneksi Antena ke Semua Satelit ────────────────────────
        # Port satelit (TETAP sama, antena selalu 3 port pertama):
        #   eth1 → antena UT1, eth2 → antena GW, eth3 → antena UT2
        #   eth4 dst → ISL ke satelit lain (formula target+3)
        for i in C.sat_nums():
            self.addLink(s_ut1, satellites[f's{i}'], port1=C.ant_port(i), port2=1)
            self.addLink(s_gw,  satellites[f's{i}'], port1=C.ant_port(i), port2=2)
            self.addLink(s_ut2, satellites[f's{i}'], port1=C.ant_port(i), port2=3)

        # ── ISL Full-Mesh ───────────────────────────────────────
        # Formula port: port ke node-x = x + 3
        # (eth1=UT1, eth2=GW, eth3=UT2, eth4+ = ISL)
        for i in C.sat_nums():
            for j in range(i + 1, C.N_SAT + 1):
                port_on_i = C.isl_port(j)
                port_on_j = C.isl_port(i)
                self.addLink(
                    satellites[f's{i}'],
                    satellites[f's{j}'],
                    port1=port_on_i,
                    port2=port_on_j
                )


def run(pop_delay_ms=C.POP_DELAY_MS):
    topo = StarlinkTopo(pop_delay_ms=pop_delay_ms)
    net  = Mininet(
        topo=topo,
        controller=lambda name: RemoteController(name, ip='127.0.0.1', port=6653),
        switch=OVSKernelSwitch,
        autoSetMacs=True
    )
    net.start()
    info('* Starlink Topology Started *\n')
    info('* Dish 1          : dish1 (10.0.0.1)   Bulukumba *\n')
    info('* Dish 2          : dish2 (10.0.0.2)   Pare-Pare *\n')
    info(f'* PoP             : pop (10.0.0.254)   Surabaya, fiber {pop_delay_ms:g} ms satu arah *\n')
    info(f'* Satellites      : s1 - s{C.N_SAT} ({C.N_SAT} OVS Switches - Full Mesh) *\n')
    info(f'* UT1 Antenna     : s{C.ut1_dpid()}  *\n')
    info(f'* GS Antenna      : s{C.gw_dpid()}  (Makassar) *\n')
    info(f'* UT2 Antenna     : s{C.ut2_dpid()}  *\n')
    CLI(net)
    net.stop()


# ✅ BUG FIX #5: _name=='main_' → __name__ == '__main__' (double underscore + format benar)
if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='Topologi Mininet Starlink')
    ap.add_argument('--pop-delay-ms', type=float, default=C.POP_DELAY_MS,
                    help='delay satu arah fiber GS-PoP (0 = tanpa delay, seperti dulu)')
    args = ap.parse_args()
    setLogLevel('info')
    run(args.pop_delay_ms)