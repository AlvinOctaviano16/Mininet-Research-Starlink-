from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from ryu.ofproto import ofproto_v1_3
from ryu.lib import hub
from ryu.topology import event, switches
from ryu.topology.api import get_switch, get_link
import networkx as nx
import json
import math
import os
import subprocess
import time

class StarlinkController(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    # Radar LDDP
    _CONTEXTS = {'switches': switches.Switches}

    def __init__(self, *args, **kwargs):
        super(StarlinkController, self).__init__(*args, **kwargs)

        # Sesi Switch s1-s9
        self.datapaths = {}
        # Inisialisasi Grafik Mesh Jaringan
        self.G = nx.Graph()
        # DeadSwitch
        self.dead_links = set()
        self.switch_health = {}
        self.heartbeat_thread = hub.spawn(self._monitor_heartbeat)
        # DeadPort
        self.dead_ports = set()
        self.force_handover = False

        # ─── CHANGE ①+⑤: State aktif untuk make-before-break handover ───────
        self.active_ingress = None
        self.active_egress  = None
        self.active_path    = []

        # FIX ③: Lacak nama satelit FISIK (bukan nama slot) untuk deteksi
        # handover yang benar.
        self.active_ingress_name = None
        self.active_egress_name  = None
        self.active_ingress_ut2      = None
        self.active_ingress_ut2_name = None
        self.active_egress_ut2       = None
        self.active_egress_ut2_name  = None
        self.active_path_ut2         = []
        # ─────────────────────────────────────────────────────────────────────

        # ── QCS1 FIX [TAMBAHAN BARU] ─────────────────────────────────────────
        # Lacak routing mode aktif saat ini:
        #   "multi-hop"    → routing normal via ISL antar satelit
        #   "bent-pipe"    → satu satelit sekaligus ingress dan egress
        #   "no-satellite" → tidak ada satelit di atas horizon
        # Field ini ditulis ke controller_state.json dan dibaca oleh index.html.
        self.active_routing_mode = "multi-hop"
        # ─────────────────────────────────────────────────────────────────────

        # ─── CHANGE ⑥: Handover Transient State ──────────────────────────────
        self.handover_transient_until = 0.0
        self.handover_transient_type  = None

        # ─── CHANGE ⑥: Parameter Model Kualitas Link ─────────────────────────
        self.BASE_LOSS_UPLINK    = 0.20
        self.BASE_LOSS_DOWNLINK  = 0.08
        self.BASE_LOSS_GW        = 0.005
        self.TRANSIENT_LOSS_ADD  = 6.0

        # FIX ①: Durasi transient 3.0s
        self.TRANSIENT_DURATION  = 3.0

        # FIX ④: Hysteresis egress
        self.EGRESS_HYSTERESIS_KM = 15.0
        # ─────────────────────────────────────────────────────────────────────

        self.logger.info("Memuat Data Ephemeris (JSON)...")
        self.ephemeris_data = self.load_ephemeris()
        self.timestep_interval = self.ephemeris_data.get('timestep_seconds', 1)
        self.current_step_index = 0

        self.speed_of_light = 299792.458
        self.max_isl_distance_km = 2500.0
        self.min_elevation_deg = 25.0

        self.sim_thread = hub.spawn(self._simulation_loop)

    def load_ephemeris(self):
        """Fungsi untuk mengambil data ephemeris dari find_satellite.py"""
        try:
            with open('mesh_ephemeris_dynamic.json', 'r') as f:
                data = json.load(f)
            self.logger.info("Ephemeris Data Loaded Successfully")
            return data
        except FileNotFoundError:
            self.logger.error("Ephemeris file not found")
            return {}
        except json.JSONDecodeError:
            self.logger.error("Error decoding JSON file")
            return {}

    @set_ev_cls(ofp_event.EventOFPEchoReply, MAIN_DISPATCHER)
    def echo_reply_handler(self, ev):
        """Telinga untuk menangkap balasan Heartbeat dari satellite"""
        dpid = ev.msg.datapath.id
        if dpid in self.switch_health:
            self.switch_health[dpid] = time.time()

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        """Fungsi dipanggil otomatis setiap s1-s9 terhubung ke controller"""
        datapath = ev.msg.datapath
        dpid = datapath.id
        self.datapaths[dpid] = datapath
        self.switch_health[dpid] = time.time()
        self.logger.info(f"Switch Satellites {datapath.id} connected")

        # ── Q10 FIX: Bersihkan stale flows dari sesi sebelumnya ──────────
        self._clear_flows_on_switch(datapath)
        self.logger.info(f"🧹 [STARTUP] Stale flows dibersihkan dari s{dpid}")

    @set_ev_cls(event.EventLinkDelete, MAIN_DISPATCHER)
    def link_delete_handler(self, ev):
        """Telinga untuk mendengarkan jika ada kabel laser antar-satelit yang putus"""
        src = ev.link.src.dpid
        dst = ev.link.dst.dpid

        if src in [10, 11, 12] or dst in [10, 11, 12]:
            return

        self.logger.warning(f"🚨 [RADAR LLDP] ALERT: Link Laser s{src} <---> s{dst} PUTUS!")

        node_src = f"s{src}"
        node_dst = f"s{dst}"

        self.dead_links.add((node_src, node_dst))
        self.dead_links.add((node_dst, node_src))
        if self.G.has_edge(node_src, node_dst):
            self.G.remove_edge(node_src, node_dst)
            self.logger.info(f"🛠️ [SELF-HEALING] Jalur s{src}-s{dst} dicoret dari peta rute.")

    @set_ev_cls(event.EventLinkAdd, MAIN_DISPATCHER)
    def link_add_handler(self, ev):
        """Telinga untuk mendengarkan jika ada kabel laser antar-satelit yang pulih.

        MASALAH LAMA:
          Handler ini tidak ada sama sekali. Sekali link masuk ke dead_links,
          tidak pernah dihapus — meski link sudah up kembali di Mininet.
          Akibatnya panel Dead Links di website menumpuk terus dan
          update_network_graph() tidak pernah menambahkan edge kembali ke graf.

        SOLUSI:
          Tangkap EventLinkAdd dari LLDP discovery. Hapus pasangan link dari
          dead_links dan paksa handover agar rute dihitung ulang dengan
          mempertimbangkan link yang baru pulih.
        """
        src = ev.link.src.dpid
        dst = ev.link.dst.dpid

        if src in [10, 11, 12] or dst in [10, 11, 12]:
            return

        node_src = f"s{src}"
        node_dst = f"s{dst}"

        recovered = False
        if (node_src, node_dst) in self.dead_links:
            self.dead_links.discard((node_src, node_dst))
            self.dead_links.discard((node_dst, node_src))
            recovered = True

        if recovered:
            self.logger.info(
                f"✅ [RADAR LLDP] RECOVERY: Link Laser s{src} <---> s{dst} PULIH!")
            self.force_handover = True

    @set_ev_cls(event.EventSwitchLeave, MAIN_DISPATCHER)
    def switch_leave_handler(self, ev):
        """Telinga untuk mendengarkan jika ada Switch/Satelit yang mati total"""
        switch_id = ev.switch.dp.id
        self.logger.error(f"💥 [RADAR LLDP] CRITICAL: Satelit s{switch_id} MATI TOTAL!")

        if switch_id in self.datapaths:
            del self.datapaths[switch_id]

    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    def port_status_handler(self, ev):
        """Telinga untuk mendengarkan jika ada Port yang mati"""
        msg = ev.msg
        dp = msg.datapath
        ofp = dp.ofproto
        port = msg.desc

        if dp.id not in range(1, 10):
            return

        if msg.reason == ofp.OFPPR_MODIFY or msg.reason == ofp.OFPPR_DELETE:
            if port.state & ofp.OFPPS_LINK_DOWN:
                if (dp.id, port.port_no) not in self.dead_ports:
                    self.logger.error(f"💥 [RADAR PORT] CRITICAL: Port {port.port_no} pada Satelit s{dp.id} MATI!")
                    self.dead_ports.add((dp.id, port.port_no))
                    self.force_handover = True
            else:
                if (dp.id, port.port_no) in self.dead_ports:
                    self.logger.info(f"✅ [RADAR PORT] INFO: Port {port.port_no} pada Satelit s{dp.id} HIDUP Kembali!")
                    self.dead_ports.remove((dp.id, port.port_no))
                    self.force_handover = True

    def _monitor_heartbeat(self):
        """Loop latar belakang untuk mengirimkan Echo Request"""
        hub.sleep(10)

        for dpid in self.switch_health:
            self.switch_health[dpid] = time.time()

        while True:
            hub.sleep(2)

            for dpid, datapath in list(self.datapaths.items()):
                if dpid in self.switch_health:
                    if time.time() - self.switch_health[dpid] > 6.0:
                        self.logger.error(f"💥 [RADAR LLDP] CRITICAL: Satelit s{dpid} MATI TOTAL (Heartbeat Timeout)!")
                        if dpid in self.datapaths:
                            del self.datapaths[dpid]
                        if dpid in self.switch_health:
                            del self.switch_health[dpid]

                        node_name = f"s{dpid}"
                        if self.G.has_node(node_name):
                            self.G.remove_node(node_name)
                        continue

                parser = datapath.ofproto_parser
                req = parser.OFPEchoRequest(datapath, data=b'Ryu_Heartbeat')
                datapath.send_msg(req)

    # ── QCS1 FIX [SIGNATURE BERUBAH] ─────────────────────────────────────────
    # SEBELUM: write_state(self, ingress, egress, best_path)
    # SESUDAH: write_state(self, ingress, egress, best_path, routing_mode="multi-hop")
    #
    # Dua perubahan di dalam fungsi ini:
    # 1. Parameter routing_mode ditambahkan dan ditulis ke JSON.
    #    Frontend menggunakan field ini untuk menampilkan label BENT-PIPE.
    # 2. handover_type sekarang di-reset ke None jika transient sudah selesai.
    #    SEBELUMNYA: field ini tetap berisi tipe handover terakhir (misal "INGRESS")
    #    meskipun handover_transient sudah False — menyesatkan pembaca JSON.
    #    SESUDAH: None jika tidak sedang transient, tipe handover jika sedang transient.
    def write_state(self, ingress, egress, best_path, routing_mode="multi-hop"):
        """Tulis kondisi jaringan aktual ke file untuk dibaca website"""

        dead_links_list = [list(pair) for pair in self.dead_links]
        dead_ports_list = [list(pair) for pair in self.dead_ports]

        # ── ENHANCEMENT: Ekstrak edge ISL aktif dari graph ──────────
        # Frontend butuh tahu link mana yang AKTIF (max 3 per satelit)
        # vs link fisik (full mesh 36). Tanpa data ini, frontend
        # menampilkan semua link fisik yang terlihat kacau.
        #
        # Deduplikasi: edge bidirectional → simpan hanya satu arah
        # untuk menghindari double render di Cesium.
        active_isl_edges = []
        seen = set()
        for u, v in self.G.edges():
            pair = tuple(sorted([u, v]))
            if pair not in seen:
                seen.add(pair)
                active_isl_edges.append(list(pair))
        # ────────────────────────────────────────────────────────────

        now = time.time()

        # ── QCS1 FIX: Reset handover_type ke None jika transient sudah selesai ──
        # SEBELUMNYA: "handover_type": self.handover_transient_type
        # → selalu menulis tipe terakhir meski handover_transient sudah False
        # SESUDAH: None jika tidak sedang dalam periode transient
        current_hw_type = (
            self.handover_transient_type
            if now < self.handover_transient_until
            else None
        )
        # ─────────────────────────────────────────────────────────────────────

        state = {
            "timestamp": now,
            "ingress": ingress,
            "egress": egress,
            "active_route": best_path,
            # ── UT2 fields ──────────────────────────────────────────
            "ingress_ut2": self.active_ingress_ut2,
            "egress_ut2": self.active_egress_ut2,
            "active_route_ut2": self.active_path_ut2,
            # ── Egress UT1 eksplisit (Opsi B: bisa beda dari egress) ─
            "egress_ut1": self.active_egress,
            # ────────────────────────────────────────────────────────
            "routing_mode": routing_mode,
            "active_isl_edges": active_isl_edges, 
            "dead_links": dead_links_list,
            "dead_ports": dead_ports_list,
            "active_nodes": sorted(
                [f"s{dpid}" for dpid in self.datapaths.keys() if dpid not in (10, 11, 12)]),
            "handover_transient": now < self.handover_transient_until,
            # ── QCS1 FIX: gunakan current_hw_type (bisa None) ───────────────
            "handover_type": current_hw_type
            # ─────────────────────────────────────────────────────────────────
        }

        tmp = "controller_state.json.tmp"
        with open(tmp, 'w') as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, "controller_state.json")

    def _simulation_loop(self):
        """Jantung dari Dynamic Routing dengan Make-Before-Break handover."""
        hub.sleep(5)
        self.logger.info("+++ Starting Reactive Simulation Loop (Make-Before-Break)... +++")

        # ── QF2 FIX: Track timestamp_wita, bukan file mtime ─────
        last_timestamp_wita = None
        # ─────────────────────────────────────────────────────────
        tick = 0

        while True:
            # 1. Cek apakah file ada dan sudah diperbarui
            try:
                current_mod_time = os.path.getmtime('mesh_ephemeris_dynamic.json')
            except OSError:
                hub.sleep(1)
                continue

            # Quick check: jika file tidak berubah sama sekali, skip
            # Ini menghindari baca file setiap 0.5 detik saat idle
            if not self.force_handover:
                try:
                    with open('mesh_ephemeris_dynamic.json', 'r') as f:
                        peek = json.load(f)
                    current_wita = peek.get('timestamp_wita')
                    if current_wita == last_timestamp_wita:
                        hub.sleep(0.5)
                        continue
                except (OSError, json.JSONDecodeError):
                    hub.sleep(0.5)
                    continue
            self.logger.info(f"--- [Mendeteksi Perubahan Posisi Satelit - Tick {tick}] ---")

            self.ephemeris_data = self.load_ephemeris()

            if not self.ephemeris_data or 'satellites' not in self.ephemeris_data:
                self.logger.warning("⏳ File JSON sedang ditulis oleh Radar. Menunggu siklus berikutnya...")
                last_mod_time = 0
                hub.sleep(1)
                continue

            self.current_step_index = 0
            # ── QF2 FIX: Simpan timestamp untuk perbandingan berikutnya ──
            last_timestamp_wita = self.ephemeris_data.get('timestamp_wita')
            # ─────────────────────────────────────────────────────────────
            self.update_network_graph()

            (ingress_sat, ingress_name, egress_sat, egress_name,
             ingress_ut2, ingress_ut2_name, egress_ut2, egress_ut2_name,
             sat_path_ut1, sat_path_ut2) = self.calculate_handover_points()

            all_sat_names = {
                data['name']
                for data in self.ephemeris_data['satellites'].values()
            }

            for attr in ('active_ingress_name', 'active_egress_name',
                         'active_ingress_ut2_name', 'active_egress_ut2_name'):
                val = getattr(self, attr)
                if val and val not in all_sat_names:
                    self.logger.warning(f"⚠ [STALE] {attr}={val} hilang dari ephemeris — paksa handover")
                    setattr(self, attr, None)
                    self.force_handover = True

            # ── QCS1 FIX [TAMBAHAN BARU]: Deteksi kondisi bent-pipe ──────────
            # Bent-pipe terjadi ketika ingress == egress, artinya hanya ada
            # satu satelit yang tersedia di atas horizon saat ini.
            # Kondisi ini HARUS dideteksi sebelum logika handover agar
            # routing_mode yang benar ditulis ke controller_state.json.
            # ── OPSI B + Poin 3: Tentukan routing mode & no-satellite ──
            # UT1 dianggap "no-route" jika Dijkstra tidak menemukan path
            # (tidak ada satelit elevasi ≥25° ATAU graph terputus ke GW).
            ut1_has_route = bool(sat_path_ut1)
            ut2_has_route = bool(sat_path_ut2)

            # Bent-pipe: path hanya 1 satelit (ingress == egress)
            ut1_bent = ut1_has_route and len(sat_path_ut1) == 1
            ut2_bent = ut2_has_route and len(sat_path_ut2) == 1

            if not ut1_has_route:
                self.logger.error("🛑 [NO-SAT UT1] Tidak ada satelit melayani UT1 / tak terhubung ke GW")
            if not ut2_has_route:
                self.logger.error("🛑 [NO-SAT UT2] Tidak ada satelit melayani UT2 / tak terhubung ke GW")

            if ut1_bent:
                self.logger.warning(f"⚠ [BENT-PIPE UT1] Single satellite {ingress_name} ({ingress_sat})")
            if ut2_bent:
                self.logger.warning(f"⚠ [BENT-PIPE UT2] Single satellite {ingress_ut2_name} ({ingress_ut2})")

            # routing_mode global untuk frontend (prioritas UT1)
            if not ut1_has_route and not ut2_has_route:
                routing_mode = "no-satellite"
            elif ut1_bent or ut2_bent:
                routing_mode = "bent-pipe"
            else:
                routing_mode = "multi-hop"
            # ─────────────────────────────────────────────────────────────────

            # ── Deteksi handover: bandingkan ingress & egress KEDUA UT ──
            handover_needed = (
                ingress_name      != self.active_ingress_name      or
                egress_name       != self.active_egress_name       or
                ingress_ut2_name  != self.active_ingress_ut2_name  or
                egress_ut2_name   != self.active_egress_ut2_name    or
                self.force_handover
            )
            self.force_handover = False

            # Minimal salah satu UT harus punya rute agar ada yang di-install
            if (ut1_has_route or ut2_has_route) and handover_needed:
                # Klasifikasi tipe handover (berbasis UT1 untuk label utama)
                ingress_changed = (ingress_name != self.active_ingress_name) and self.active_ingress_name
                egress_changed  = (egress_name  != self.active_egress_name)  and self.active_egress_name
                if ingress_changed and egress_changed:
                    hw_event_type = 'FULL'
                elif ingress_changed:
                    hw_event_type = 'INGRESS'
                elif egress_changed:
                    hw_event_type = 'EGRESS'
                else:
                    hw_event_type = 'RELAY'

                self.logger.info(
                    f"🔀 [HANDOVER/{hw_event_type}] "
                    f"UT1: {self.active_ingress_name}→{ingress_name}/{self.active_egress_name}→{egress_name} | "
                    f"UT2: {self.active_ingress_ut2_name}→{ingress_ut2_name}/{self.active_egress_ut2_name}→{egress_ut2_name}"
                )

                self.handover_transient_until = time.time() + self.TRANSIENT_DURATION
                self.handover_transient_type  = hw_event_type

                # ── STEP 1 — MAKE: install pipe baru (IN_PORT matching) ──
                # UT1 pipe: naik bawa {.254, .2}, turun bawa .1
                # UT2 pipe: naik bawa {.254, .1}, turun bawa .2
                if sat_path_ut1:
                    self._install_satellite_pipe(
                        sat_path_ut1, access_port=1,
                        up_dsts=('10.0.0.254', '10.0.0.2'), down_dst='10.0.0.1')
                if sat_path_ut2:
                    self._install_satellite_pipe(
                        sat_path_ut2, access_port=3,
                        up_dsts=('10.0.0.254', '10.0.0.1'), down_dst='10.0.0.2')

                self._install_antenna_flows_v2(
                    ingress_sat, egress_sat, ingress_ut2, egress_ut2)

                hub.sleep(0.1)

                # ── STEP 2 — BREAK: hapus HANYA node yang tak lagi dipakai ──
                old_nodes = set(self.active_path) | set(self.active_path_ut2)
                new_nodes = set(sat_path_ut1 or []) | set(sat_path_ut2 or [])
                for node in (old_nodes - new_nodes):
                    nid = int(node[1:])
                    if nid in self.datapaths:
                        self.logger.info(f"🧹 [CLEANUP] Hapus flow stale dari {node}")
                        self._clear_flows_on_switch(self.datapaths[nid])

                # ── Update state ─────────────────────────────────────
                self.active_ingress          = ingress_sat
                self.active_egress           = egress_sat
                self.active_ingress_name     = ingress_name
                self.active_egress_name      = egress_name
                self.active_path             = sat_path_ut1 or []
                self.active_ingress_ut2      = ingress_ut2
                self.active_ingress_ut2_name = ingress_ut2_name
                self.active_egress_ut2       = egress_ut2
                self.active_egress_ut2_name  = egress_ut2_name
                self.active_path_ut2         = sat_path_ut2 or []
                self.active_routing_mode     = routing_mode

                self.write_state(ingress_sat, egress_sat,
                                 sat_path_ut1 or [], routing_mode=routing_mode)

            elif ut1_has_route or ut2_has_route:
                # Tidak ada handover, tulis state terkini
                self.write_state(ingress_sat, egress_sat,
                                 self.active_path, routing_mode=routing_mode)
            else:
                # Poin 3: kedua UT tidak punya rute
                self.write_state(None, None, [], routing_mode="no-satellite")

            tick += 1

    def _compute_path(self, src, dst):
        """Hitung shortest path. Mengembalikan [src] jika src==dst (bent-pipe)."""
        if not src or not dst:
            return None
        try:
            return nx.shortest_path(self.G, source=src, target=dst, weight='weight')
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            self.logger.error(f"❌ Rute {src}→{dst} terputus!")
            return None

    def _install_satellite_pipe(self, sat_path, access_port, up_dsts, down_dst, priority=20):
        """
        Install flow dua arah di sepanjang jalur satelit dengan IN_PORT matching.

        sat_path   : [ingress, r1, ..., egress] urut dari sisi UT ke GW
        access_port: port di ingress menuju antena UT (1=UT1/s10, 3=UT2/s12)
        up_dsts    : tuple IP yang mengalir KE ATAS (menuju GW)
        down_dst   : IP yang mengalir KE BAWAH (menuju UT)

        IN_PORT matching memastikan satelit yang dipakai DUA pipe (UT1 & UT2)
        TIDAK konflik — arah ditentukan port asal paket, bukan hanya tujuan.
        Ini sekaligus jadi loop-protection untuk bent-pipe (sat_path=[S]).
        """
        if not sat_path:
            return
        n = len(sat_path)
        for i, node in enumerate(sat_path):
            nid = int(node[1:])
            if nid not in self.datapaths:
                continue
            dp = self.datapaths[nid]
            parser = dp.ofproto_parser

            # Port arah ATAS (menuju GW)
            in_port_up  = access_port if i == 0 else int(sat_path[i-1][1:]) + 3
            out_port_up = 2 if i == n - 1 else int(sat_path[i+1][1:]) + 3

            # Arah BAWAH = kebalikan
            in_port_down, out_port_down = out_port_up, in_port_up

            # UP: paket dari sisi UT → teruskan ke GW
            for dst in up_dsts:
                self.add_flow(dp, priority,
                    parser.OFPMatch(eth_type=0x0800, in_port=in_port_up, ipv4_dst=dst),
                    [parser.OFPActionOutput(out_port_up)])
                self.add_flow(dp, priority,
                    parser.OFPMatch(eth_type=0x0806, in_port=in_port_up, arp_tpa=dst),
                    [parser.OFPActionOutput(out_port_up)])

            # DOWN: paket dari sisi GW → teruskan ke UT
            self.add_flow(dp, priority,
                parser.OFPMatch(eth_type=0x0800, in_port=in_port_down, ipv4_dst=down_dst),
                [parser.OFPActionOutput(out_port_down)])
            self.add_flow(dp, priority,
                parser.OFPMatch(eth_type=0x0806, in_port=in_port_down, arp_tpa=down_dst),
                [parser.OFPActionOutput(out_port_down)])

    def _install_antenna_flows_v2(self, ingress_ut1, egress_ut1,
                                   ingress_ut2, egress_ut2):
        """
        OPSI B — Antena flows dengan hairpin CROSS-PORT di gateway.

        Saat egress_ut1 ≠ egress_ut2, paket UT1→UT2 masuk gateway via
        egress_ut1 lalu harus keluar via egress_ut2 (cross-port), BUKAN
        OFPP_IN_PORT. Jika egress_ut1 == egress_ut2, fallback ke
        same-port reflect (OFPP_IN_PORT).

        s10 (UT1): dst .254/.2 → ingress_ut1; dst .1 → port1 (ke UT1)
        s12 (UT2): dst .254/.1 → ingress_ut2; dst .2 → port1 (ke UT2)
        s11 (GW):  hairpin cross-port + delivery ke host gateway
        """
        # ── s10 (UT1 Makassar) ───────────────────────────────────
        if 10 in self.datapaths and ingress_ut1:
            dp = self.datapaths[10]; p = dp.ofproto_parser
            up = int(ingress_ut1[1:]) + 1
            for dst in ('10.0.0.254', '10.0.0.2'):   # UT1→GW, UT1→UT2
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, ipv4_dst=dst), [p.OFPActionOutput(up)])
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, arp_tpa=dst), [p.OFPActionOutput(up)])
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.1'), [p.OFPActionOutput(1)])
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.1'), [p.OFPActionOutput(1)])

        # ── s12 (UT2 Pare-Pare) ──────────────────────────────────
        if 12 in self.datapaths and ingress_ut2:
            dp = self.datapaths[12]; p = dp.ofproto_parser
            up = int(ingress_ut2[1:]) + 1
            for dst in ('10.0.0.254', '10.0.0.1'):   # UT2→GW, UT2→UT1
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, ipv4_dst=dst), [p.OFPActionOutput(up)])
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, arp_tpa=dst), [p.OFPActionOutput(up)])
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.2'), [p.OFPActionOutput(1)])
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.2'), [p.OFPActionOutput(1)])

        # ── s11 (Gateway + Hairpin Cross-Port) ───────────────────
        if 11 in self.datapaths:
            dp = self.datapaths[11]; p = dp.ofproto_parser
            ofp = dp.ofproto

            # dst=.254 → host gateway (eth1) — selalu
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.254'), [p.OFPActionOutput(1)])
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.254'), [p.OFPActionOutput(1)])

            # Port gateway menuju masing-masing egress satellite
            egp1 = int(egress_ut1[1:]) + 1 if egress_ut1 else None  # port ke egress UT1
            egp2 = int(egress_ut2[1:]) + 1 if egress_ut2 else None  # port ke egress UT2

            # ── dst=10.0.0.1 (menuju UT1) ────────────────────────
            # Sumber bisa: (a) host gateway browsing balik, (b) UT2 hairpin
            if egp1:
                # dari host gateway (in=1) → turun ke egress_ut1
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, in_port=1, ipv4_dst='10.0.0.1'), [p.OFPActionOutput(egp1)])
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, in_port=1, arp_tpa='10.0.0.1'), [p.OFPActionOutput(egp1)])
                # dari UT2 (in=egp2) hairpin → keluar via egress_ut1
                if egp2:
                    if egp2 == egp1:
                        # Same egress: harus OFPP_IN_PORT (reflect)
                        self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, in_port=egp2, ipv4_dst='10.0.0.1'), [p.OFPActionOutput(ofp.OFPP_IN_PORT)])
                        self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, in_port=egp2, arp_tpa='10.0.0.1'), [p.OFPActionOutput(ofp.OFPP_IN_PORT)])
                    else:
                        # Cross egress: keluar via port berbeda (egp1)
                        self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, in_port=egp2, ipv4_dst='10.0.0.1'), [p.OFPActionOutput(egp1)])
                        self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, in_port=egp2, arp_tpa='10.0.0.1'), [p.OFPActionOutput(egp1)])

            # ── dst=10.0.0.2 (menuju UT2) ────────────────────────
            # Sumber bisa: (a) host gateway, (b) UT1 hairpin
            if egp2:
                # dari host gateway (in=1) → turun ke egress_ut2
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, in_port=1, ipv4_dst='10.0.0.2'), [p.OFPActionOutput(egp2)])
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, in_port=1, arp_tpa='10.0.0.2'), [p.OFPActionOutput(egp2)])
                # dari UT1 (in=egp1) hairpin → keluar via egress_ut2
                if egp1:
                    if egp1 == egp2:
                        self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, in_port=egp1, ipv4_dst='10.0.0.2'), [p.OFPActionOutput(ofp.OFPP_IN_PORT)])
                        self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, in_port=egp1, arp_tpa='10.0.0.2'), [p.OFPActionOutput(ofp.OFPP_IN_PORT)])
                    else:
                        self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, in_port=egp1, ipv4_dst='10.0.0.2'), [p.OFPActionOutput(egp2)])
                        self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, in_port=egp1, arp_tpa='10.0.0.2'), [p.OFPActionOutput(egp2)])

    def _clear_flows_on_switch(self, datapath):
        """
        Hapus semua flow IPv4 dan ARP pada satu switch tertentu.
        """
        ofproto = datapath.ofproto
        parser  = datapath.ofproto_parser

        for eth_type in [0x0800, 0x0806]:
            match = parser.OFPMatch(eth_type=eth_type)
            mod = parser.OFPFlowMod(
                datapath=datapath,
                command=ofproto.OFPFC_DELETE,
                out_port=ofproto.OFPP_ANY,
                out_group=ofproto.OFPG_ANY,
                match=match
            )
            datapath.send_msg(mod)

    def _install_antenna_flows(self, ingress_ut1, egress_sat, ingress_ut2=None):
        """
        Install flow rules pada s10 (UT1), s11 (GW), dan s12 (UT2).
        s11 bertindak sebagai hairpin router untuk traffic UT1↔UT2.
        """
        # ── s10 (UT1 Antenna Makassar) ───────────────────────────────
        if 10 in self.datapaths:
            dp_ut1 = self.datapaths[10]
            parser = dp_ut1.ofproto_parser
            out_port = int(ingress_ut1[1:]) + 1

            # UT1 → GW (dst=10.0.0.254)
            self.add_flow(dp_ut1, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.254'),
                [parser.OFPActionOutput(out_port)])
            self.add_flow(dp_ut1, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.254'),
                [parser.OFPActionOutput(out_port)])
            # UT1 → UT2 (dst=10.0.0.2) — juga via ingress_ut1 → GW → UT2
            self.add_flow(dp_ut1, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.2'),
                [parser.OFPActionOutput(out_port)])
            self.add_flow(dp_ut1, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.2'),
                [parser.OFPActionOutput(out_port)])
            # Reverse: ke UT1 sendiri
            self.add_flow(dp_ut1, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.1'),
                [parser.OFPActionOutput(1)])
            self.add_flow(dp_ut1, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.1'),
                [parser.OFPActionOutput(1)])

        # ── s11 (Gateway Antenna + Hairpin Router) ───────────────────
        if 11 in self.datapaths:
            dp_gw  = self.datapaths[11]
            parser = dp_gw.ofproto_parser
            out_port_egress = int(egress_sat[1:]) + 1

            # GW → UT1 (dst=10.0.0.1): via egress satellite
            self.add_flow(dp_gw, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.1'),
                [parser.OFPActionOutput(out_port_egress)])
            self.add_flow(dp_gw, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.1'),
                [parser.OFPActionOutput(out_port_egress)])
            # GW sendiri (dst=10.0.0.254)
            self.add_flow(dp_gw, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.254'),
                [parser.OFPActionOutput(1)])
            self.add_flow(dp_gw, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.254'),
                [parser.OFPActionOutput(1)])

            # ── HAIRPIN: GW → UT2 (dst=10.0.0.2) ────────────────────
            # Paket dari UT1 turun ke GW, lalu GW kirim BALIK ke atas
            # menuju satelit yang melayani UT2 (ingress_ut2).
            # Ini persis perilaku Starlink asli dimana traffic antar user
            # SELALU melewati gateway/PoP.
            if ingress_ut2:
                out_port_ut2 = int(ingress_ut2[1:]) + 1
                self.add_flow(dp_gw, 100,
                    parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.2'),
                    [parser.OFPActionOutput(out_port_ut2)])
                self.add_flow(dp_gw, 100,
                    parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.2'),
                    [parser.OFPActionOutput(out_port_ut2)])
            # ── HAIRPIN REVERSE: UT2→UT1 (dst=10.0.0.1) via GW ──────
            # Paket dari UT2 turun ke GW dengan dst=10.0.0.1.
            # GW sudah punya flow dst=10.0.0.1 → egress satellite.
            # Egress satellite sudah punya flow dst=10.0.0.1 dari UT1 route.
            # Jadi TIDAK perlu flow tambahan — sudah ter-cover.

        # ── s12 (UT2 Antenna Pare-Pare) ──────────────────────────────
        if 12 in self.datapaths and ingress_ut2:
            dp_ut2 = self.datapaths[12]
            parser = dp_ut2.ofproto_parser
            out_port = int(ingress_ut2[1:]) + 1

            # UT2 → GW (dst=10.0.0.254)
            self.add_flow(dp_ut2, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.254'),
                [parser.OFPActionOutput(out_port)])
            self.add_flow(dp_ut2, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.254'),
                [parser.OFPActionOutput(out_port)])
            # UT2 → UT1 (dst=10.0.0.1) — via ingress_ut2 → GW → UT1
            self.add_flow(dp_ut2, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.1'),
                [parser.OFPActionOutput(out_port)])
            self.add_flow(dp_ut2, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.1'),
                [parser.OFPActionOutput(out_port)])
            # Reverse: ke UT2 sendiri
            self.add_flow(dp_ut2, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.2'),
                [parser.OFPActionOutput(1)])
            self.add_flow(dp_ut2, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.2'),
                [parser.OFPActionOutput(1)])

    def _run_tc_batch(self, iface_tuples):
        if not iface_tuples:
            return

        procs = []
        TC = '/sbin/tc'

        for iface, netem_args in iface_tuples:
            cmd_change = [TC, 'qdisc', 'change', 'dev', iface, 'root', 'netem'] + netem_args
            cmd_add    = [TC, 'qdisc', 'add',    'dev', iface, 'root', 'netem'] + netem_args
            try:
                p = subprocess.Popen(cmd_change, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                procs.append((p, cmd_add, iface))
            except FileNotFoundError:
                self.logger.error(f"tc binary tidak ditemukan di {TC}.")
                return

        tc_errors = 0
        for p, cmd_add, iface in procs:
            try:
                _, stderr_bytes = p.communicate(timeout=2)
                if p.returncode != 0:
                    r = subprocess.run(cmd_add, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE, timeout=2)
                    if r.returncode != 0:
                        tc_errors += 1
                        err_msg = r.stderr.decode(errors='replace').strip()
                        if tc_errors <= 3:
                            self.logger.warning(f"[TC] Gagal set netem pada {iface}: {err_msg}")
            except subprocess.TimeoutExpired:
                p.kill()
                tc_errors += 1

        if tc_errors:
            self.logger.warning(
                f"[TC] {tc_errors} interface gagal di-set. "
                f"Pastikan ryu-manager berjalan dengan sudo.")

    def _compute_link_loss(self, base_loss_pct, elevation_deg,
                           is_transient=False, transient_type=None,
                           affected_interface=None):
        sin_el = math.sin(math.radians(max(elevation_deg, 5.0)))
        el_factor = 1.0 / sin_el
        dynamic_loss = base_loss_pct * el_factor

        if is_transient and transient_type and affected_interface:
            if transient_type in ('FULL',):
                dynamic_loss += self.TRANSIENT_LOSS_ADD
            elif transient_type == 'INGRESS' and 's10-eth' in affected_interface:
                dynamic_loss += self.TRANSIENT_LOSS_ADD
            elif transient_type == 'EGRESS' and '-eth2' in affected_interface:
                dynamic_loss += self.TRANSIENT_LOSS_ADD
            elif transient_type == 'RELAY':
                if ('-eth' in affected_interface and 'eth1' not in affected_interface
                        and 'eth2' not in affected_interface
                        and 's10' not in affected_interface
                        and 's11' not in affected_interface):
                    dynamic_loss += self.TRANSIENT_LOSS_ADD * 0.4

        return round(min(dynamic_loss, 15.0), 3)

    def set_interface_metrics(self, interface_name, delay_ms, bw_mbps=None, loss_pct=None):
        delay_us   = max(1, int(delay_ms * 1000))
        netem_args = ["delay", f"{delay_us}us"]

        if bw_mbps:
            netem_args += ["rate", f"{bw_mbps}mbit"]

        if loss_pct and loss_pct > 0:
            netem_args += ["loss", f"{loss_pct:.4f}%"]

        return (interface_name, netem_args)

    def update_network_graph(self):
        self.G.clear()

        for i in range(1, 10):
            self.G.add_node(f"s{i}")

        # ── OPSI B: Node abstrak untuk Dijkstra end-to-end ──────────
        # GW, UT1, UT2 dimasukkan sebagai NODE graph agar Dijkstra
        # menghitung rute lengkap UT→ingress→ISL→egress→GW sekaligus.
        # Egress optimal = hasil optimasi total cost, BUKAN dipilih
        # terpisah. Ini memungkinkan egress UT1 ≠ egress UT2.
        #
        # PENTING: node ini HANYA untuk path-finding. Flow tetap
        # diinstall di switch fisik s1-s9 + antena s10/s11/s12.
        self.G.add_node("GW")
        self.G.add_node("UT1")
        self.G.add_node("UT2")
        # ────────────────────────────────────────────────────────────

        tc_commands = []

        now = time.time()
        is_transient = now < self.handover_transient_until
        hw_type = self.handover_transient_type if is_transient else None

        if is_transient:
            remaining_ms = (self.handover_transient_until - now) * 1000
            self.logger.info(
                f"⚡ [TRANSIENT] Beam acquisition aktif ({hw_type}), "
                f"sisa {remaining_ms:.0f}ms — loss spike diinjeksi"
            )

        for s_id, data in self.ephemeris_data['satellites'].items():
            trajectory = data['trajectory'][self.current_step_index]
            sat_num    = int(s_id[1:])
            elevation  = trajectory['elevation_deg']

            dist_user     = trajectory['distance_user_km']
            delay_user_ms = (dist_user / self.speed_of_light) * 1000

            iface_uplink = f"s10-eth{sat_num+1}"
            loss_uplink  = self._compute_link_loss(
                self.BASE_LOSS_UPLINK, elevation,
                is_transient=is_transient, transient_type=hw_type,
                affected_interface=iface_uplink
            )
            tc_commands.append(self.set_interface_metrics(
                iface_uplink, delay_user_ms, bw_mbps=20, loss_pct=loss_uplink))

            iface_downlink = f"{s_id}-eth1"
            loss_downlink  = self._compute_link_loss(
                self.BASE_LOSS_DOWNLINK, elevation,
                is_transient=is_transient, transient_type=hw_type,
                affected_interface=iface_downlink
            )
            tc_commands.append(self.set_interface_metrics(
                iface_downlink, delay_user_ms, bw_mbps=150, loss_pct=loss_downlink))

            dist_gw     = trajectory['distance_gw_km']
            delay_gw_ms = (dist_gw / self.speed_of_light) * 1000

            iface_gw_ant = f"s11-eth{sat_num+1}"
            iface_sat_gw = f"{s_id}-eth2"
            loss_gw      = self._compute_link_loss(
                self.BASE_LOSS_GW, elevation,
                is_transient=is_transient, transient_type=hw_type,
                affected_interface=iface_sat_gw
            )
            tc_commands.append(self.set_interface_metrics(
                iface_gw_ant, delay_gw_ms, bw_mbps=1000, loss_pct=loss_gw))
            tc_commands.append(self.set_interface_metrics(
                iface_sat_gw, delay_gw_ms, bw_mbps=1000, loss_pct=loss_gw))

            # ── UT2 (Pare-Pare): TC netem untuk link s12↔satelit ────────
            # Arsitektur port: eth3 di setiap satelit → s12 (UT2 antenna)
            # Bandwidth dan model loss SAMA dengan UT1 (Ku-band user link)
            # tapi delay dan elevation BERBEDA karena posisi 130km terpisah.
            elevation_ut2 = trajectory.get('elevation_ut2_deg', elevation)
            dist_ut2      = trajectory.get('distance_ut2_km', dist_user)
            delay_ut2_ms  = (dist_ut2 / self.speed_of_light) * 1000

            iface_ut2_ant = f"s12-eth{sat_num+1}"
            loss_ut2_up   = self._compute_link_loss(
                self.BASE_LOSS_UPLINK, elevation_ut2,
                is_transient=is_transient, transient_type=hw_type,
                affected_interface=iface_ut2_ant
            )
            tc_commands.append(self.set_interface_metrics(
                iface_ut2_ant, delay_ut2_ms, bw_mbps=20, loss_pct=loss_ut2_up))

            iface_sat_ut2 = f"{s_id}-eth3"
            loss_ut2_down = self._compute_link_loss(
                self.BASE_LOSS_DOWNLINK, elevation_ut2,
                is_transient=is_transient, transient_type=hw_type,
                affected_interface=iface_sat_ut2
            )
            tc_commands.append(self.set_interface_metrics(
                iface_sat_ut2, delay_ut2_ms, bw_mbps=150, loss_pct=loss_ut2_down))
            # ────────────────────────────────────────────────────────────

            # ── OPSI B: Edge ke node abstrak GW/UT1/UT2 ─────────────────
            # Edge GW: satelit ini bisa jadi egress jika port 2 hidup.
            #   weight = downlink delay satelit→gateway (ms)
            if (sat_num, 2) not in self.dead_ports:
                self.G.add_edge(s_id, "GW", weight=delay_gw_ms)

            # Edge UT1: satelit ini bisa jadi ingress UT1 jika elevasi ≥25°
            #   dan port 1 hidup. weight = uplink delay UT1→satelit (ms)
            if (sat_num, 1) not in self.dead_ports and elevation >= self.min_elevation_deg:
                self.G.add_edge(s_id, "UT1", weight=delay_user_ms)

            # Edge UT2: satelit ini bisa jadi ingress UT2 jika elevasi_ut2 ≥25°
            #   dan port 3 hidup. weight = uplink delay UT2→satelit (ms)
            if (sat_num, 3) not in self.dead_ports and elevation_ut2 >= self.min_elevation_deg:
                self.G.add_edge(s_id, "UT2", weight=delay_ut2_ms)
            # ────────────────────────────────────────────────────────────

            isl_distances    = trajectory['isl_distance_km']
            valid_neighbours = {}
            for target_id, distance_km in isl_distances.items():
                if distance_km <= self.max_isl_distance_km:
                    if ((s_id, target_id) not in self.dead_links and
                            (target_id, s_id) not in self.dead_links):
                        valid_neighbours[target_id] = distance_km

            closest_neighbours = sorted(valid_neighbours.items(), key=lambda item: item[1])[:3]

            for target_id, distance_km in closest_neighbours:
                # ── FIX ISL 3-LASER CONSTRAINT (Opsi B-aware) ────────
                # Setiap satelit Starlink punya TEPAT 3 laser ISL.
                # PENTING: degree constraint HANYA menghitung edge ISL
                # (antar-satelit), BUKAN edge ke node abstrak GW/UT1/UT2.
                # Tanpa pembedaan ini, satelit dengan edge ke GW+UT1+UT2
                # sudah degree=3 → ISL ditolak → graph satelit terputus.
                def _isl_degree(node):
                    return sum(1 for nb in self.G.neighbors(node)
                               if nb not in ("GW", "UT1", "UT2"))

                if _isl_degree(s_id) >= 3:
                    break
                if _isl_degree(target_id) >= 3:
                    continue
                # ─────────────────────────────────────────────────────

                delay_isl_ms = (distance_km / self.speed_of_light) * 1000
                self.G.add_edge(s_id, target_id, weight=delay_isl_ms)

                target_num = int(target_id[1:])
                port_num   = target_num + 3      # +3 karena eth3 = UT2
                iface_isl  = f"{s_id}-eth{port_num}"

                loss_isl = self._compute_link_loss(
                    0.0, 90.0,
                    is_transient=is_transient, transient_type=hw_type,
                    affected_interface=iface_isl
                )
                tc_commands.append(self.set_interface_metrics(
                    iface_isl, delay_isl_ms, bw_mbps=2000,
                    loss_pct=loss_isl if loss_isl > 0 else None))

        self._run_tc_batch(tc_commands)

        self.logger.info(
            f"Network Graph Updated. Links: {self.G.number_of_edges()} | "
            f"Transient: {'AKTIF ('+hw_type+')' if is_transient else 'OFF'}")

    def calculate_handover_points(self):
        """
        OPSI B — Egress terpisah via Dijkstra end-to-end.

        Menghitung path lengkap UT→GW menggunakan Dijkstra pada graph
        yang sudah memuat node UT1, UT2, GW. Egress (satelit ke gateway)
        adalah HASIL optimasi total cost, bukan dipilih terpisah.
        Egress UT1 dan UT2 BISA BERBEDA.

        Return:
          (ingress_ut1, ingress_ut1_name, egress_ut1, egress_ut1_name,
           ingress_ut2, ingress_ut2_name, egress_ut2, egress_ut2_name,
           sat_path_ut1, sat_path_ut2)

        sat_path = path satelit saja (tanpa node UT/GW), siap untuk
                   install flow. Contoh: ['s5','s1','s9'].
        """
        def _solve(ut_node):
            """Dijkstra UT→GW, kembalikan (ingress, egress, sat_path) atau (None,None,None)."""
            if not self.G.has_node(ut_node) or not self.G.has_node("GW"):
                return None, None, None
            # UT node tidak punya edge (tidak ada satelit elevasi ≥25°)
            if self.G.degree(ut_node) == 0:
                return None, None, None
            try:
                full = nx.shortest_path(self.G, source=ut_node, target="GW", weight='weight')
            except (nx.NetworkXNoPath, nx.NodeNotFound):
                return None, None, None
            # full = [UT, s_ingress, ..., s_egress, GW]
            sat_path = [n for n in full if n not in ("UT1", "UT2", "GW")]
            if not sat_path:
                return None, None, None
            ingress = sat_path[0]
            egress  = sat_path[-1]
            return ingress, egress, sat_path

        # ── Solve UT1 dan UT2 secara independen ──────────────────────
        ingress_ut1, egress_ut1, sat_path_ut1 = _solve("UT1")
        ingress_ut2, egress_ut2, sat_path_ut2 = _solve("UT2")

        def _name(s_id):
            if s_id and s_id in self.ephemeris_data['satellites']:
                return self.ephemeris_data['satellites'][s_id]['name']
            return None

        ingress_ut1_name = _name(ingress_ut1)
        egress_ut1_name  = _name(egress_ut1)
        ingress_ut2_name = _name(ingress_ut2)
        egress_ut2_name  = _name(egress_ut2)

        # ── Egress hysteresis per-UT (anti ping-pong) ────────────────
        # Diterapkan terpisah untuk egress UT1 dan egress UT2.
        def _apply_egress_hysteresis(new_egress, new_egress_name,
                                     active_egress_name, sat_path):
            """Jika egress baru hanya sedikit lebih baik, pertahankan yang lama."""
            if not active_egress_name or new_egress_name == active_egress_name:
                return new_egress, new_egress_name, sat_path
            # Cari slot egress aktif saat ini
            active_slot = None
            for s_id, data in self.ephemeris_data['satellites'].items():
                if data['name'] == active_egress_name:
                    active_slot = s_id
                    break
            if active_slot is None:
                return new_egress, new_egress_name, sat_path
            sat_num = int(active_slot[1:])
            if (sat_num, 2) in self.dead_ports:
                return new_egress, new_egress_name, sat_path
            # Bandingkan jarak gateway
            try:
                new_dist = self.ephemeris_data['satellites'][new_egress][
                    'trajectory'][self.current_step_index]['distance_gw_km']
                old_dist = self.ephemeris_data['satellites'][active_slot][
                    'trajectory'][self.current_step_index]['distance_gw_km']
            except (KeyError, IndexError):
                return new_egress, new_egress_name, sat_path
            if old_dist - new_dist < self.EGRESS_HYSTERESIS_KM:
                # Pertahankan egress lama — hitung ulang path ke egress lama
                ut_node = "UT1" if sat_path is sat_path_ut1 else "UT2"
                try:
                    if self.G.has_node(active_slot):
                        full = nx.shortest_path(self.G, source=ut_node,
                                                target=active_slot, weight='weight')
                        new_sat_path = [n for n in full if n not in ("UT1","UT2","GW")]
                        if new_sat_path:
                            return active_slot, active_egress_name, new_sat_path
                except (nx.NetworkXNoPath, nx.NodeNotFound):
                    pass
            return new_egress, new_egress_name, sat_path

        if egress_ut1:
            egress_ut1, egress_ut1_name, sat_path_ut1 = _apply_egress_hysteresis(
                egress_ut1, egress_ut1_name, self.active_egress_name, sat_path_ut1)
        if egress_ut2:
            egress_ut2, egress_ut2_name, sat_path_ut2 = _apply_egress_hysteresis(
                egress_ut2, egress_ut2_name, self.active_egress_ut2_name, sat_path_ut2)

        # ── Logging ──────────────────────────────────────────────────
        if sat_path_ut1:
            names1 = [self.ephemeris_data['satellites'][n]['name'] for n in sat_path_ut1]
            self.logger.info(
                f"[UT1] {ingress_ut1}→{egress_ut1} via {' -> '.join(names1)}")
        else:
            self.logger.warning("[UT1] Tidak ada rute ke gateway (no satellite ≥25°)")

        if sat_path_ut2:
            names2 = [self.ephemeris_data['satellites'][n]['name'] for n in sat_path_ut2]
            self.logger.info(
                f"[UT2] {ingress_ut2}→{egress_ut2} via {' -> '.join(names2)}")
        else:
            self.logger.warning("[UT2] Tidak ada rute ke gateway (no satellite ≥25°)")

        return (ingress_ut1, ingress_ut1_name, egress_ut1, egress_ut1_name,
                ingress_ut2, ingress_ut2_name, egress_ut2, egress_ut2_name,
                sat_path_ut1, sat_path_ut2)

    def add_flow(self, datapath, priority, match, action, buffer_id=None,
                 idle_timeout=0, hard_timeout=0):
        ofproto = datapath.ofproto
        parser  = datapath.ofproto_parser

        inst = [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, action)]

        if buffer_id:
            mod = parser.OFPFlowMod(datapath=datapath, buffer_id=buffer_id,
                                    priority=priority, match=match, instructions=inst,
                                    idle_timeout=idle_timeout, hard_timeout=hard_timeout)
        else:
            mod = parser.OFPFlowMod(datapath=datapath, priority=priority,
                                    match=match, instructions=inst,
                                    idle_timeout=idle_timeout, hard_timeout=hard_timeout)
        datapath.send_msg(mod)

    

    def clear_all_flows(self):
        """Utilitas debugging / emergency reset. Tidak dipanggil otomatis."""
        for dpid, datapath in self.datapaths.items():
            self._clear_flows_on_switch(datapath)

    def calculate_and_install_route(self, ingress, egress):
        """
        Hitung dan install flow rules untuk rute terbaik ingress → egress.
 
        ── QCS1 FIX: Bent-Pipe Loop Protection ─────────────────────────────
        MASALAH LAMA:
          Ketika ingress == egress (hanya 1 satelit tersedia), fungsi ini
          memanggil nx.shortest_path(G, 's7', 's7') yang menghasilkan ['s7'].
          Kemudian flow rules dipasang TANPA in_port matching:
 
            match: arp_tpa='10.0.0.254' → action: output port 2
            match: arp_tpa='10.0.0.1'   → action: output port 1
 
          Akibatnya paket dari gateway (masuk port 2) dengan dst=10.0.0.254
          akan di-forward ke port 2 lagi → kembali ke gateway → LOOP TAK TERBATAS
          → ARP storm → CPU spike → semua traffic drop.
 
        SOLUSI v2 (update dari v1):
          v1 hanya menambahkan in_port matching (priority=15).
          Masalah yang ditemukan setelah v1:
            Setelah bent-pipe aktif, tick berikutnya masih memasang
            priority=10 flows TANPA in_port (sisa dari routing multi-hop
            sebelumnya). Priority=10 tidak menimpa priority=15, tapi tetap
            aktif sebagai fallback berbahaya:
 
              Paket dari gateway (eth2) → dst=10.0.0.254:
                priority=15 in_port=eth1 → TIDAK MATCH (beda port)
                priority=10 dst=10.0.0.254 → MATCH → output eth2 → LOOP ❌
 
          SOLUSI v2: Bersihkan SEMUA flow di switch sebelum install
          priority=15 bent-pipe flows. Dengan begitu tidak ada fallback
          stale yang bisa dieksploitasi.
 
          Urutan eksekusi:
            1. _clear_flows_on_switch(s7)     → hapus semua flow lama
            2. add_flow priority=15 in_port=1 → install forward protection
            3. add_flow priority=15 in_port=2 → install reverse protection
 
        ────────────────────────────────────────────────────────────────────
        """
 
        # ── QCS1 FIX v2: tangani bent-pipe sebelum Dijkstra ─────────────────
        if ingress == egress:
            sat_id   = ingress
            sat_num  = int(sat_id[1:])
            sat_name = self.ephemeris_data['satellites'].get(
                sat_id, {}).get('name', sat_id)
 
            self.logger.warning(
                f"🔁 [BENT-PIPE] Install in_port-protected flow "
                f"pada {sat_id} ({sat_name})"
            )
 
            if sat_num not in self.datapaths:
                self.logger.warning(
                    f"⚠ [BENT-PIPE] {sat_id} belum terhubung ke controller — "
                    f"flow ditunda"
                )
                return [ingress]
 
            datapath = self.datapaths[sat_num]
            parser   = datapath.ofproto_parser
 
            # ── QCS1 FIX v2 [TAMBAHAN BARU]: Bersihkan stale flows dulu ─────
            # MASALAH: Setelah transisi dari multi-hop ke bent-pipe, switch
            # ini masih menyimpan priority=10 flows tanpa in_port dari
            # routing sebelumnya. Meskipun priority=15 lebih tinggi, flows
            # priority=10 tetap aktif sebagai fallback berbahaya untuk
            # paket yang tidak match priority=15 (karena in_port berbeda).
            #
            # SOLUSI: Hapus semua flow dulu, baru install yang baru.
            # _clear_flows_on_switch hanya hapus flow IPv4 dan ARP —
            # tidak mengganggu LLDP atau flow tipe lain.
            self.logger.info(
                f"🧹 [BENT-PIPE PREP] Membersihkan stale flows dari {sat_id} "
                f"sebelum install in_port protection"
            )
            self._clear_flows_on_switch(datapath)
            # ─────────────────────────────────────────────────────────────────
 
            # ── FORWARD: user → gateway ──────────────────────────────────────
            # Paket dari s10 (user terminal) masuk via port 1 (eth1).
            # in_port=1 memastikan hanya paket dari arah user yang di-forward.
            # Paket dari gateway (port 2) dengan dst=10.0.0.254 TIDAK match
            # → failMode='secure' → DROP → tidak ada loop.
            self.add_flow(datapath, 15,
                parser.OFPMatch(
                    eth_type=0x0800,
                    ipv4_dst='10.0.0.254',
                    in_port=1
                ),
                [parser.OFPActionOutput(2)]
            )
            self.add_flow(datapath, 15,
                parser.OFPMatch(
                    eth_type=0x0806,
                    arp_tpa='10.0.0.254',
                    in_port=1
                ),
                [parser.OFPActionOutput(2)]
            )
 
            # ── REVERSE: gateway → user ──────────────────────────────────────
            # Paket dari s11 (gateway antenna) masuk via port 2 (eth2).
            # in_port=2 memastikan hanya paket dari arah gateway yang di-forward.
            # Paket dari user (port 1) dengan dst=10.0.0.1 TIDAK match
            # → DROP → tidak ada loop balik.
            self.add_flow(datapath, 15,
                parser.OFPMatch(
                    eth_type=0x0800,
                    ipv4_dst='10.0.0.1',
                    in_port=2
                ),
                [parser.OFPActionOutput(1)]
            )
            self.add_flow(datapath, 15,
                parser.OFPMatch(
                    eth_type=0x0806,
                    arp_tpa='10.0.0.1',
                    in_port=2
                ),
                [parser.OFPActionOutput(1)]
            )
 
            self.logger.info(
                f"✅ [BENT-PIPE] Flow terpasang pada {sat_id} — "
                f"in_port=1→eth2 (fwd) | in_port=2→eth1 (rev) | "
                f"Stale flows sudah dibersihkan"
            )
            return [ingress]
        # ── Akhir blok QCS1 FIX v2 ───────────────────────────────────────────
 
        # ── Routing normal (multi-hop) via NetworkX Dijkstra ─────────────────
        try:
            best_path   = nx.shortest_path(self.G, source=ingress, target=egress, weight='weight')
            total_delay = nx.shortest_path_length(self.G, source=ingress, target=egress, weight='weight')
 
            real_path_names = [
                self.ephemeris_data['satellites'][node]['name']
                for node in best_path
            ]
            self.logger.info(f"Rute terbaik : {' -> '.join(real_path_names)}")
            self.logger.info(f"Total Estimasi ISL delay : {total_delay:.2f} ms")
 
            for i in range(len(best_path)):
                current_node = best_path[i]
                current_id   = int(current_node[1:])
 
                if current_id not in self.datapaths:
                    self.logger.warning(
                        f"Satellite {current_node} belum terhubung ke controller, rute ditunda")
                    continue
 
                datapath = self.datapaths[current_id]
                parser   = datapath.ofproto_parser
 
                if current_node == egress:
                    out_port_fwd = 2   # eth2 = ke gateway
                else:
                    next_node    = best_path[i + 1]
                    out_port_fwd = int(next_node[1:]) + 3   # +3 (eth3=UT2)
 
                if current_node == ingress:
                    out_port_rev = 1   # eth1 = ke UT1
                else:
                    prev_node    = best_path[i - 1]
                    out_port_rev = int(prev_node[1:]) + 3   # +3
 
                match_ipv4_fwd = parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.254')
                match_arp_fwd  = parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.254')
                actions_fwd    = [parser.OFPActionOutput(out_port_fwd)]
                self.add_flow(datapath, 10, match_ipv4_fwd, actions_fwd)
                self.add_flow(datapath, 10, match_arp_fwd,  actions_fwd)
 
                match_ipv4_rev = parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.1')
                match_arp_rev  = parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.1')
                actions_rev    = [parser.OFPActionOutput(out_port_rev)]
                self.add_flow(datapath, 10, match_ipv4_rev, actions_rev)
                self.add_flow(datapath, 10, match_arp_rev,  actions_rev)

                # ── UT2 FIX: dst=10.0.0.2 mengikuti arah FORWARD (ke gateway)
                # Traffic UT1→UT2 mengikuti rute yang SAMA dengan UT1→GW
                # sampai ke gateway, lalu hairpin di s11 menuju UT2.
                # Tanpa flow ini, paket dst=10.0.0.2 di-DROP oleh satelit
                # di rute UT1 karena failMode='secure'.
                self.add_flow(datapath, 10,
                    parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.2'),
                    [parser.OFPActionOutput(out_port_fwd)])
                self.add_flow(datapath, 10,
                    parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.2'),
                    [parser.OFPActionOutput(out_port_fwd)])

            return best_path
 
        except nx.NetworkXNoPath:
            self.logger.error(
                f"❌ Rute dari {ingress} ke {egress} terputus! "
                f"Tidak ada jalur ISL yang tersedia.")
            return None
        
    def _install_route_ut2(self, ingress_ut2, egress_sat):
        """
        Install flow rules untuk rute GW↔UT2.
        
        HANYA install dst=10.0.0.2 (reverse: GW → UT2).
        TIDAK install dst=10.0.0.254 atau dst=10.0.0.1 karena:
          - dst=10.0.0.254 sudah di-handle oleh calculate_and_install_route
            untuk node yang ada di kedua path. Untuk node UT2-only,
            kita install terpisah TANPA menimpa node shared.
          - dst=10.0.0.1 sudah di-handle oleh UT1 route. Jika UT2→UT1,
            traffic pergi ke gateway (via dst=10.0.0.254 flow), lalu
            gateway hairpin ke UT1 (via existing UT1 reverse flow).
        """
        if not ingress_ut2 or not egress_sat:
            return None

        if ingress_ut2 == egress_sat:
            # Bent-pipe UT2: satu satelit relay langsung
            sat_num = int(ingress_ut2[1:])
            if sat_num not in self.datapaths:
                return [ingress_ut2]
            datapath = self.datapaths[sat_num]
            parser   = datapath.ofproto_parser

            self._clear_flows_on_switch(datapath)

            # GW→UT2: in_port=2 → eth3
            self.add_flow(datapath, 15,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.2', in_port=2),
                [parser.OFPActionOutput(3)])
            self.add_flow(datapath, 15,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.2', in_port=2),
                [parser.OFPActionOutput(3)])
            # UT2→GW: in_port=3 → eth2
            self.add_flow(datapath, 15,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.254', in_port=3),
                [parser.OFPActionOutput(2)])
            self.add_flow(datapath, 15,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.254', in_port=3),
                [parser.OFPActionOutput(2)])
            # UT2→UT1: in_port=3, dst=10.0.0.1 → eth2 (via GW hairpin)
            self.add_flow(datapath, 15,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.1', in_port=3),
                [parser.OFPActionOutput(2)])
            self.add_flow(datapath, 15,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.1', in_port=3),
                [parser.OFPActionOutput(2)])
            # UT1→UT2 via bent-pipe: in_port=1 → eth3 (jika UT1 ingress = UT2 ingress)
            self.add_flow(datapath, 15,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.2', in_port=1),
                [parser.OFPActionOutput(3)])
            self.add_flow(datapath, 15,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.2', in_port=1),
                [parser.OFPActionOutput(3)])

            self.logger.info(f"✅ [UT2 BENT-PIPE] Flow pada {ingress_ut2}")
            return [ingress_ut2]

        try:
            path_ut2    = nx.shortest_path(self.G, source=ingress_ut2, target=egress_sat, weight='weight')
            total_delay = nx.shortest_path_length(self.G, source=ingress_ut2, target=egress_sat, weight='weight')

            names = [self.ephemeris_data['satellites'][n]['name'] for n in path_ut2]
            self.logger.info(f"Rute UT2: {' -> '.join(names)} ({total_delay:.2f} ms)")

            # Ambil set node UT1 path agar tidak overwrite flow-nya
            ut1_path_set = set(self.active_path) if self.active_path else set()

            for i in range(len(path_ut2)):
                current_node = path_ut2[i]
                current_id   = int(current_node[1:])
                if current_id not in self.datapaths:
                    continue

                datapath = self.datapaths[current_id]
                parser   = datapath.ofproto_parser

                # ── Reverse: dst=10.0.0.2 (GW → UT2) ────────────────
                if current_node == ingress_ut2:
                    out_rev = 3  # eth3 = ke s12 (UT2)
                else:
                    prev_node = path_ut2[i - 1]
                    out_rev   = int(prev_node[1:]) + 3

                self.add_flow(datapath, 10,
                    parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.2'),
                    [parser.OFPActionOutput(out_rev)])
                self.add_flow(datapath, 10,
                    parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.2'),
                    [parser.OFPActionOutput(out_rev)])

                # ── Forward: dst=10.0.0.254 (UT2 → GW) ──────────────
                # HANYA pada node yang TIDAK ada di UT1 path.
                # Node shared sudah punya dst=10.0.0.254 dari UT1 route.
                # Menimpa akan menyebabkan konflik arah.
                if current_node not in ut1_path_set:
                    if current_node == egress_sat:
                        out_fwd = 2  # ke gateway
                    else:
                        next_node = path_ut2[i + 1]
                        out_fwd   = int(next_node[1:]) + 3

                    self.add_flow(datapath, 10,
                        parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.254'),
                        [parser.OFPActionOutput(out_fwd)])
                    self.add_flow(datapath, 10,
                        parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.254'),
                        [parser.OFPActionOutput(out_fwd)])

            return path_ut2

        except nx.NetworkXNoPath:
            self.logger.error(f"❌ Rute UT2 dari {ingress_ut2} ke {egress_sat} terputus!")
            return None