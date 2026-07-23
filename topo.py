# /home/octaviano16/Documents/Starlink-Research/mininet-implementation/topo.py

from mininet.topo import Topo
from mininet.net import Mininet
from mininet.node import RemoteController, OVSKernelSwitch
from mininet.cli import CLI
from mininet.log import setLogLevel, info

class StarlinkTopo(Topo):
    def build(self):
        # ── User Terminal 1 (Bulukumba) ─────────────────────────
        user1 = self.addHost('user',  ip='10.0.0.1/24',   mac='00:00:00:00:00:01')

        # ── User Terminal 2 (Pare-Pare) — BARU ──────────────────
        user2 = self.addHost('user2', ip='10.0.0.2/24',   mac='00:00:00:00:00:02')

        # ── Gateway (Makassar Ground Station) ───────────────────
        ground_station = self.addHost('gateway', ip='10.0.0.254/24', mac='00:00:00:00:00:fe')

        # ── Satelit LEO (s1-s15) ────────────────────────────────
        satellites = {}
        for i in range(1, 16):
            satellites[f's{i}'] = self.addSwitch(
                f's{i}', protocols='OpenFlow13', failMode='secure'
            )

        # ── Switch Antena (digeser ke s16/s17/s18 karena satelit kini s1-s15) ─
        s_ut1 = self.addSwitch('s16', protocols='OpenFlow13', failMode='secure')  # UT1 Bulukumba
        s_gw  = self.addSwitch('s17', protocols='OpenFlow13', failMode='secure')  # Gateway
        s_ut2 = self.addSwitch('s18', protocols='OpenFlow13', failMode='secure')  # UT2 Pare-Pare

        # ── Koneksi Host ke Antena ──────────────────────────────
        self.addLink(user1,          s_ut1, port1=1, port2=1)
        self.addLink(ground_station, s_gw,  port1=1, port2=1)
        self.addLink(user2,          s_ut2, port1=1, port2=1)   # BARU

        # ── Koneksi Antena ke 15 Satelit ────────────────────────
        # Port satelit (TETAP sama, antena selalu 3 port pertama):
        #   eth1 → s16 (UT1 Bulukumba)
        #   eth2 → s17 (Gateway)
        #   eth3 → s18 (UT2 Pare-Pare)
        #   eth4-eth18 → ISL ke 14 satelit lain (formula target+3)
        for i in range(1, 16):
            self.addLink(s_ut1, satellites[f's{i}'], port1=i + 1, port2=1)
            self.addLink(s_gw,  satellites[f's{i}'], port1=i + 1, port2=2)
            self.addLink(s_ut2, satellites[f's{i}'], port1=i + 1, port2=3)

        # ── ISL Full-Mesh ───────────────────────────────────────
        # Formula port: port ke node-x = x + 3
        # (eth1=UT1, eth2=GW, eth3=UT2, eth4+ = ISL)
        for i in range(1, 16):
            for j in range(i + 1, 16):
                port_on_i = j + 3
                port_on_j = i + 3
                self.addLink(
                    satellites[f's{i}'],
                    satellites[f's{j}'],
                    port1=port_on_i,
                    port2=port_on_j
                )


def run():
    topo = StarlinkTopo()
    net  = Mininet(
        topo=topo,
        controller=lambda name: RemoteController(name, ip='127.0.0.1', port=6653),
        switch=OVSKernelSwitch,
        autoSetMacs=True
    )
    net.start()
    info('* Starlink Topology Started *\n')
    info('* User Terminal 1 : user  (10.0.0.1)   Bulukumba *\n')
    info('* User Terminal 2 : user2 (10.0.0.2)   Pare-Pare *\n')
    info('* Ground Station  : gateway (10.0.0.254) Makassar *\n')
    info('* Satellites      : s1 - s15 (15 OVS Switches - Full Mesh) *\n')
    info('* UT1 Antenna     : s16  *\n')
    info('* Gateway Antenna : s17  *\n')
    info('* UT2 Antenna     : s18  *\n')
    CLI(net)
    net.stop()


# ✅ BUG FIX #5: _name=='main_' → __name__ == '__main__' (double underscore + format benar)
if __name__ == '__main__':
    setLogLevel('info')
    run()