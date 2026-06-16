# /home/octaviano16/Documents/Starlink-Research/mininet-implementation/topo.py

from mininet.topo import Topo
from mininet.net import Mininet
from mininet.node import RemoteController, OVSKernelSwitch
from mininet.cli import CLI
from mininet.log import setLogLevel, info

class StarlinkTopo(Topo):
    def build(self):
        # Menambahkan User Terminal
        user = self.addHost('user', ip='10.0.0.1/24', mac='00:00:00:00:00:01')

        # Menambahkan Ground Station
        ground_station = self.addHost('gateway', ip='10.0.0.254/24', mac='00:00:00:00:00:fe')

        # Menambahkan Node Satelit LEO (s1 - s9) dengan OpenFlow 1.3
        satellites = {}
        for i in range(1, 10):
            satellites[f's{i}'] = self.addSwitch(f's{i}', protocols='OpenFlow13', failMode='secure')

        # Switch Antena (Proxy)
        s_ut = self.addSwitch('s10', protocols='OpenFlow13', failMode='secure')
        s_gw = self.addSwitch('s11', protocols='OpenFlow13', failMode='secure')

        # Koneksi Host ke Antena masing-masing
        self.addLink(user,          s_ut, port1=1, port2=1)
        self.addLink(ground_station, s_gw, port1=1, port2=1)

        # Koneksi Antena ke 9 Satelit (Mimic Beam Steering)
        # Port 1 satelit  = ke User Terminal (s10)
        # Port 2 satelit  = ke Ground Station (s11)
        for i in range(1, 10):
            self.addLink(s_ut, satellites[f's{i}'], port1=i + 1, port2=1)
            self.addLink(s_gw, satellites[f's{i}'], port1=i + 1, port2=2)

        # ISL Full-Mesh: setiap satelit terhubung ke semua satelit lainnya
        # Formula port: port ke node-x = x + 2
        for i in range(1, 10):
            for j in range(i + 1, 10):
                port_on_i = j + 2
                port_on_j = i + 2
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
    info('* User Terminal  : user (10.0.0.1)   *\n')
    info('* Ground Station : gateway (10.0.0.254) *\n')
    info('* Satellites     : s1 - s9 (9 OVS Switches - Full Mesh) *\n')
    CLI(net)
    net.stop()


# ✅ BUG FIX #5: _name=='main_' → __name__ == '__main__' (double underscore + format benar)
if __name__ == '__main__':
    setLogLevel('info')
    run()