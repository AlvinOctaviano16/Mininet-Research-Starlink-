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
        # handover yang benar. Slot s1-s9 bisa berganti isi tanpa handover nyata,
        # sehingga perbandingan harus dilakukan pada nama satelit sesungguhnya.
        self.active_ingress_name = None  # e.g. "STARLINK-32850"
        self.active_egress_name  = None
        # ─────────────────────────────────────────────────────────────────────

        # ─── CHANGE ⑥: Handover Transient State ──────────────────────────────
        self.handover_transient_until = 0.0
        self.handover_transient_type  = None

        # ─── CHANGE ⑥: Parameter Model Kualitas Link ─────────────────────────
        self.BASE_LOSS_UPLINK    = 0.20   # % — loss uplink di zenith (90°)
        self.BASE_LOSS_DOWNLINK  = 0.08   # % — loss downlink di zenith
        self.BASE_LOSS_GW        = 0.005  # % — gateway (parabola besar, stabil)
        self.TRANSIENT_LOSS_ADD  = 6.0    # % — spike loss saat beam acquisition

        # FIX ①: Durasi transient dinaikkan dari 0.40s → 3.0s.
        # Alasan: update_network_graph() hanya dipanggil sekali per tick (~1 detik).
        # Dengan 0.40s, transient expired SEBELUM TC sempat membacanya di tick
        # berikutnya. Dengan 3.0s, spike loss terjadi setidaknya 2-3 tick berturut.
        self.TRANSIENT_DURATION  = 3.0    # detik — durasi beam acquisition

        # FIX ④: Hysteresis untuk seleksi egress — hanya pindah egress jika
        # kandidat baru lebih dekat ke gateway minimal EGRESS_HYSTERESIS_KM km.
        # Mencegah handover egress karena fluktuasi jarak yang tidak signifikan.
        self.EGRESS_HYSTERESIS_KM = 15.0
        # ─────────────────────────────────────────────────────────────────────

        self.logger.info("Memuat Data Ephemeris (JSON)...")
        self.ephemeris_data = self.load_ephemeris()
        self.timestep_interval = self.ephemeris_data.get('timestep_seconds', 1)
        self.current_step_index = 0

        self.speed_of_light = 299792.458   # km/s
        self.max_isl_distance_km = 2500.0  # km
        self.min_elevation_deg = 25.0      # Batas minimal LoS user terminal

        # Menjalankan Thread Simulasi Waktu di latar belakang
        self.sim_thread = hub.spawn(self._simulation_loop)

    def load_ephemeris(self):
        """Fungsi untuk mengambil data ephemeris dari find_satellite.py"""
        try:
            with open('mesh_ephemeris_tdsp.json', 'r') as f:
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

    @set_ev_cls(event.EventLinkDelete, MAIN_DISPATCHER)
    def link_delete_handler(self, ev):
        """Telinga untuk mendengarkan jika ada kabel laser antar-satelit yang putus (LLDP Gagal)"""
        src = ev.link.src.dpid
        dst = ev.link.dst.dpid

        # Abaikan peringatan jika yang putus adalah link ke Antena (s10, s11)
        if src in [10, 11] or dst in [10, 11]:
            return

        self.logger.warning(f"🚨 [RADAR LLDP] ALERT: Link Laser s{src} <---> s{dst} PUTUS!")

        node_src = f"s{src}"
        node_dst = f"s{dst}"

        # Catat ke DeadSwitch
        self.dead_links.add((node_src, node_dst))
        self.dead_links.add((node_dst, node_src))
        if self.G.has_edge(node_src, node_dst):
            self.G.remove_edge(node_src, node_dst)
            self.logger.info(f"🛠️ [SELF-HEALING] Jalur s{src}-s{dst} dicoret dari peta rute.")

    @set_ev_cls(event.EventSwitchLeave, MAIN_DISPATCHER)
    def switch_leave_handler(self, ev):
        """Telinga untuk mendengarkan jika ada Switch/Satelit yang mati total"""
        switch_id = ev.switch.dp.id
        self.logger.error(f"💥 [RADAR LLDP] CRITICAL: Satelit s{switch_id} MATI TOTAL (Out of Service)!")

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

    def write_state(self, ingress, egress, best_path):
        """Tulis kondisi jaringan aktual ke file untuk dibaca website"""
        
        dead_links_list = [list(pair) for pair in self.dead_links]
        dead_ports_list = [list(pair) for pair in self.dead_ports]
        
        now = time.time()
        state = {
            "timestamp": now,
            "ingress": ingress,
            "egress": egress,
            "active_route": best_path,
            "dead_links": dead_links_list,
            "dead_ports": dead_ports_list,
            "active_nodes": list(self.datapaths.keys()),
            # CHANGE ⑥: Expose transient info ke test_runner/visualizer
            "handover_transient": now < self.handover_transient_until,
            "handover_type": self.handover_transient_type
        }
        
        tmp = "controller_state.json.tmp"
        with open(tmp, 'w') as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, "controller_state.json")   # atomic write

    def _simulation_loop(self):
        """
        Jantung dari Time Dependent Short Path dengan Make-Before-Break handover.

        PERUBAHAN dari versi sebelumnya:
        ─ DIHAPUS : clear_all_flows() yang dipanggil setiap tick → menyebabkan
                    jeda tanpa flow rule di setiap siklus 1 detik, berbahaya untuk TCP/UDP.
        ─ DITAMBAH: Deteksi handover eksplisit (ingress/egress berubah).
        ─ DITAMBAH: Make-Before-Break — rute baru diinstall DULU, baru node
                    lama yang tidak ada di rute baru dibersihkan setelah 100ms.
        ─ TIDAK BERUBAH: update_network_graph() (TC delay/bw) tetap berjalan
                    setiap tick untuk menjaga akurasi latency.
        """
        hub.sleep(5)
        self.logger.info("+++ Starting Reactive Simulation Loop (Make-Before-Break)... +++")

        last_mod_time = 0
        tick = 0

        while True:
            # 1. Cek apakah ada perubahan pada file JSON
            try:
                current_mod_time = os.path.getmtime('mesh_ephemeris_tdsp.json')
            except OSError:
                hub.sleep(1)
                continue

            if current_mod_time == last_mod_time and not self.force_handover:
                hub.sleep(0.5)
                continue

            last_mod_time = current_mod_time
            self.logger.info(f"--- [Mendeteksi Perubahan Posisi Satelit - Tick {tick}] ---")

            # 2. Load Data
            self.ephemeris_data = self.load_ephemeris()

            if not self.ephemeris_data or 'satellites' not in self.ephemeris_data:
                self.logger.warning("⏳ File JSON sedang ditulis oleh Radar. Menunggu siklus berikutnya...")
                last_mod_time = 0
                hub.sleep(1)
                continue

            self.current_step_index = 0

            # 3. Update TC metrics (delay/bandwidth) — selalu dilakukan tiap tick
            #    terlepas dari ada/tidak handover. Ini menjaga akurasi latency
            #    yang dihasilkan oleh tc netem sesuai posisi satelit terkini.
            self.update_network_graph()

            # 4. Hitung kandidat ingress/egress baru
            # FIX ③: calculate_handover_points sekarang mengembalikan 4 nilai.
            ingress_sat, ingress_name, egress_sat, egress_name = self.calculate_handover_points()

            # 5. Deteksi handover — FIX ③: bandingkan NAMA SATELIT FISIK, bukan slot.
            # Slot s1-s9 adalah label posisi ranking yang bisa berganti setiap detik
            # meskipun satelit fisiknya sama. Perbandingan nama mencegah handover palsu
            # dan memastikan handover terdeteksi saat satelit fisik benar-benar berganti.
            handover_needed = (
                ingress_name != self.active_ingress_name or
                egress_name  != self.active_egress_name  or
                self.force_handover
            )
            self.force_handover = False

            if ingress_sat and egress_sat:
                if handover_needed:
                    # ══ MAKE-BEFORE-BREAK HANDOVER ══════════════════════════

                    # Tentukan tipe handover berdasarkan perubahan nama satelit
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
                        f"{self.active_ingress_name} → {ingress_name} | "
                        f"{self.active_egress_name} → {egress_name} | "
                        f"Make-Before-Break dimulai"
                    )

                    # ── FIX ①: SET TRANSIENT + LANGSUNG UPDATE TC ────────────
                    # MASALAH LAMA: transient diset di sini, tapi update_network_graph()
                    # sudah dieksekusi di atas (is_transient masih False saat itu).
                    # Tick berikutnya (~1 detik) TRANSIENT_DURATION=0.4s sudah habis.
                    #
                    # SOLUSI: Setelah set transient, panggil update_network_graph()
                    # LAGI sekarang juga — sehingga TC menerima loss spike di tick
                    # yang sama dengan handover, bukan menunggu tick berikutnya.
                    # TRANSIENT_DURATION=3.0s memastikan spike bertahan 2-3 tick.
                    self.handover_transient_until = time.time() + self.TRANSIENT_DURATION
                    self.handover_transient_type  = hw_event_type
                    self.logger.info(
                        f"⚡ [TRANSIENT] Beam acquisition dimulai ({hw_event_type}), "
                        f"durasi={self.TRANSIENT_DURATION*1000:.0f}ms, "
                        f"loss spike +{self.TRANSIENT_LOSS_ADD}%"
                    )

                    # Injeksi TC loss spike SEKARANG (is_transient sudah True)
                    self.update_network_graph()
                    # ────────────────────────────────────────────────────────

                    # ── STEP 1 — MAKE ────────────────────────────────────────
                    best_path = self.calculate_and_install_route(ingress_sat, egress_sat)
                    self._install_antenna_flows(ingress_sat, egress_sat)

                    # ── PROPAGATION WINDOW ───────────────────────────────────
                    hub.sleep(0.1)

                    # ── STEP 2 — BREAK ───────────────────────────────────────
                    if self.active_path:
                        new_path_set = set(best_path) if best_path else set()
                        for node in self.active_path:
                            if node not in new_path_set:
                                node_id = int(node[1:])
                                if node_id in self.datapaths:
                                    self.logger.info(
                                        f"🧹 [CLEANUP] Menghapus flow stale dari {node} "
                                        f"(tidak ada di rute baru)"
                                    )
                                    self._clear_flows_on_switch(self.datapaths[node_id])

                    # Update active state — simpan slot DAN nama satelit
                    self.active_ingress      = ingress_sat
                    self.active_egress       = egress_sat
                    self.active_ingress_name = ingress_name
                    self.active_egress_name  = egress_name
                    self.active_path         = best_path or []

                    if best_path:
                        self.write_state(ingress_sat, egress_sat, best_path)
                    else:
                        self.write_state(ingress_sat, egress_sat, [])

                else:
                    # Tidak ada handover — TC sudah diperbarui di update_network_graph().
                    # Flow rule tidak perlu diubah. Cukup refresh state file untuk website.
                    self.write_state(ingress_sat, egress_sat, self.active_path)

            else:
                self.write_state(ingress_sat, egress_sat, [])

            tick += 1

    # ─── CHANGE ②: Helper — clear flow pada satu switch saja (bukan semua) ──
    def _clear_flows_on_switch(self, datapath):
        """
        Hapus semua flow IPv4 dan ARP pada satu switch tertentu.
        Dipakai hanya saat handover untuk membersihkan node path lama
        yang sudah tidak dipakai di rute baru.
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

    # ─── CHANGE ⑤: Helper — install/update flow antena dalam satu fungsi ────
    def _install_antenna_flows(self, ingress_sat, egress_sat):
        """
        Install (atau perbarui) flow rules pada s10 (UT antenna) dan s11 (GW antenna).
        Dipanggil sebagai bagian dari STEP 1 pada Make-Before-Break handover.

        Karena OFPFC_ADD menggantikan entry lama dengan match+priority yang sama,
        perubahan terjadi atomik — tidak ada celah tanpa forwarding rule pada
        s10/s11 selama handover.
        """
        # ── s10: User Terminal Antenna ──────────────────────────────────────
        if 10 in self.datapaths:
            dp_ut  = self.datapaths[10]
            parser = dp_ut.ofproto_parser
            out_port_ut = int(ingress_sat[1:]) + 1

            self.add_flow(dp_ut, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.254'),
                [parser.OFPActionOutput(out_port_ut)])
            self.add_flow(dp_ut, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.254'),
                [parser.OFPActionOutput(out_port_ut)])
            self.add_flow(dp_ut, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.1'),
                [parser.OFPActionOutput(1)])
            self.add_flow(dp_ut, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.1'),
                [parser.OFPActionOutput(1)])

        # ── s11: Gateway Antenna ─────────────────────────────────────────────
        if 11 in self.datapaths:
            dp_gw  = self.datapaths[11]
            parser = dp_gw.ofproto_parser
            out_port_gw = int(egress_sat[1:]) + 1

            self.add_flow(dp_gw, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.1'),
                [parser.OFPActionOutput(out_port_gw)])
            self.add_flow(dp_gw, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.1'),
                [parser.OFPActionOutput(out_port_gw)])
            self.add_flow(dp_gw, 100,
                parser.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.254'),
                [parser.OFPActionOutput(1)])
            self.add_flow(dp_gw, 100,
                parser.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.254'),
                [parser.OFPActionOutput(1)])

    # ─── TC Execution Engine ─────────────────────────────────────────────────
    def _run_tc_batch(self, iface_tuples):
        """
        Eksekusi batch tc netem ke semua interface secara paralel.

        PERBAIKAN dari versi lama ("sudo bash -c '...'"):

        MASALAH LAMA:
          full_cmd = "sudo bash -c '" + " ; ".join(tc_commands) + "'"
          subprocess.Popen(full_cmd, shell=True, ...)
          (1) sudo meminta password → gagal diam-diam karena stderr=/dev/null
              → tc netem tidak pernah dieksekusi → ping 0.05ms (kernel veth)
          (2) shell=True + single-quote → rentan injection jika ada apostrof
          (3) Popen non-blocking → tidak ada error feedback

        SOLUSI BARU:
          - Tidak pakai sudo sama sekali → ryu-manager HARUS dijalankan
            sebagai root: `sudo ryu-manager controller.py`
            (Mininet sendiri juga butuh root, jadi ini sudah sesuai alur)
          - Tidak pakai shell=True → argv list, aman dari injection
          - Pola "change-or-add": coba `change` dulu (interface sudah ada qdisc),
            fallback ke `add` jika belum ada. Keduanya dicoba langsung di Python
            tanpa perlu bash subshell.
          - Setiap tc dipanggil dengan Popen lalu dikumpulkan dan di-wait bersama
            → efek paralel tanpa blocking controller terlalu lama.

        Parameter:
            iface_tuples : list of (interface_name: str, netem_args: list[str])
                           hasil dari set_interface_metrics()
        """
        if not iface_tuples:
            return

        procs = []
        TC = '/sbin/tc'   # path absolut — tidak bergantung pada PATH environment

        for iface, netem_args in iface_tuples:
            # Coba `change` dulu (qdisc sudah ada dari tick sebelumnya)
            cmd_change = [TC, 'qdisc', 'change', 'dev', iface,
                          'root', 'netem'] + netem_args
            # Fallback: `add` jika qdisc belum ada (tick pertama / setelah reset)
            cmd_add    = [TC, 'qdisc', 'add',    'dev', iface,
                          'root', 'netem'] + netem_args
            try:
                p = subprocess.Popen(cmd_change,
                                     stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE)
                procs.append((p, cmd_add, iface))
            except FileNotFoundError:
                self.logger.error(f"tc binary tidak ditemukan di {TC}. "
                                  f"Install iproute2: sudo dnf install iproute-tc")
                return

        tc_errors = 0
        for p, cmd_add, iface in procs:
            try:
                _, stderr_bytes = p.communicate(timeout=2)
                if p.returncode != 0:
                    # `change` gagal → coba `add` (kondisi normal di tick pertama)
                    r = subprocess.run(cmd_add,
                                       stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE,
                                       timeout=2)
                    if r.returncode != 0:
                        tc_errors += 1
                        err_msg = r.stderr.decode(errors='replace').strip()
                        if tc_errors <= 3:   # batasi spam log
                            self.logger.warning(
                                f"[TC] Gagal set netem pada {iface}: {err_msg}")
            except subprocess.TimeoutExpired:
                p.kill()
                tc_errors += 1

        if tc_errors:
            self.logger.warning(
                f"[TC] {tc_errors} interface gagal di-set. "
                f"Pastikan ryu-manager berjalan dengan sudo.")
    # ─────────────────────────────────────────────────────────────────────────

    # ─── CHANGE ⑥: Dynamic Link Quality Model ────────────────────────────────
    def _compute_link_loss(self, base_loss_pct, elevation_deg,
                           is_transient=False, transient_type=None,
                           affected_interface=None):
        """
        Menghitung packet loss secara dinamis berdasarkan dua faktor:

        1. ELEVASI SATELIT — Model Atmospheric Path Length (1/sin(el)):
           Sinyal radio yang melewati atmosfer pada elevasi rendah menempuh
           jarak lebih panjang melalui lapisan ionosfer dan troposfer, sehingga:
           - Atenuasi sinyal lebih tinggi (free-space path loss)
           - Interferensi multipath lebih besar
           - Ini dimodelkan dengan faktor 1/sin(elevation):
             • Zenith (90°) → sin=1.0, factor=1.0 → loss = base_loss (minimum)
             • Elevasi 45°  → sin≈0.71, factor≈1.41 → loss = 1.41 × base_loss
             • Elevasi 25°  → sin≈0.42, factor≈2.37 → loss = 2.37 × base_loss

        2. HANDOVER TRANSIENT — Beam Acquisition Period (~300-500ms):
           Saat handover terjadi, antena fasa (phased array) perlu mengalihkan
           beam dari satelit lama ke satelit baru. Selama periode akuisisi ini:
           - INGRESS handover → spike loss pada interface UPLINK (user ke satelit)
           - EGRESS handover  → spike loss pada interface DOWNLINK (sat ke gateway)
           - FULL handover    → spike loss pada keduanya
           - RELAY handover   → spike loss kecil pada ISL (beam sudah terkunci,
                                hanya rerouting layer OpenFlow)

        Return: loss_pct (float), sudah di-clamp ke [0, 15.0] %
        """
        # --- Faktor 1: Elevasi ---
        sin_el = math.sin(math.radians(max(elevation_deg, 5.0)))
        el_factor = 1.0 / sin_el   # ≥1.0; makin rendah elevasi makin besar
        dynamic_loss = base_loss_pct * el_factor

        # --- Faktor 2: Transient saat handover ---
        if is_transient and transient_type and affected_interface:
            if transient_type in ('FULL',):
                # Full handover: semua interface terdampak
                dynamic_loss += self.TRANSIENT_LOSS_ADD
            elif transient_type == 'INGRESS' and 's10-eth' in affected_interface:
                # Ingress: uplink user (s10) terdampak
                dynamic_loss += self.TRANSIENT_LOSS_ADD
            elif transient_type == 'EGRESS' and '-eth2' in affected_interface:
                # Egress: interface gateway (eth2 satelit) terdampak
                dynamic_loss += self.TRANSIENT_LOSS_ADD
            elif transient_type == 'RELAY':
                # Relay: hanya ISL yang terdampak, loss spike lebih kecil
                if '-eth' in affected_interface and 'eth1' not in affected_interface                         and 'eth2' not in affected_interface and 's10' not in affected_interface                         and 's11' not in affected_interface:
                    dynamic_loss += self.TRANSIENT_LOSS_ADD * 0.4

        return round(min(dynamic_loss, 15.0), 3)
    # ─────────────────────────────────────────────────────────────────────────

    def set_interface_metrics(self, interface_name, delay_ms, bw_mbps=None, loss_pct=None):
        """
        Membangun argumen netem untuk satu interface.

        Return: list of str — argv list siap dipakai subprocess,
                berisi pasangan (change_args, add_args) untuk pola
                "change-or-add" yang akan dirakit di _run_tc_batch().

        CATATAN ARSITEKTUR:
        Fungsi ini TIDAK lagi membangun string shell. Sebelumnya command
        dibangun sebagai string bash -c '...' yang rentan:
          - single-quote injection jika argumen mengandung apostrof
          - sudo password prompt jika proses tidak berjalan sebagai root
        Sekarang dikembalikan sebagai list argv yang aman, dan eksekusi
        dilakukan oleh _run_tc_batch() via subprocess tanpa shell=True.
        """
        delay_us  = max(1, int(delay_ms * 1000))
        netem_args = ["delay", f"{delay_us}us"]

        if bw_mbps:
            netem_args += ["rate", f"{bw_mbps}mbit"]

        if loss_pct and loss_pct > 0:
            netem_args += ["loss", f"{loss_pct:.4f}%"]

        # Kembalikan sebagai tuple (interface, netem_args) untuk dirakit oleh batch runner
        return (interface_name, netem_args)

    def update_network_graph(self):
        """
        Memperbarui graf jaringan dan menyuntikkan parameter TC (delay, bandwidth, loss)
        ke setiap interface berdasarkan posisi satelit saat ini.

        CHANGE ⑥ — Loss sekarang DINAMIS, bukan konstan:
        - Loss dihitung oleh _compute_link_loss() berdasarkan:
          (a) Elevasi satelit → model 1/sin(elevation) untuk atmospheric path loss
          (b) Status transient handover → spike loss saat beam acquisition
        - Ini menyebabkan handover benar-benar terlihat dampaknya pada grafik
          throughput (TCP CWND drop) dan packet loss UDP.
        """
        self.G.clear()

        for i in range(1, 10):
            self.G.add_node(f"s{i}")

        tc_commands = []

        # Cek apakah saat ini sedang dalam periode transient handover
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
            sat_num = int(s_id[1:])
            elevation = trajectory['elevation_deg']

            # --- 1. USER LINK (Bumi <-> Satelit) ---
            dist_user = trajectory['distance_user_km']
            delay_user_ms = (dist_user / self.speed_of_light) * 1000

            # CHANGE ⑥: Loss uplink — dinamis berdasarkan elevasi + transient
            iface_uplink = f"s10-eth{sat_num+1}"
            loss_uplink = self._compute_link_loss(
                self.BASE_LOSS_UPLINK, elevation,
                is_transient=is_transient, transient_type=hw_type,
                affected_interface=iface_uplink
            )
            # Egress s10: sinyal UPLINK dari antena user ke satelit
            # BW kecil (20 Mbps, setara uplink Starlink residential)
            tc_commands.append(self.set_interface_metrics(
                iface_uplink, delay_user_ms, bw_mbps=20, loss_pct=loss_uplink))

            # CHANGE ⑥: Loss downlink — dinamis
            iface_downlink = f"{s_id}-eth1"
            loss_downlink = self._compute_link_loss(
                self.BASE_LOSS_DOWNLINK, elevation,
                is_transient=is_transient, transient_type=hw_type,
                affected_interface=iface_downlink
            )
            # Egress satelit-eth1: sinyal DOWNLINK dari satelit ke antena user
            # BW sedang (150 Mbps, setara downlink Starlink residential)
            tc_commands.append(self.set_interface_metrics(
                iface_downlink, delay_user_ms, bw_mbps=150, loss_pct=loss_downlink))

            # --- 2. GATEWAY LINK (Gateway <-> Satelit) ---
            # Gateway parabola besar: BW besar dan hampir bebas loss (BASE_LOSS_GW)
            dist_gw = trajectory['distance_gw_km']
            delay_gw_ms = (dist_gw / self.speed_of_light) * 1000

            iface_gw_ant   = f"s11-eth{sat_num+1}"
            iface_sat_gw   = f"{s_id}-eth2"
            loss_gw = self._compute_link_loss(
                self.BASE_LOSS_GW, elevation,
                is_transient=is_transient, transient_type=hw_type,
                affected_interface=iface_sat_gw
            )
            tc_commands.append(self.set_interface_metrics(
                iface_gw_ant, delay_gw_ms, bw_mbps=1000, loss_pct=loss_gw))
            tc_commands.append(self.set_interface_metrics(
                iface_sat_gw, delay_gw_ms, bw_mbps=1000, loss_pct=loss_gw))

            # --- 3. INTER-SATELLITE LINK (Laser Antar Satelit) ---
            # ISL laser: hampa udara, loss hanya saat transient RELAY/FULL
            isl_distances = trajectory['isl_distance_km']
            valid_neighbours = {}
            for target_id, distance_km in isl_distances.items():
                if distance_km <= self.max_isl_distance_km:
                    if (s_id, target_id) not in self.dead_links and (target_id, s_id) not in self.dead_links:
                        valid_neighbours[target_id] = distance_km

            closest_neighbours = sorted(valid_neighbours.items(), key=lambda item: item[1])[:4]

            for target_id, distance_km in closest_neighbours:
                delay_isl_ms = (distance_km / self.speed_of_light) * 1000
                self.G.add_edge(s_id, target_id, weight=delay_isl_ms)

                target_num = int(target_id[1:])
                port_num = target_num + 2
                iface_isl = f"{s_id}-eth{port_num}"

                loss_isl = self._compute_link_loss(
                    0.0, elevation,
                    is_transient=is_transient, transient_type=hw_type,
                    affected_interface=iface_isl
                )
                tc_commands.append(self.set_interface_metrics(
                    iface_isl, delay_isl_ms, bw_mbps=2000,
                    loss_pct=loss_isl if loss_isl > 0 else None))

        # Eksekusi semua command tc (atomic batch, tanpa sudo, tanpa shell=True)
        self._run_tc_batch(tc_commands)

        self.logger.info(
            f"Network Graph Updated. Links: {self.G.number_of_edges()} | "
            f"Transient: {'AKTIF ('+hw_type+')' if is_transient else 'OFF'}")

    def calculate_handover_points(self):
        """
        Menentukan satelit mana yang terhubung ke User (Ingress) dan Gateway (Egress).

        FIX ③: Sekarang mengembalikan EMPAT nilai — slot ID DAN nama satelit fisik.
        Nama digunakan oleh _simulation_loop untuk deteksi handover yang benar.

        FIX ④: Seleksi egress menggunakan hysteresis (EGRESS_HYSTERESIS_KM) — egress
        hanya berpindah ke kandidat baru jika kandidat tersebut:
          (a) satelit fisik BERBEDA dari egress aktif, DAN
          (b) lebih dekat ke gateway minimal EGRESS_HYSTERESIS_KM km.
        Ini mencegah handover egress palsu akibat fluktuasi jarak yang kecil.
        """
        best_ingress      = None
        best_ingress_name = None
        best_egress       = None
        best_egress_name  = None
        highest_elevation = -1
        shortest_gw_dist  = float('inf')

        for s_id, data in self.ephemeris_data['satellites'].items():
            trajectory = data['trajectory'][self.current_step_index]
            sat_num    = int(s_id[1:])
            sat_name   = data['name']

            # ── Seleksi Ingress: elevasi tertinggi ──────────────────────────
            if (sat_num, 1) not in self.dead_ports:
                if (trajectory['elevation_deg'] > highest_elevation and
                        trajectory['elevation_deg'] >= self.min_elevation_deg):
                    highest_elevation = trajectory['elevation_deg']
                    best_ingress      = s_id
                    best_ingress_name = sat_name

            # ── Seleksi Egress: jarak terpendek ke gateway ──────────────────
            if (sat_num, 2) not in self.dead_ports:
                dist = trajectory['distance_gw_km']
                if dist < shortest_gw_dist:
                    shortest_gw_dist = dist
                    best_egress      = s_id
                    best_egress_name = sat_name

        # ── FIX ④: Hysteresis Egress ────────────────────────────────────────
        # Jika egress terpilih adalah satelit BERBEDA dari yang aktif, periksa
        # apakah perbedaan jaraknya cukup signifikan untuk membenarkan handover.
        # Jika tidak cukup signifikan, pertahankan egress saat ini.
        if (self.active_egress_name and
                best_egress_name != self.active_egress_name):
            # Cari jarak egress aktif saat ini di data ephemeris
            current_egress_dist = None
            for s_id, data in self.ephemeris_data['satellites'].items():
                if data['name'] == self.active_egress_name:
                    sat_num = int(s_id[1:])
                    if (sat_num, 2) not in self.dead_ports:
                        current_egress_dist = data['trajectory'][
                            self.current_step_index]['distance_gw_km']
                        current_egress_slot = s_id
                    break

            if current_egress_dist is not None:
                improvement = current_egress_dist - shortest_gw_dist
                if improvement < self.EGRESS_HYSTERESIS_KM:
                    # Perbaikan tidak signifikan → pertahankan egress aktif
                    best_egress      = current_egress_slot
                    best_egress_name = self.active_egress_name
                    shortest_gw_dist = current_egress_dist
        # ────────────────────────────────────────────────────────────────────

        if best_ingress:
            self.logger.info(
                f"Handover Ingress: {best_ingress} ({best_ingress_name}) "
                f"- Elevation: {highest_elevation:.2f}°")
        else:
            self.logger.info("Handover Gagal : Tidak ada satelit diatas 25 derajat")

        if best_egress:
            self.logger.info(
                f"Handover Egress : {best_egress} ({best_egress_name}) "
                f"- Jarak : {shortest_gw_dist:.2f} km")

        return best_ingress, best_ingress_name, best_egress, best_egress_name

    def add_flow(self, datapath, priority, match, action, buffer_id=None, idle_timeout=0, hard_timeout=0):
        """
        Fungsi standar untuk mengirimkan aturan OpenFlow ke Switch.

        CHANGE ③: hard_timeout diubah dari 8 → 0 (permanen).
        Sebelumnya hard_timeout=8 menyebabkan flow rule expired otomatis
        setelah 8 detik bahkan tanpa handover → packet DROP → spike latency.
        Dengan hard_timeout=0, flow hanya dihapus via OFPFC_DELETE eksplisit
        yang dipanggil oleh _clear_flows_on_switch() saat handover terjadi.
        """
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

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
        """
        Menghapus semua aturan OpenFlow IPv4 dan ARP dari semua switch.

        CATATAN: Fungsi ini masih ada sebagai utilitas debugging / emergency reset,
        tapi TIDAK lagi dipanggil secara otomatis di _simulation_loop.
        Panggil manual dari Ryu CLI atau event darurat saja.
        """
        for dpid, datapath in self.datapaths.items():
            self._clear_flows_on_switch(datapath)

    def calculate_and_install_route(self, ingress, egress):
        try:
            best_path = nx.shortest_path(self.G, source=ingress, target=egress, weight='weight')
            total_delay = nx.shortest_path_length(self.G, source=ingress, target=egress, weight='weight')

            real_path_names = [self.ephemeris_data['satellites'][node]['name'] for node in best_path]
            self.logger.info(f"Rute terbaik : {' -> '.join(real_path_names)}")
            self.logger.info(f"Total Estimasi ISL delay : {total_delay:.2f} ms")

            for i in range(len(best_path)):
                current_node = best_path[i]
                current_id = int(current_node[1:])

                if current_id not in self.datapaths:
                    self.logger.warning(f"Satellite {current_node} belum terhubung ke controller, rute ditunda")
                    continue

                datapath = self.datapaths[current_id]
                parser = datapath.ofproto_parser

                if current_node == egress:
                    out_port_fwd = 2
                else:
                    next_node = best_path[i + 1]
                    out_port_fwd = int(next_node[1:]) + 2

                if current_node == ingress:
                    out_port_rev = 1
                else:
                    prev_node = best_path[i - 1]
                    out_port_rev = int(prev_node[1:]) + 2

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

            return best_path

        except nx.NetworkXNoPath:
            self.logger.error(f"❌ Rute dari {ingress} ke {egress} terputus! Tidak ada jalur ISL yang tersedia.")
            return None