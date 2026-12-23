from sdn import (App, CONFIG_DISPATCHER, DEAD_DISPATCHER, MAIN_DISPATCHER,
                 event, hub, new_lock, ofp_event, ofproto_v1_3, set_ev_cls,
                 switches)      # Ryu atau OS-Ken, tergantung lingkungan
import functools
import networkx as nx
import json
import math
import os
import subprocess
import time
from collections import deque

# ── infra/replay §13.7: sumber tunggal logika handover (LANGKAH 1-3 §6). ──
# Dipakai controller (wrapper calculate_handover_points) & harness offline.
# CATATAN: build_greedy_topology (topology.py) SENGAJA belum di-wire ke
# update_network_graph (Opsi A) — graph & TC ISL terjalin & TC asimetris,
# lihat CLAUDE.md §6/§10. Ditunda ke Tahap 3+.
import handover
import constellation as C   # satu sumber jumlah slot & penomoran
import dish                 # bidang pandang dish (default off)
import pop_routing          # aturan flow mode tiga dish
import sat_versions         # batas ISL per versi satelit
import tc_batch   # TC_MODE=batch: satu proses `tc -batch` per tick (sim/satellite-versions)

def _locked(method):
    """Jalankan method sambil memegang self._lock."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class StarlinkController(App):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    # Radar LDDP
    _CONTEXTS = {'switches': switches.Switches}

    def __init__(self, *args, **kwargs):
        super(StarlinkController, self).__init__(*args, **kwargs)

        # Menjaga state di bawah ini saat loop dan handler berjalan serentak.
        self._lock = new_lock()
        # Sesi Switch s1-s9
        self.datapaths = {}
        # Inisialisasi Grafik Mesh Jaringan
        self.G = nx.Graph()
        # DeadSwitch
        self.dead_links = set()
        # Heartbeat: dpid → jumlah echo berturut-turut yang belum dibalas, dan
        # dpid → datapath yang TCP-nya masih tersambung (termasuk yang divonis
        # tak responsif, agar bisa dipulihkan).
        self.missed_echo = {}
        self.connected = {}
        self.MAX_MISSED_ECHO = 5      # × interval 2 s
        self.heartbeat_thread = hub.spawn(self._monitor_heartbeat)
        # DeadPort
        self.dead_ports = set()
        self.force_handover = False
        # Token sesi radar terakhir (§15.10): berubah → reset state routing
        self._last_session = None
        # Untuk dashboard (api.py), tidak memengaruhi routing
        self.started_at = time.time()
        self.state_written = False
        self.handover_events = deque(maxlen=50)
        self._handover_seq = 0
        self._last_attachment = {}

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
        # Base loss link (%). Model: base × 1/sin(elevasi), cap 15% (§15.11).
        # DASAR ILMIAH konfigurasi angka ini: BELUM di-grounding (TODO §15.11).
        self.BASE_LOSS_UPLINK    = 0.20
        self.BASE_LOSS_DOWNLINK  = 0.08
        self.BASE_LOSS_GW        = 0.005
        self.TRANSIENT_LOSS_ADD  = 6.0

        # ── Flag diagnostik NOISE_FREE (§15.11) ──────────────────────────────
        # netem `loss` = drop ACAK (PRNG kernel, tak di-seed) → sumber non-
        # determinisme utama antar-run. NOISE_FREE=1 → nol-kan semua base+
        # transient loss untuk mengukur noise floor tanpa loss acak. HANYA
        # diagnostik — realisme fisik (loss elevasi-dependen) HILANG saat aktif.
        if os.environ.get('NOISE_FREE', '').lower() in ('1', 'true', 'yes', 'on'):
            self.BASE_LOSS_UPLINK   = 0.0
            self.BASE_LOSS_DOWNLINK = 0.0
            self.BASE_LOSS_GW       = 0.0
            self.TRANSIENT_LOSS_ADD = 0.0
            self.logger.warning(
                "⚠⚠⚠ [NOISE_FREE] SEMUA base+transient loss = 0 (diagnostik "
                "§15.11). delay & bw TETAP. Hasil TIDAK realistis — JANGAN "
                "dipakai sebagai klaim performa algoritma resmi. ⚠⚠⚠")

        # Loss buatan saat handover geometri bisa dimatikan bila gangguan slot
        # 15 detik disuntik jadwal15.py (`--no-handover-loss`). Default: aktif.
        if os.environ.get('HANDOVER_LOSS', '1').strip() == '0':
            self.TRANSIENT_LOSS_ADD = 0.0
            self.logger.info("[HANDOVER] loss transient dimatikan (HANDOVER_LOSS=0)")

        # FIX ①: Durasi transient 3.0s
        self.TRANSIENT_DURATION  = 3.0

        # FIX ④: Hysteresis egress
        self.EGRESS_HYSTERESIS_KM = 15.0
        # ─────────────────────────────────────────────────────────────────────

        # ── Cara menerapkan netem tiap tick ──────────────────────────────────
        # 'proc'  (DEFAULT) = cara lama: satu proses `tc` per interface.
        # 'batch'           = satu proses `tc -force -batch -` (tc_batch.py).
        # Perintah netem yang dihasilkan SAMA; hanya cara pengirimannya berbeda.
        # Aktifkan: `sudo bash run_controller.sh --tc-batch` (sudo menghapus env,
        # jadi flag itu fallback yang selalu jalan) atau TC_MODE=batch.
        self.TC_MODE = os.environ.get('TC_MODE', 'proc').strip().lower()
        if self.TC_MODE not in ('proc', 'batch'):
            self.logger.warning(f"TC_MODE='{self.TC_MODE}' tidak dikenal — pakai 'proc'.")
            self.TC_MODE = 'proc'
        self.logger.info(f"[TC] Mode penerapan netem: {self.TC_MODE}")

        # 'version' (default) = batas ISL per versi satelit (v1.0=0, v1.5/v2=3,
        # v3=6). 'uniform' = perilaku lama, 3 ISL untuk semua
        # (`sudo bash run_controller.sh --uniform-isl`).
        self.ISL_MODEL = os.environ.get('ISL_MODEL', 'version').strip().lower()
        if self.ISL_MODEL not in ('version', 'uniform'):
            self.logger.warning(f"ISL_MODEL='{self.ISL_MODEL}' tidak dikenal — pakai 'version'.")
            self.ISL_MODEL = 'version'
        self.isl_caps = None
        self.logger.info(f"[ISL] Model ISL: {self.ISL_MODEL}")

        # Bidang pandang dish per user terminal. Default 'off' = perilaku lama.
        # Aktifkan: `sudo bash run_controller.sh --dish=v4` (atau --dish1=/--dish2=).
        # Nama profil salah → controller gagal start (bukan diam-diam 'off').
        self.dish_profiles = dish.profil_dari_env(
            os.environ, (1, 2, 3) if C.TIGA_DISH else (1, 2))
        self.dish_ok = dish.buat_filter(*self.dish_profiles)
        self.logger.info(f"[DISH] {dish.ringkas(*self.dish_profiles)}")

        # Mode tiga dish (--tiga-dish / TIGA_DISH=1): tiap dish turun lewat ground
        # station wilayahnya. Tanpa flag, semua di bawah ini tidak dipakai.
        self.flow_terpasang = {}     # {(dpid, in_port, ip): out_port}
        self.egress_gs = {}          # {wilayah: nama satelit egress cadangan}
        self.nama_tiga = {}          # {dish: (nama ingress, nama egress)}
        self.path_tiga = {}          # {dish: [s_id, ...]}
        if C.TIGA_DISH:
            self.logger.info(
                f"[MODE] Tiga dish: {C.N_SAT} slot satelit, loss handover geometri "
                f"tidak disuntik (gangguan lewat jadwal15.py)")

        # Pasang ulang flow juga bila PATH berubah walau ingress/egress tetap,
        # agar paket mengikuti path yang dihitung. Perilaku lama (hanya saat
        # nama berubah): `sudo bash run_controller.sh --no-path-reinstall`.
        self.PATH_REINSTALL = os.environ.get('PATH_REINSTALL', '1').strip() != '0'
        self.logger.info(f"[FLOW] Pasang ulang saat path berubah: "
                         f"{'ya' if self.PATH_REINSTALL else 'tidak (perilaku lama)'}")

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
    @_locked
    def echo_reply_handler(self, ev):
        """Telinga untuk menangkap balasan Heartbeat dari satellite"""
        datapath = ev.msg.datapath
        dpid = datapath.id
        if self.connected.get(dpid) is not datapath:
            return
        self.missed_echo[dpid] = 0
        if dpid not in self.datapaths:
            self.logger.info(f"✅ [HEARTBEAT] s{dpid} membalas lagi — didaftarkan ulang")
            self._register_switch(datapath)
            self.force_handover = True      # pasang ulang flow rute

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    @_locked
    def switch_features_handler(self, ev):
        """Fungsi dipanggil otomatis setiap s1-s9 terhubung ke controller"""
        datapath = ev.msg.datapath
        self.connected[datapath.id] = datapath
        self.missed_echo[datapath.id] = 0
        self.logger.info(f"Switch Satellites {datapath.id} connected")
        self._register_switch(datapath)

    @set_ev_cls(ofp_event.EventOFPStateChange, DEAD_DISPATCHER)
    @_locked
    def switch_disconnect_handler(self, ev):
        """TCP ke switch benar-benar putus: lupakan switch itu."""
        datapath = ev.datapath
        if datapath.id is None or self.connected.get(datapath.id) is not datapath:
            return
        self.logger.error(f"💥 [OPENFLOW] Koneksi s{datapath.id} putus")
        self.connected.pop(datapath.id, None)
        self.missed_echo.pop(datapath.id, None)
        self.datapaths.pop(datapath.id, None)

    def _register_switch(self, datapath):
        """Daftarkan switch dan kembalikan ke keadaan awal (tanpa flow rute)."""
        dpid = datapath.id
        self.datapaths[dpid] = datapath
        if C.TIGA_DISH:     # flow switch ini akan dibersihkan: catat ulang dari nol
            self.flow_terpasang = {k: v for k, v in self.flow_terpasang.items()
                                   if k[0] != dpid}
            self.force_handover = True

        # ── Q10 FIX: Bersihkan stale flows dari sesi sebelumnya ──────────
        self._clear_flows_on_switch(datapath)
        self.logger.info(f"🧹 [STARTUP] Stale flows dibersihkan dari s{dpid}")

        # ── ARAH 2 (Bagian 3): Default-DROP di port ISL non-aktif ────────
        # Topologi Mininet full-mesh menyediakan 14 port ISL fisik per
        # satelit, tapi hanya 3 yang dipakai (3-laser). Tanpa penegakan,
        # paket bisa "bocor" lewat port yang secara logika tak ada ISL-nya.
        #
        # Solusi: pasang DROP priority 1 (default-deny) di SEMUA port ISL.
        # Flow forward rute (priority 20) akan MENANG di port aktif,
        # sisanya (port non-aktif) tetap DROP. Begitu sebuah port tak lagi
        # punya flow forward (setelah cleanup), DROP 1 langsung menutupnya.
        #
        # Hanya untuk SATELIT (dpid 1-15). Match eth_type IPv4/ARP saja →
        # LLDP (0x88cc) TIDAK kena, topology discovery tetap jalan.
        if C.is_sat(dpid):
            parser = datapath.ofproto_parser
            sewilayah = C.sats_wilayah(C.wilayah(dpid))
            for j in sewilayah:
                if j == dpid:
                    continue                 # tak ada ISL ke diri sendiri
                isl_port = C.isl_port(j)     # eth(target+3)
                for eth_type in (0x0800, 0x0806):
                    self.add_flow(
                        datapath, 1,
                        parser.OFPMatch(eth_type=eth_type, in_port=isl_port),
                        [])                  # action kosong = DROP
            self.logger.info(f"🛡️ [ANTI-BOCOR] Default-DROP terpasang di {len(sewilayah) - 1} port ISL s{dpid}")

    @set_ev_cls(event.EventLinkDelete, MAIN_DISPATCHER)
    @_locked
    def link_delete_handler(self, ev):
        """Telinga untuk mendengarkan jika ada kabel laser antar-satelit yang putus"""
        src = ev.link.src.dpid
        dst = ev.link.dst.dpid

        if src in C.antenna_dpids() or dst in C.antenna_dpids():
            return

        # LLDP kedaluwarsa juga terjadi bila controller sendiri lambat memproses,
        # padahal link masih hidup. Link dicoret hanya lewat status port
        # (port_status_handler), bukan dari sini.
        self.logger.debug(f"[RADAR LLDP] LLDP s{src} <---> s{dst} kedaluwarsa (diabaikan)")

    @set_ev_cls(event.EventLinkAdd, MAIN_DISPATCHER)
    @_locked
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

        if src in C.antenna_dpids() or dst in C.antenna_dpids():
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
    @_locked
    def switch_leave_handler(self, ev):
        """Telinga untuk mendengarkan jika ada Switch/Satelit yang mati total"""
        switch_id = ev.switch.dp.id
        self.logger.error(f"💥 [RADAR LLDP] CRITICAL: Satelit s{switch_id} MATI TOTAL!")

        if switch_id in self.datapaths:
            del self.datapaths[switch_id]

    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    @_locked
    def port_status_handler(self, ev):
        """Telinga untuk mendengarkan jika ada Port yang mati"""
        msg = ev.msg
        dp = msg.datapath
        ofp = dp.ofproto
        port = msg.desc

        if not C.is_sat(dp.id):
            return

        if msg.reason == ofp.OFPPR_MODIFY or msg.reason == ofp.OFPPR_DELETE:
            if port.state & ofp.OFPPS_LINK_DOWN:
                if (dp.id, port.port_no) not in self.dead_ports:
                    self.logger.error(f"💥 [RADAR PORT] CRITICAL: Port {port.port_no} pada Satelit s{dp.id} MATI!")
                    self.dead_ports.add((dp.id, port.port_no))
                    self.force_handover = True
                    self._set_isl_dead(dp.id, port.port_no, True)
            else:
                if (dp.id, port.port_no) in self.dead_ports:
                    self.logger.info(f"✅ [RADAR PORT] INFO: Port {port.port_no} pada Satelit s{dp.id} HIDUP Kembali!")
                    self.dead_ports.remove((dp.id, port.port_no))
                    self.force_handover = True
                    self._set_isl_dead(dp.id, port.port_no, False)

    def _set_isl_dead(self, dpid, port_no, dead):
        """Coret / pulihkan ISL yang memakai port ini (port antena diabaikan)."""
        target = port_no - C.isl_port(0)
        if not C.is_sat(target) or target == dpid:
            return
        a, b = f"s{dpid}", f"s{target}"
        if not dead:
            # Ujung seberang masih down → link tetap mati.
            if (target, C.isl_port(dpid)) not in self.dead_ports:
                self.dead_links.difference_update({(a, b), (b, a)})
            return
        self.dead_links.update({(a, b), (b, a)})
        if self.G.has_edge(a, b):
            self.G.remove_edge(a, b)
        self.logger.info(f"🛠️ [SELF-HEALING] Jalur {a}-{b} dicoret dari peta rute.")

    def _monitor_heartbeat(self):
        """Loop latar belakang untuk mengirimkan Echo Request"""
        hub.sleep(10)
        while True:
            hub.sleep(2)
            self._heartbeat_step()

    @_locked
    def _heartbeat_step(self):
        """Satu putaran heartbeat.

        Yang dihitung adalah echo berturut-turut tanpa balasan, bukan selisih
        jam: bila controller sendiri macet, hitungan hanya naik satu per
        putaran, sehingga switch tidak divonis mati serentak.
        """
        for dpid, datapath in list(self.connected.items()):
            if (self.missed_echo.get(dpid, 0) >= self.MAX_MISSED_ECHO
                    and dpid in self.datapaths):
                self.logger.error(
                    f"💥 [HEARTBEAT] s{dpid} tidak membalas "
                    f"{self.MAX_MISSED_ECHO} echo berturut-turut")
                del self.datapaths[dpid]
                if self.G.has_node(f"s{dpid}"):
                    self.G.remove_node(f"s{dpid}")

            self.missed_echo[dpid] = self.missed_echo.get(dpid, 0) + 1
            parser = datapath.ofproto_parser
            datapath.send_msg(parser.OFPEchoRequest(datapath, data=b'Ryu_Heartbeat'))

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

        satelit = self.ephemeris_data.get('satellites', {})
        self._record_handovers({
            ('ut1', 'ingress'): self.active_ingress,
            ('ut1', 'egress'): self.active_egress,
            ('ut2', 'ingress'): self.active_ingress_ut2,
            ('ut2', 'egress'): self.active_egress_ut2,
            **({('ut3', 'ingress'): (self.path_tiga.get(3) or [None])[0],
                ('ut3', 'egress'): (self.path_tiga.get(3) or [None])[-1]}
               if C.TIGA_DISH else {}),
        } if routing_mode != "no-satellite" else {}, now)

        state = {
            "timestamp": now,
            "controller_started_at": self.started_at,
            # Tick radar yang menghasilkan state ini, dan nama satelit per slot
            # pada tick itu (slot bisa berganti satelit di tick berikutnya).
            "mesh_tick": self.ephemeris_data.get('tick'),
            "mesh_session_id": self.ephemeris_data.get('session_id'),
            "slot_names": {s: d['name'] for s, d in satelit.items()},
            "isl_model": self.ISL_MODEL,
            "handover_events": list(self.handover_events),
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
            "dish": {f"ut{n}": p.nama if p else "off"
                     for n, p in enumerate(self.dish_profiles, 1)},
            "active_isl_edges": active_isl_edges, 
            "dead_links": dead_links_list,
            "dead_ports": dead_ports_list,
            "active_nodes": sorted(
                [f"s{dpid}" for dpid in self.datapaths.keys() if dpid not in C.antenna_dpids()]),
            "handover_transient": now < self.handover_transient_until,
            # ── QCS1 FIX: gunakan current_hw_type (bisa None) ───────────────
            "handover_type": current_hw_type
            # ─────────────────────────────────────────────────────────────────
        }

        if C.TIGA_DISH:
            jalur3 = self.path_tiga.get(3) or []
            state.update({
                "tiga_dish": True,
                "ingress_ut3": jalur3[0] if jalur3 else None,
                "egress_ut3": jalur3[-1] if jalur3 else None,
                "active_route_ut3": jalur3,
                "lokasi": {"dish": {n: dish.lokasi(n) for n in (1, 2, 3)},
                           "gs": dish.GS_LOKASI, "pop": dish.POP_LOKASI},
            })

        tmp = "controller_state.json.tmp"
        with open(tmp, 'w') as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, "controller_state.json")
        self.state_written = True

    def _record_handovers(self, attachment, now):
        """Catat pergantian satelit per terminal sejak state terakhir ditulis."""
        satelit = self.ephemeris_data.get('satellites', {})
        for terminal, role in {**self._last_attachment, **attachment}:
            s_id = attachment.get((terminal, role))
            new = satelit[s_id]['name'] if s_id in satelit else None
            old = self._last_attachment.get((terminal, role))
            if new == old:
                continue
            self._last_attachment[(terminal, role)] = new
            self._handover_seq += 1
            self.handover_events.append({
                "id": self._handover_seq, "timestamp": now,
                "mesh_tick": self.ephemeris_data.get('tick'),
                "terminal": terminal, "role": role,
                "from": old, "to": new, "to_slot": s_id})

    def _write_heartbeat(self):
        """Tanda loop simulasi hidup, juga saat data radar diam."""
        beat = {"timestamp": time.time(), "started_at": self.started_at,
                "state_written": self.state_written}
        tmp = "controller_heartbeat.json.tmp"
        try:
            with open(tmp, 'w') as f:
                json.dump(beat, f)
            os.replace(tmp, "controller_heartbeat.json")
        except OSError as e:
            self.logger.warning(f"Gagal menulis heartbeat: {e}")

    def _read_session_marker(self):
        """Token sesi radar (radar_session.json). None bila tak ada/rusak.
        Berubah tiap find_satellites START → sinyal reset state (§15.10)."""
        try:
            with open("radar_session.json") as f:
                return json.load(f).get("session_id")
        except (OSError, json.JSONDecodeError, ValueError):
            return None

    @_locked
    def _reset_routing_state(self):
        """Reset pointer routing IN-MEMORY ke kondisi __init__ (§15.10).

        HANYA state in-memory (active_*/transient) + force_handover=True.
        TIDAK menyentuh flow OpenFlow / TC / anti-bocor — tick berikutnya
        memasang ulang lewat make-before-break normal, persis seperti controller
        yang baru start. Dipicu saat sesi radar baru (find_satellites restart)."""
        self.active_ingress = None
        self.active_egress  = None
        self.active_path    = []
        self.active_ingress_name = None
        self.active_egress_name  = None
        self.active_ingress_ut2      = None
        self.active_ingress_ut2_name = None
        self.active_egress_ut2       = None
        self.active_egress_ut2_name  = None
        self.active_path_ut2         = []
        self.handover_transient_until = 0.0
        self.handover_transient_type  = None
        self.force_handover = True
        # Mode tiga dish: lupakan hysteresis, tetapi flow_terpasang tetap
        # mencerminkan isi switch.
        self.egress_gs, self.nama_tiga = {}, {}

    def _mesh_cocok_mode(self):
        """False bila mesh ditulis radar dengan mode yang berbeda dari controller."""
        satelit = self.ephemeris_data['satellites']
        if any(int(s[1:]) > C.N_SAT for s in satelit):
            self.logger.error("Mesh berisi slot di atas jumlah satelit: radar jalan "
                              "dengan --tiga-dish sedangkan controller tidak?")
            return False
        if C.TIGA_DISH and any('elevation_ut3_deg' not in d['trajectory'][0]
                               for d in satelit.values()):
            self.logger.error("Mesh tidak punya data Dish3: jalankan radar dengan "
                              "--tiga-dish")
            return False
        return True

    def _match_ip(self, parser, in_port, ip):
        dasar = {} if in_port is None else {'in_port': in_port}
        return (parser.OFPMatch(eth_type=0x0800, ipv4_dst=ip, **dasar),
                parser.OFPMatch(eth_type=0x0806, arp_tpa=ip, **dasar))

    def _sinkron_flow(self, seharusnya):
        """Samakan flow switch dengan `seharusnya`: tambah/ganti dulu, baru hapus."""
        tambah = [(k, v) for k, v in seharusnya.items()
                  if self.flow_terpasang.get(k) != v]
        tambah.sort(key=lambda kv: not C.is_sat(kv[0][0]))   # satelit dulu, baru antena
        hapus = [k for k in self.flow_terpasang if k not in seharusnya]

        for (dpid, in_port, ip), keluar in tambah:
            dp = self.datapaths.get(dpid)
            if dp is None:
                continue
            port = (dp.ofproto.OFPP_IN_PORT if keluar == pop_routing.IN_PORT
                    else keluar)
            for match in self._match_ip(dp.ofproto_parser, in_port, ip):
                self.add_flow(dp, 20, match,
                              [dp.ofproto_parser.OFPActionOutput(port)])
            self.flow_terpasang[(dpid, in_port, ip)] = keluar

        if tambah and hapus:
            hub.sleep(0.1)
        for dpid, in_port, ip in hapus:
            dp = self.datapaths.get(dpid)
            if dp is not None:
                ofp = dp.ofproto
                for match in self._match_ip(dp.ofproto_parser, in_port, ip):
                    dp.send_msg(dp.ofproto_parser.OFPFlowMod(
                        datapath=dp, command=ofp.OFPFC_DELETE_STRICT, priority=20,
                        out_port=ofp.OFPP_ANY, out_group=ofp.OFPG_ANY, match=match))
            del self.flow_terpasang[(dpid, in_port, ip)]
        return len(tambah), len(hapus)

    @_locked
    def _tick_tiga_dish(self):
        """Satu tick mode tiga dish: rute per wilayah, samakan flow, tulis state."""
        satelit = self.ephemeris_data['satellites']
        hasil = handover.pilih_per_wilayah(
            self.ephemeris_data, self.G, {'egress_name': self.egress_gs},
            is_port_alive=lambda sat_num, port: (sat_num, port) not in self.dead_ports,
            caps=self.isl_caps, dish_ok=self.dish_ok)
        nama = lambda s_id: satelit[s_id]['name'] if s_id else None
        self.egress_gs = {w: nama(s) for w, s in hasil['egress_wilayah'].items()}
        paths = {n: d['path'] for n, d in hasil['dish'].items()}

        for n, d in hasil['dish'].items():
            path = d['path']
            sekarang = (nama(path[0]), nama(path[-1])) if path else (None, None)
            if sekarang != self.nama_tiga.get(n):
                self.logger.info(f"🔀 [HANDOVER/DISH{n}] ingress/egress "
                                 f"{self.nama_tiga.get(n)} → {sekarang}")
                self.nama_tiga[n] = sekarang
            if not path:
                self.logger.warning(f"[DISH{n}] Tidak ada rute (no satellite / terputus)")
            elif len(path) == 1:
                self.logger.info(f"[DISH{n}] {path[0]} {nama(path[0])} "
                                 f"(elev {d['elev']:.1f}°) langsung ke ground station")
            else:
                self.logger.info(f"[DISH{n}] lewat ISL: "
                                 f"{' -> '.join(nama(s) for s in path)}")

        seharusnya, bentrok = pop_routing.aturan(paths)
        if bentrok:
            self.logger.warning(f"[FLOW] {len(bentrok)} aturan bentrok, contoh {bentrok[0]}")
        tambah, hapus = self._sinkron_flow(seharusnya)
        if tambah or hapus:
            self.logger.info(f"[FLOW] {tambah} dipasang/diganti, {hapus} dihapus")
        self.force_handover = False

        # Field dua dish di controller_state.json tetap diisi untuk Dish1/Dish2.
        self.path_tiga = {n: p or [] for n, p in paths.items()}
        jalur1, jalur2 = self.path_tiga[1], self.path_tiga[2]
        self.active_ingress = jalur1[0] if jalur1 else None
        self.active_egress = jalur1[-1] if jalur1 else None
        self.active_path = jalur1
        self.active_ingress_ut2 = jalur2[0] if jalur2 else None
        self.active_egress_ut2 = jalur2[-1] if jalur2 else None
        self.active_path_ut2 = jalur2

        if not any(paths.values()):
            mode = "no-satellite"
        elif any(p and len(p) == 1 for p in paths.values()):
            mode = "bent-pipe"
        else:
            mode = "multi-hop"
        self.active_routing_mode = mode
        self.write_state(self.active_ingress, self.active_egress, jalur1,
                         routing_mode=mode)

    @_locked
    def _tick_dua_dish(self):
        """Satu tick mode dua dish: pilih rute, pasang flow, tulis state."""
        (ingress_sat, ingress_name,
         ingress_ut2, ingress_ut2_name,
         egress_sat, egress_name,
         sat_path_ut1, sat_path_ut2) = self.calculate_handover_points()

        all_sat_names = {
            data['name']
            for data in self.ephemeris_data['satellites'].values()
        }

        for attr in ('active_ingress_name', 'active_egress_name',
                     'active_ingress_ut2_name'):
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
            self.force_handover
        )
        self.force_handover = False

        # Reroute ISL: path berubah (atau hilang/pulih) tanpa handover.
        path_changed = self.PATH_REINSTALL and (
            (sat_path_ut1 or []) != self.active_path or
            (sat_path_ut2 or []) != self.active_path_ut2)
        reroute_only = path_changed and not handover_needed

        # Minimal salah satu UT harus punya rute agar ada yang di-install;
        # bila path berubah menjadi kosong, tetap masuk untuk isolasi.
        if ((ut1_has_route or ut2_has_route or path_changed)
                and (handover_needed or path_changed)):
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

            if reroute_only:
                # Hanya jalur ISL yang berganti: tak ada akuisisi beam,
                # jadi tak ada loss transient.
                self.logger.info("🔁 [REROUTE] path ISL berubah — pasang ulang flow")
            else:
                self.logger.info(
                    f"🔀 [HANDOVER/{hw_event_type}] "
                    f"UT1: {self.active_ingress_name}→{ingress_name} | "
                    f"UT2: {self.active_ingress_ut2_name}→{ingress_ut2_name} | "
                    f"EGRESS(shared): {self.active_egress_name}→{egress_name}"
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

            # Egress SHARED: kedua UT pakai egress yang sama.
            # egp1==egp2 di _install_antenna_flows_v2 → hairpin
            # otomatis pakai OFPP_IN_PORT (same-port reflect).
            # ── ARAH 2 (Bagian 1): Guard path — kirim None jika path
            # kosong agar antena UT TIDAK diarahkan ke ingress buntu
            # (mencegah paket bocor ke satelit tak-reachable).
            # Egress per UT = ujung path-nya. Normalnya sama dengan egress
            # shared; beda hanya bila ingress tanpa ISL turun langsung (bent-pipe).
            egress_ut1 = sat_path_ut1[-1] if sat_path_ut1 else egress_sat
            egress_ut2 = sat_path_ut2[-1] if sat_path_ut2 else egress_sat
            self._install_antenna_flows_v2(
                ingress_sat if sat_path_ut1 else None, egress_ut1,
                ingress_ut2 if sat_path_ut2 else None, egress_ut2)

            hub.sleep(0.1)

            # ── STEP 2 — BREAK: hapus HANYA node yang tak lagi dipakai ──
            old_nodes = set(self.active_path) | set(self.active_path_ut2)
            new_nodes = set(sat_path_ut1 or []) | set(sat_path_ut2 or [])
            for node in (old_nodes - new_nodes):
                nid = int(node[1:])
                if nid in self.datapaths:
                    self.logger.info(f"🧹 [CLEANUP] Hapus flow stale dari {node}")
                    self._clear_flows_on_switch(self.datapaths[nid])

            # ── ARAH 2 (Bagian 2): Isolasi UT yang tak punya rute ──
            # Jika sebuah UT kehilangan rute (path kosong), putus total
            # agar paket tidak bocor lewat flow lama / port fisik.
            if not ut1_has_route:
                self._clear_ut_flows(1)
            if not ut2_has_route:
                self._clear_ut_flows(2)

            # ── Update state ─────────────────────────────────────
            self.active_ingress          = ingress_sat
            self.active_egress           = egress_ut1
            self.active_ingress_name     = ingress_name
            self.active_egress_name      = egress_name
            self.active_path             = sat_path_ut1 or []
            self.active_ingress_ut2      = ingress_ut2
            self.active_ingress_ut2_name = ingress_ut2_name
            self.active_egress_ut2       = egress_ut2
            self.active_egress_ut2_name  = egress_name       # SHARED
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

    def _simulation_loop(self):
        """Jantung dari Dynamic Routing dengan Make-Before-Break handover."""
        hub.sleep(5)
        self.logger.info("+++ Starting Reactive Simulation Loop (Make-Before-Break)... +++")

        # ── QF2 FIX: Track timestamp_wita, bukan file mtime ─────
        last_timestamp_wita = None
        # ─────────────────────────────────────────────────────────
        tick = 0

        while True:
            self._write_heartbeat()
            # ── Reset state saat SESI RADAR BARU (find_satellites restart, §15.10) ──
            # Dicek SEBELUM skip-idle agar reset terjadi walau mesh masih stale
            # (find_satellites baru start, mesh belum ditulis). Reset in-memory
            # saja; tick nyata berikutnya memasang ulang flow via make-before-break.
            sess = self._read_session_marker()
            if sess is not None and sess != self._last_session:
                if self._last_session is not None:
                    self.logger.info(f"🔄 [SESSION] Radar restart (id={sess:.3f}) — "
                                     f"reset state routing in-memory")
                    self._reset_routing_state()
                self._last_session = sess
            # ────────────────────────────────────────────────────────────────────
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

            if not self._mesh_cocok_mode():
                hub.sleep(1)
                continue

            self.current_step_index = 0
            # ── QF2 FIX: Simpan timestamp untuk perbandingan berikutnya ──
            last_timestamp_wita = self.ephemeris_data.get('timestamp_wita')
            # ─────────────────────────────────────────────────────────────
            self.update_network_graph()

            if C.TIGA_DISH:
                self._tick_tiga_dish()
                tick += 1
                continue

            self._tick_dua_dish()
            tick += 1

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
            in_port_up  = access_port if i == 0 else C.isl_port(int(sat_path[i-1][1:]))
            out_port_up = 2 if i == n - 1 else C.isl_port(int(sat_path[i+1][1:]))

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
        ut1, gw, ut2 = C.antenna_dpids()

        # ── Antena UT1 ───────────────────────────────────────────
        if ut1 in self.datapaths and ingress_ut1:
            dp = self.datapaths[ut1]; p = dp.ofproto_parser
            up = C.ant_port(int(ingress_ut1[1:]))
            for dst in ('10.0.0.254', '10.0.0.2'):   # UT1→GW, UT1→UT2
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, ipv4_dst=dst), [p.OFPActionOutput(up)])
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, arp_tpa=dst), [p.OFPActionOutput(up)])
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.1'), [p.OFPActionOutput(1)])
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.1'), [p.OFPActionOutput(1)])

        # ── Antena UT2 ───────────────────────────────────────────
        if ut2 in self.datapaths and ingress_ut2:
            dp = self.datapaths[ut2]; p = dp.ofproto_parser
            up = C.ant_port(int(ingress_ut2[1:]))
            for dst in ('10.0.0.254', '10.0.0.1'):   # UT2→GW, UT2→UT1
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, ipv4_dst=dst), [p.OFPActionOutput(up)])
                self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, arp_tpa=dst), [p.OFPActionOutput(up)])
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.2'), [p.OFPActionOutput(1)])
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.2'), [p.OFPActionOutput(1)])

        # ── Antena Gateway (+ Hairpin Cross-Port) ────────────────
        if gw in self.datapaths:
            dp = self.datapaths[gw]; p = dp.ofproto_parser
            ofp = dp.ofproto

            # dst=.254 → host gateway (eth1) — selalu
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0800, ipv4_dst='10.0.0.254'), [p.OFPActionOutput(1)])
            self.add_flow(dp, 20, p.OFPMatch(eth_type=0x0806, arp_tpa='10.0.0.254'), [p.OFPActionOutput(1)])

            # Port gateway menuju masing-masing egress satellite
            egp1 = C.ant_port(int(egress_ut1[1:])) if egress_ut1 else None  # port ke egress UT1
            egp2 = C.ant_port(int(egress_ut2[1:])) if egress_ut2 else None  # port ke egress UT2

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
    
    def _clear_dst_on_all(self, dst_ip):
        """Hapus semua flow (IPv4+ARP) untuk dst_ip tertentu di SEMUA switch.
        Dipakai saat sebuah UT kehilangan rute → paket menuju IP itu
        benar-benar di-drop, tidak bocor lewat flow lama."""
        for dpid, dp in self.datapaths.items():
            ofp = dp.ofproto
            p   = dp.ofproto_parser
            for eth_type, field in ((0x0800, 'ipv4_dst'), (0x0806, 'arp_tpa')):
                match = p.OFPMatch(**{'eth_type': eth_type, field: dst_ip})
                dp.send_msg(p.OFPFlowMod(
                    datapath=dp, command=ofp.OFPFC_DELETE,
                    out_port=ofp.OFPP_ANY, out_group=ofp.OFPG_ANY,
                    match=match))

    def _clear_ut_flows(self, ut_id):
        """Putus TOTAL sebuah UT saat ia tak punya rute.

        ut_id: 1 (UT1) atau 2 (UT2).
        Dua langkah:
          1. Clear semua flow di ANTENA UT (s16=UT1 / s18=UT2) →
             gerbang UT tertutup, paket UT tak bisa masuk jaringan.
          2. Clear flow dst=IP_UT di semua satelit → jaring pengaman
             arah turun (paket menuju UT di-drop, tak bocor via flow lama).
        """
        if ut_id == 1:
            ant_dpid, ut_ip = C.ut1_dpid(), '10.0.0.1'
        else:
            ant_dpid, ut_ip = C.ut2_dpid(), '10.0.0.2'
        # Langkah 1: tutup gerbang antena UT
        if ant_dpid in self.datapaths:
            self._clear_flows_on_switch(self.datapaths[ant_dpid])
        # Langkah 2: hapus flow menuju IP UT di semua satelit
        self._clear_dst_on_all(ut_ip)
        self.logger.info(f"🚫 [ISOLASI UT{ut_id}] Tak ada rute — flow UT{ut_id} dibersihkan total")

    def _run_tc_batch(self, iface_tuples):
        if not iface_tuples:
            return

        if self.TC_MODE == 'batch':
            failures = tc_batch.apply(iface_tuples)
            if failures:
                for iface, msg in failures[:3]:
                    self.logger.warning(f"[TC] Gagal set netem pada {iface}: {msg}")
                self.logger.warning(
                    f"[TC] {len(failures)} interface gagal di-set. "
                    f"Pastikan ryu-manager berjalan dengan sudo.")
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
            elif (transient_type == 'INGRESS'
                  and affected_interface.startswith(f's{C.ut1_dpid()}-eth')):
                dynamic_loss += self.TRANSIENT_LOSS_ADD
            elif transient_type == 'EGRESS' and C.port_of(affected_interface) == C.PORT_GW:
                dynamic_loss += self.TRANSIENT_LOSS_ADD
            elif transient_type == 'RELAY' and C.relay_affected(affected_interface):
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
        """Bangun graph ISL dan terapkan netem. `tc` jalan di luar lock."""
        tc_commands, status = self._build_graph()
        self._run_tc_batch(tc_commands)
        self.logger.info(status)

    @_locked
    def _build_graph(self):
        self.G.clear()

        for s_name in C.sat_ids():
            self.G.add_node(s_name)

        tc_commands = []

        now = time.time()
        is_transient = now < self.handover_transient_until
        hw_type = self.handover_transient_type if is_transient else None

        if is_transient and self.TRANSIENT_LOSS_ADD > 0:
            remaining_ms = (self.handover_transient_until - now) * 1000
            self.logger.info(
                f"⚡ [TRANSIENT] Beam acquisition aktif ({hw_type}), "
                f"sisa {remaining_ms:.0f}ms — loss spike diinjeksi"
            )

        caps = (sat_versions.caps_for(self.ephemeris_data)
                if self.ISL_MODEL == 'version' else None)
        self.isl_caps = caps

        for s_id, data in self.ephemeris_data['satellites'].items():
            trajectory = data['trajectory'][self.current_step_index]
            sat_num    = int(s_id[1:])
            elevation  = trajectory['elevation_deg']

            dist_user     = trajectory['distance_user_km']
            delay_user_ms = (dist_user / self.speed_of_light) * 1000

            iface_uplink = f"s{C.ut1_dpid()}-eth{C.ant_port(sat_num)}"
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

            iface_gw_ant = f"s{C.gw_dpid()}-eth{C.ant_port(sat_num)}"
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

            iface_ut2_ant = f"s{C.ut2_dpid()}-eth{C.ant_port(sat_num)}"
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

            isl_distances    = trajectory['isl_distance_km']
            cap = 3 if caps is None else caps.get(s_id, 3)
            valid_neighbours = {}
            for target_id, distance_km in isl_distances.items():
                if caps is not None and caps.get(target_id, 3) == 0:
                    continue                  # tetangga tanpa terminal laser
                if distance_km <= self.max_isl_distance_km:
                    if ((s_id, target_id) not in self.dead_links and
                            (target_id, s_id) not in self.dead_links):
                        valid_neighbours[target_id] = distance_km

            closest_neighbours = sorted(valid_neighbours.items(), key=lambda item: item[1])[:cap]

            for target_id, distance_km in closest_neighbours:
                # ── FIX ISL 3-LASER CONSTRAINT ───────────────────────
                # Setiap satelit punya TEPAT 3 laser ISL. Graph kini
                # HANYA berisi satelit, jadi degree biasa sudah tepat
                # menghitung jumlah laser ISL yang terpakai.
                if self.G.degree(s_id) >= cap:
                    break
                if self.G.degree(target_id) >= (3 if caps is None else caps.get(target_id, 3)):
                    continue
                # ─────────────────────────────────────────────────────

                delay_isl_ms = (distance_km / self.speed_of_light) * 1000
                self.G.add_edge(s_id, target_id, weight=delay_isl_ms)

                target_num = int(target_id[1:])
                port_num   = C.isl_port(target_num)
                iface_isl  = f"{s_id}-eth{port_num}"

                loss_isl = self._compute_link_loss(
                    0.0, 90.0,
                    is_transient=is_transient, transient_type=hw_type,
                    affected_interface=iface_isl
                )
                tc_commands.append(self.set_interface_metrics(
                    iface_isl, delay_isl_ms, bw_mbps=2000,
                    loss_pct=loss_isl if loss_isl > 0 else None))

        if C.TIGA_DISH:
            tc_commands = (pop_routing.buang_interface_tak_ada(tc_commands)
                           + self._tc_wilayah_penang(is_transient, hw_type))
        return tc_commands, (
            f"Network Graph Updated. Links: {self.G.number_of_edges()} | "
            f"Transient: {'AKTIF ('+hw_type+')' if is_transient else 'OFF'}")

    def _tc_wilayah_penang(self, is_transient, hw_type):
        """Netem link Dish3 dan GS Malaysia (mode tiga dish), sebanding dengan
        link Dish2 dan GS Makassar di update_network_graph."""
        perintah = []
        for s_id, data in self.ephemeris_data['satellites'].items():
            sat_num = int(s_id[1:])
            if C.wilayah(sat_num) != 2:
                continue
            t = data['trajectory'][self.current_step_index]
            elev = t['elevation_ut3_deg']
            delay_dish = t['distance_ut3_km'] / self.speed_of_light * 1000
            delay_gs = t['distance_gw2_km'] / self.speed_of_light * 1000
            for iface, base, delay, bw in (
                    (f"s{C.ut3_dpid()}-eth{C.ant_port(sat_num)}",
                     self.BASE_LOSS_UPLINK, delay_dish, 20),
                    (f"{s_id}-eth{C.PORT_UT3}",
                     self.BASE_LOSS_DOWNLINK, delay_dish, 150),
                    (f"s{C.gw2_dpid()}-eth{C.ant_port(sat_num)}",
                     self.BASE_LOSS_GW, delay_gs, 1000),
                    (f"{s_id}-eth{C.PORT_GW2}",
                     self.BASE_LOSS_GW, delay_gs, 1000)):
                loss = self._compute_link_loss(
                    base, elev, is_transient=is_transient,
                    transient_type=hw_type, affected_interface=iface)
                perintah.append(self.set_interface_metrics(
                    iface, delay, bw_mbps=bw, loss_pct=loss))
        return perintah

    def calculate_handover_points(self):
        """
        v2 — Ingress per-UT (elevasi) + Egress SHARED (jarak GW) + path Dijkstra.

        Berbasis bukti ilmiah arsitektur Starlink:
        - Ingress: tiap UT (phased array) pilih satelit ELEVASI tertinggi
          ≥25°, independen, 1 satelit per waktu.
        - Egress: SHARED untuk UT region sama (home gateway per region),
          dipilih JARAK GW MINIMUM + hysteresis (nearest→nearest-available).
        - Path: Dijkstra MENGHUBUNGKAN ingress→egress di graph satelit.
          Karena ingress (elevasi) ≠ egress (jarak GW), ISL terpakai →
          MULTI-HOP (egress independen WAJIB; egress hasil Dijkstra ke GW
          akan selalu bent-pipe karena triangle inequality).

        Return (8-tuple):
          (ingress_ut1, ingress_ut1_name, ingress_ut2, ingress_ut2_name,
           egress, egress_name, sat_path_ut1, sat_path_ut2)
        """
        # ── LANGKAH 1-3 diekstraksi ke handover.select_handover_points (§13.7).
        # SATU sumber kebenaran dgn harness offline. Perilaku IDENTIK: controller
        # memasok cek port nyata via dead_ports & hysteresis via active_egress_name.
        # Nama satelit diturunkan dari s_id (ephemeris) — modul kembalikan s_id saja.
        result = handover.select_handover_points(
            self.ephemeris_data, self.G,
            {'active_egress_name': self.active_egress_name},
            is_port_alive=lambda sat_num, port: (sat_num, port) not in self.dead_ports,
            caps=self.isl_caps,
            dish_ok=self.dish_ok)

        best_ingress_ut1 = result['ingress_ut1']
        best_ingress_ut2 = result['ingress_ut2']
        best_egress      = result['egress']
        sat_path_ut1     = result['path_ut1']
        sat_path_ut2     = result['path_ut2']
        highest_elev_ut1 = result['ingress_ut1_elev']
        highest_elev_ut2 = result['ingress_ut2_elev']
        shortest_gw_dist = result['egress_gw_km']

        def _sat_name(s_id):
            return self.ephemeris_data['satellites'][s_id]['name'] if s_id else None
        best_ingress_ut1_name = _sat_name(best_ingress_ut1)
        best_ingress_ut2_name = _sat_name(best_ingress_ut2)
        best_egress_name      = _sat_name(best_egress)

        # ── Logging ──────────────────────────────────────────────────
        if best_ingress_ut1:
            self.logger.info(f"[UT1] ingress {best_ingress_ut1} (elev {highest_elev_ut1:.1f}°)")
        if best_ingress_ut2:
            self.logger.info(f"[UT2] ingress {best_ingress_ut2} (elev {highest_elev_ut2:.1f}°)")
        if best_egress:
            self.logger.info(f"[EGRESS shared] {best_egress} (jarak GW {shortest_gw_dist:.1f} km)")
        if sat_path_ut1:
            names1 = [self.ephemeris_data['satellites'][n]['name'] for n in sat_path_ut1]
            mode1 = "BENT-PIPE" if len(sat_path_ut1) == 1 else "MULTI-HOP"
            self.logger.info(f"[UT1] {mode1}: {' -> '.join(names1)}")
        else:
            self.logger.warning("[UT1] Tidak ada rute (no satellite / terputus)")
        if sat_path_ut2:
            names2 = [self.ephemeris_data['satellites'][n]['name'] for n in sat_path_ut2]
            mode2 = "BENT-PIPE" if len(sat_path_ut2) == 1 else "MULTI-HOP"
            self.logger.info(f"[UT2] {mode2}: {' -> '.join(names2)}")
        else:
            self.logger.warning("[UT2] Tidak ada rute (no satellite / terputus)")

        return (best_ingress_ut1, best_ingress_ut1_name,
                best_ingress_ut2, best_ingress_ut2_name,
                best_egress, best_egress_name,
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

    
