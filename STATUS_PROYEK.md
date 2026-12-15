# STATUS PROYEK — Starlink LEO SDN Emulation (Mininet + Ryu)

> **Dokumen orientasi ulang** setelah ±2 bulan vakum.
> Ditulis: **18 September 2026**. Aktivitas kode terakhir: **27 Juli 2026**.
> Branch aktif: `reactive-dynamic-routing-v2__infra/replay` (HEAD `fd90628`, sinkron dengan origin).
> Sumber: CLAUDE.md (§1–§16, terakhir substansial 13 Jul), git log, isi `results/`, `runs/`,
> `traces/`, `logs/`, + **verifikasi ulang langsung hari ini** (ditandai ✅ VERIFIKASI 18 Sep).

---

## RINGKASAN 60 DETIK

Kamu membangun **emulator jaringan satelit LEO Starlink berbasis SDN** (Mininet + Ryu OpenFlow 1.3)
yang memakai **posisi satelit nyata** dari TLE CelesTrak, diamati dari Bulukumba (UT1), Pare-Pare (UT2),
dan Gateway Makassar. Tujuan tesis: **membandingkan algoritma routing/konstruksi topologi ISL**
berdasarkan metrik TCP/UDP (throughput, RTT, loss, CWND) saat handover satelit.

Yang sudah jadi: **environment lengkap + infrastruktur eksperimen ilmiah** — mode record/replay
(geometri satelit jadi *controlled variable*), harness offline deterministik, tooling perbandingan
dua run yang ter-align per-tick, dan serangkaian alat diagnosis mutu environment.

Yang belum: **algoritma ISL belum bisa diganti di emulator** (graph masih hardcoded inline di
controller), akar penyebab no-route belum dituntaskan, dan noise floor baru diukur dari 1 pasang run
pada 1 trace. Artinya: **kamu berhenti tepat di ambang pintu Tahap 3 (perbandingan algoritma)** —
semua perkakas ada, pemblokirnya tinggal 1 pekerjaan rekayasa (wiring graph, "Opsi B").

Posisi terakhir (27 Jul): sedang membuat **visualisasi topologi** untuk keperluan dokumen tesis
(generator file `.mn` untuk MiniEdit) — pekerjaan sampingan, bukan jalur kritis.

---

## §0. CARA CEPAT KEMBALI BEKERJA

### 0.1 Menjalankan stack (4 terminal + web)

```bash
cd ~/Documents/Starlink-Research/mininet-implementation

# T1 — Radar satelit (mode WAJIB eksplisit, fail-fast; tanpa mode → exit 2)
sudo ./env/bin/python3 find_satellites.py --live
#   atau: --live --record traces/<nama>.jsonl --duration 1800
#   atau: --replay traces/<nama>.jsonl --start-tick 0 --num-ticks N --speed 1.0

# T2 — REST API
uvicorn api:app --host 127.0.0.1 --port 8080

# T3 — Topologi Mininet
sudo python3 topo.py

# T4 — Controller SDN (WAJIB lewat watchdog)
source ~/Downloads/ryu-env-39/bin/activate
sudo bash run_controller.sh            # log → logs/controller_<ts>.log

# Web dashboard (HARUS dari dalam web/)
cd web && python3 -m http.server 3000
```

Dua virtualenv terpisah — jangan tertukar:
`./env/` = proyek (skyfield, fastapi, pandas, matplotlib); `~/Downloads/ryu-env-39/` = Ryu (Python 3.9).
`sudo` menghapus PATH virtualenv → semua perintah pakai path absolut ke binary env.

### 0.2 Cek cepat "apakah semuanya masih waras" (tanpa sudo, <10 detik)

```bash
./env/bin/python3 tests/test_golden.py        # modul == referensi beku
./env/bin/python3 tests/test_determinism.py   # harness deterministik
./env/bin/python3 find_satellites.py ; echo $?   # harus 2 (fail-fast)
```

✅ **VERIFIKASI 18 Sep:** `test_golden` **4/4 PASS**, `test_determinism` **1/1 PASS**,
`py_compile` **hijau** untuk semua 15 skrip Python utama. Kode tidak membusuk selama vakum.

### 0.3 Dokumen rujukan

| Dokumen | Isi |
|---|---|
| `CLAUDE.md` (1376 baris) | **Bible proyek** — arsitektur, konstanta, keputusan desain + alasannya, spesifikasi beku §13, larangan. Baca §3, §6, §13 sebelum menyentuh kode. |
| `README.md` | Ringkasan publik repo (untuk orang luar/pembimbing). |
| `TASK_infra_replay.md`, `TASK_compare_intersect.md` | Catatan task lama (gitignored, lokal). |
| **dokumen ini** | Peta status & rencana lanjut. |

⚠ **CLAUDE.md sedikit basi di dua tempat:** (a) §16 menulis "semua di working tree, BELUM di-commit"
— faktanya sudah di-commit (`60c4aaa`, `d763b46`, `fd90628`); (b) tidak memuat pekerjaan 23–27 Juli
(lihat §1.6 di bawah). Isi teknis lainnya masih akurat.

---

## §1. APA SAJA YANG SUDAH KITA LAKUKAN

### 1.1 Peta besar: 7 tahap riset, kita di mana

Arah riset diputuskan 7 Juli 2026 (Gate 0): **opsi hybrid** — pertanyaan utama tesis =
perbandingan algoritma routing; konstruksi topologi ISL diangkat jadi **kontribusi metodologis**
(bab *environment engineering & validation*).

| Tahap | Isi | Status |
|---|---|---|
| **0** | Fondasi emulator (topologi, routing v2, anti-bocor, web) | ✅ SELESAI |
| **1** | Infra record/replay + harness offline (§13/§14) | ✅ SELESAI (kecuali merge & 1 wiring ditunda) |
| **1.5** | Tooling perbandingan A vs B + hardening/diagnosis (§15/§16) | ✅ SELESAI |
| **2** | Diagnosis reachability & order-dependence (kuantitatif) | 🟡 SEBAGIAN (order-sensitivity terukur; akar reachability belum) |
| **3** | Varian algoritma konstruksi ISL (`topo/*`) | ⛔ TERBLOKIR (wiring graph) |
| **4** | Kolom metrik emulator (schema v2) + perbaikan celah isolasi | ⬜ BELUM |
| **5–6** | Varian algoritma routing (`algo/*`) + eksperimen final multi-trace | ⬜ BELUM |

### 1.2 Sistem inti (Tahap 0) — SELESAI

**Empat komponen** yang jalan bersamaan:

```
CelesTrak TLE → find_satellites.py → mesh_ephemeris_dynamic.json
                                          ↓                ↓
                              controller.py (routing)   api.py :8080
                                          ↓                ↓
                              controller_state.json → web (CesiumJS :3000)
```

**Topologi (15 satelit):**
- Node: `user` (UT1 Bulukumba), `user2` (UT2 Pare-Pare), `gateway` (GS Makassar),
  `s1`–`s15` (satelit OVS), `s16`/`s17`/`s18` (antena UT1/GW/UT2).
- **Fisik (topo.py):** FULL-MESH — 153 link (105 ISL + 45 antena + 3 host), selalu up.
- **Logis (controller `self.G`):** tiap satelit maksimal **3 ISL** (3-laser constraint),
  dipilih 3 tetangga terdekat ≤ 2500 km dari ephemeris.
- Kesenjangan fisik-vs-logis inilah yang dulu menyebabkan **kebocoran paket** → sudah ditutup
  (lihat "anti-bocor" di bawah).
- Formula port (KRITIS): satelit `eth1→s16`, `eth2→s17`, `eth3→s18`, `eth4+ → ISL ke sX = X+3`.

**Radar satelit (`find_satellites.py`, 591 baris):**
- Scan ~7.000–10.700 satelit Starlink tiap tick 1 detik; **filter OR** — visible bila elevasi ≥25°
  dari UT1 **atau** UT2 (adil untuk kedua UT).
- 15 slot dengan **sticky assignment** + preemption bermargin 15°; filter altitude 400–700 km
  (buang DTC/deorbit/TLE basi); refresh TLE tiap 2 jam.
- Tulis per satelit: elevasi & jarak ke UT1/UT2/GW, lat/lon/alt, dan `isl_distance_km` (jarak ke
  14 satelit lain) → `mesh_ephemeris_dynamic.json` (atomic write).

**Controller SDN (`controller.py`, 1071 baris) — routing v2:**
- **LANGKAH 1 — Ingress per-UT:** satelit dengan **elevasi tertinggi ≥25°**, independen per UT
  (dasar: phased array memilih sinyal terkuat, 1 satelit per waktu).
- **LANGKAH 2 — Egress SHARED:** satelit dengan **jarak-GW minimum** + **histeresis 15 km**
  (dasar: home-gateway per region, nearest→nearest-available).
- **LANGKAH 3 — Path:** `nx.shortest_path(ingress → egress)` di **graph satelit murni**.
  `ingress == egress` → bent-pipe; gagal → no-route (jujur, tidak dipalsukan).
- **Pelajaran penting yang sudah dibayar mahal:** node GW/UT **TIDAK BOLEH** dimasukkan ke graph —
  triangle inequality membuat Dijkstra selalu memilih bent-pipe, multi-hop tak pernah muncul.
- **Make-before-break handover:** MAKE flow baru (priority 20) → `sleep 0.1` → BREAK flow lama →
  isolasi UT yang tanpa rute.
- **Anti-bocor (JANGAN DIHAPUS):** (1) default-DROP priority 1 di 14 port ISL tiap satelit
  (LLDP tetap lolos → topology discovery aman); (2) `_clear_ut_flows` saat no-route;
  (3) guard path saat memasang antenna flows.
- **TC netem** (delay = jarak/c, bandwidth berjenjang 20/150/1000/2000 Mbit, loss dinamis
  `base × 1/sin(elevasi)` cap 15% + spike transient 6% selama 3 s saat beam acquisition).
- Deteksi kegagalan: LLDP link up/down, heartbeat echo 2 s (timeout 6 s), port status, stale-name.

**API + Web:** FastAPI dua endpoint (TTL 5 s, penanda `state_stale`), dashboard CesiumJS 7 modul JS
(bukan ES modules — berbagi scope global, urutan `<script>` penting) dengan layer toggle, timeline
handover, tooltip live, sparkline delay.

### 1.3 Tahap 1 — infra record/replay (§13/§14) — SELESAI

**Masalah yang dipecahkan:** sistem berjalan pada TLE live + wall clock → dua run tak pernah melihat
geometri konstelasi yang sama → perbandingan algoritma A vs B *confounded*.
**Solusi:** rekam trace ephemeris sekali, replay identik untuk semua algoritma → **trace = controlled variable**.

**Aturan emas (beku):** dua hasil hanya boleh dibandingkan bila `trace_sha256` + `start_tick` +
`num_ticks` IDENTIK. Koordinat waktu = **TICK** (indeks baris trace), bukan jam-menit-detik.

Yang dibangun:
- **Mode CLI 3-cara** di `find_satellites.py`: `--live` / `--live --record` / `--replay`;
  tanpa mode → **exit 2** (fail-fast, tidak ada default diam-diam).
- **Format trace JSONL:** 1 baris = 1 snapshot ephemeris compact. Merekam **produk jadi**
  (slot assignment + jarak ISL sudah beku), bukan raw TLE → determinisme terjaga meski logika
  `find_satellites` berubah kelak. Konsekuensi terdokumentasi: eksperimen yang memvariasikan
  parameter slot-assignment butuh trace level TLE (di luar scope v1).
- **Trace manifest** sidecar `.manifest.json` (sha256, num_ticks, waktu ISO8601+08:00, git commit
  perekam, koordinat ground, konstanta). Tanpa manifest → harness **menolak** trace.
- **`replay_harness.py`** — harness offline murni (tanpa Mininet/controller), menghasilkan
  `runs/<id>/metrics.csv` **29 kolom** (topologi, path, hop, delay, churn edge, handover, no-route)
  + run manifest dengan verifikasi ulang sha256 trace (mismatch → gagal keras).
- **Sumber tunggal algoritma:** `topology.py` (`build_greedy_topology`) & `handover.py`
  (`select_handover_points`) — ekstraksi **verbatim** dari controller. Order-dependence greedy
  **sengaja dipertahankan** (itu subjek diagnosis, bukan target perbaikan).
- **Uji anti-drift:** `tests/reference_impl.py` (salinan BEKU, tak boleh diedit) +
  `tests/test_golden.py` (5 fixture + histeresis) + `tests/test_determinism.py`.

**Keputusan arsitektur penting — "Opsi A" (8 Jul, disetujui):**
Controller di-wire ke modul **hanya di 1 titik** (`calculate_handover_points` → `handover.py`).
`update_network_graph` **tidak diubah**, karena konstruksi graph dan set TC ISL terjalin dalam satu
loop dan **TC ISL asimetris** (empiris: `tc_ifaces ≈ edges`, bukan `2×edges` — TC hanya di-set di sisi
"pemilih"). Mengekstrak graph lalu men-set TC dari `G.edges` akan MENGUBAH TC → melanggar aturan beku.
Konsekuensi: **emulator masih memakai greedy inline** — inilah pemblokir utama sekarang (§2.1).

### 1.4 Tooling eksperimen perbandingan (§15) — SELESAI

Lapisan di atas infra/replay untuk menjawab: "apakah beda metrik A vs B nyata, atau cuma noise?"

- **Isolasi per run-id** (`tests/test_runner.py`): hasil masuk `results/<RUN_ID>/…` (tak saling timpa),
  label run via exec globals.
- **`tick_timeline_<suffix>.csv`**: jembatan epoch-nyata ↔ `timestamp_wita` (ditulis tiap poll 0,5 s).
- **`find_tick.py`**: peta `timestamp_wita → tick` (alat perencanaan segmen replay).
- **`compare_runs.py` (551 baris):** align tiap sampel metrik ke **trace tick**, lalu ambil
  **IRISAN per-unit** (unit = skenario+arah, dihitung independen karena offset tiap skenario beda),
  trim 1 tick di tiap tepi (buang bucket parsial), tulis `{metric}_aligned.csv` (dasar klaim resmi)
  + `{metric}_full_union.csv` (diagnostik) + `manifest.json` schema `compare_v3` (tick range, fase
  sub-detik, coverage %, warning bila <50%).
- **`compare_visualizer.py`:** plot A vs B per unit (sumbu-X = trace tick) + tabel statistik
  (%diff **max-based** terbatas [0,100%], **noise floor per-tick** median/p90, Pearson/Spearman).

**Temuan metodologis besar di fase ini:**
1. **Rate-mismatch live↔replay (9 Jul).** Tick live sebenarnya ~2,3 s (bukan 1 s!) karena
   `time.sleep(1)` polos ditumpuk di atas komputasi Skyfield; replay presisi 1,0 s → **2,27× lebih cepat**
   → dua run menyimpang akumulatif. Diperbaiki: **compensated sleep** + **propagasi SGP4 1×/satelit**
   (`.at()` −50%, wall 2,30 → 0,99 s/tick, byte-identik).
   **Konsekuensi metodologis permanen: perbandingan valid = replay-vs-replay, BUKAN live-vs-replay.**
2. **Resolusi alignment sub-detik (10 Jul).** Alignment terbukti benar, tapi bucket tick di tepi bisa
   parsial → ditambah trim tepi + pencatatan fase + **sinkronisasi start test ke batas tick**
   (`wait_for_tick_boundary`, poll 20 ms, fail-open 3 s).
3. **Auto-reset state controller saat sesi radar baru (10 Jul).** `radar_session.json` ditulis tiap
   radar start; controller mendeteksi token baru → bersihkan pointer `active_*` in-memory +
   `force_handover`. Mencegah histeresis egress run lama mencemari warm-up run baru. Plus:
   `--record` menghapus `slot_assignment_state.json` (eksperimen baru mulai bersih).
4. **Sumber non-determinisme utama teridentifikasi:** netem `loss X%` = drop **acak per-paket**
   (PRNG kernel, tak bisa di-seed) → paket yang jatuh berbeda tiap run meski geometri identik.
   `delay` & `rate` deterministik.
5. **Rezim bufferbloat (11 Jul).** Flag diagnostik `--noise-free` (nol-kan semua loss) menyingkap:
   tanpa loss, TCP kehilangan "rem" dini → antrian netem default 1000 paket terisi → **RTT 21 ms → 800 ms**,
   CWND 34 → 1373 paket, retransmit 4× lipat. Artinya `--noise-free` **bukan ablasi bersih untuk TCP**
   (mengganti rezim, bukan menghapus keacakan saja) — **valid hanya untuk UDP**. Dari sana:
   dekomposisi loss UDP → uplink 1,1% → 0,000% (100% dari loss acak), downlink 1,8% → sisa 1,3%
   (**loss struktural**, dugaan: drop saat pergantian rute — belum dikonfirmasi).

### 1.5 Hardening & diagnosis environment (§16, 12–13 Jul) — SELESAI

- **Relokasi UT1 → Bulukumba** (-5.548, 120.196; ~94 km tenggara GW). Alasan: UT1 lama (Makassar,
  co-located GW) hampir selalu bent-pipe → **kebal terhadap topologi ISL** → membiaskan eksperimen
  perbandingan algoritma. Trade-off yang disetujui: hilang fitur realisme "nearest GS = bent-pipe".
  ⚠ **Semua trace sebelum 12 Jul BASI untuk UT1.**
- **`analyze_order_sensitivity.py`** — mengukur kerapuhan greedy terhadap urutan slot yang arbitrer
  (bandingkan edge-set urutan kanonik s1→s15 vs 50 permutasi acak pada snapshot sama).
  **Hasil: edge-flip median 38,5% (p90 52%)** — sensitivitas TINGGI; tapi `--reachability` menunjukkan
  sebagian besar jinak secara fungsional: Δhop median 0, **no-route flip UT1 5,7% / UT2 10,2%**
  dengan ekor p90 ~50% delay. → 10% pembalikan reachability = **confounder nyata**, sekaligus motivasi
  kuat untuk algoritma yang bebas-urutan.
- **Log controller per-sesi** (`run_controller.sh` + `tee` → `logs/controller_<ts>.log`) — dulu run
  anomali tak bisa didiagnosis karena log hilang.
- **`healthcheck_run.py`** — gerbang mutu pasca-run: bandingkan RTT ping **terukur** vs **prediksi
  propagasi** dari geometri trace, per tick, skenario UDP (TCP dilewati karena bufferbloat).
  Klasifikasi: residual negatif < −3,0 ms = **FORWARDING MISMATCH** (paket lebih cepat daripada yang
  rute izinkan → switch tak mengikuti rute logis); median positif tinggi = LAMBAT; spread tinggi =
  TAK STABIL; + deteksi **test kosong** (iperf3 `error` / 0 interval).
- **Temuan: forwarding mismatch antar-run.** Tiga replay trace sama: runA sehat, runB & runC
  "identik-mencurigakan". Keputusan routing terbukti identik (replay deterministik ✓) tapi RTT tak
  cocok rute (12,4 ms vs prediksi 21,7 ms untuk rute 7-hop). Penyebab: **flow OpenFlow basi di switch**
  (auto-reset §15.10 hanya membersihkan in-memory, bukan flow OVS).
  → **SOP baru: restart controller + topo PENUH tiap run**, bukan hanya `find_satellites`.
- **Temuan + fix: TCP-uplink-kosong.** Test pertama mulai saat rute UT1-Bulukumba masih 6–7 hop;
  ARP di-drop anti-leak sebelum flow konvergen → `No route to host`. Fix: **`prime_connectivity()`**
  di `test_runner.py` (ping 4 pasangan, retry 15×, fail-open) sebelum test pertama.
- **`requirements.txt`** (tracked, versi di-pin) setelah `env/` sempat terhapus — pemulihan 1 perintah.

### 1.6 Sesi terakhir 23–27 Juli — **BELUM tercatat di CLAUDE.md**

Bagian ini direkonstruksi dari artefak di disk hari ini (bukan dari dokumentasi).

**a) 23 Jul — trace produksi pertama pasca-Bulukumba + validasi noise floor baru.**
- Rekam `traces/bismillah.jsonl`: **1.808 tick (~30 menit)**, 11:41:59 → 12:12:07 WITA,
  sha256 `935b85ed…`, koordinat ground **sudah Bulukumba** ✓, perekam commit `60d788a`.
- Dua run replay-vs-replay penuh: `results/20260723-130035_test1` & `…-133001_test2`.
- ✅ **VERIFIKASI 18 Sep:** semua **8 file iperf3 di kedua run lengkap** (180 interval, `error=None`)
  → `prime_connectivity` **berhasil** menutup bug TCP-uplink-kosong (§1.5).
- ✅ Compare `compare_20260723-130035_test1_vs_20260723-133001_test2` menunjukkan **tick_start dan
  tick_end IDENTIK persis** untuk kesembilan unit, `coverage_pct = 100.0`, fase 1,002 s seragam.
  → **Sinkronisasi batas tick + disiplin replay-vs-replay bekerja sempurna.** Ini lompatan besar
  dibanding 9 Jul (dulu hanya 1 dari 9 unit yang beririsan).
- Ini adalah **noise floor resmi terbaru** (lihat angkanya di §5.1) — menggantikan estimasi 12 Jul.

**b) 24 Jul — harness offline dijalankan di trace baru.**
`runs/20260724-152630_greedy_935b85ed` (bismillah, 60 tick) dan `…-152805_greedy_66b23405`
(smoke, 60 tick), keduanya `algo=greedy`, `seed=42`, commit `fd90628`. Sifatnya smoke-test.

**c) 27 Jul — visualisasi topologi untuk dokumen tesis (pekerjaan terakhir).**
- **`make_miniedit_topo.py` (150 baris, BARU, untracked):** generator file `.mn` untuk MiniEdit
  (GUI editor bawaan Mininet). Membaca topologi **langsung dari `StarlinkTopo` di `topo.py`**
  (sumber tunggal, anti-drift), menghitung layout kanvas otomatis (15 satelit di lingkaran, antena
  & host di baris bawah, controller di pojok). Mode `--logical` menampilkan hanya 3-ISL/satelit
  memakai jarak kanvas sebagai proksi visual (mengurangi *hairball* full-mesh 105 ISL).
- **`miniedit_local.py` (155 KB, BARU, untracked):** salinan MiniEdit sistem + **patch Python 3**
  (10 baris diff) — versi asli memakai `globals.get('unicode', str)` lalu meng-encode str→bytes
  (warisan py2) yang merusak `loadTopology`. Tanpa patch ini, File→Open gagal.
- **`starlink.mn` & `starlink_logical.mn` (BARU, untracked):** ✅ VERIFIKASI 18 Sep — kedua file
  **byte-identik**, 3 host + 18 switch + **73 link** (= 45 antena + 3 host + 25 ISL logis).
  Artinya `starlink.mn` sebenarnya berisi versi **logis**, bukan fisik full-mesh (153 link) seperti
  namanya. Kemungkinan tertimpa saat regenerasi (13:04 → 13:15). Perlu regenerasi ulang bila
  gambar topologi fisik dibutuhkan.
- Log `logs/controller_20260727-173517.log`: stack dijalankan lagi (replay sampai ~tick 1739),
  tanpa exception. Catatan kecil: di awal ada 110 kegagalan `[TC] Cannot find device` karena
  controller start **sebelum** `topo.py` — kosmetik, hilang setelah topologi naik.

### 1.7 Status git & artefak

| Hal | Kondisi |
|---|---|
| Branch aktif | `reactive-dynamic-routing-v2__infra/replay` @ `fd90628`, **sudah di-push ke origin** |
| Branch utama | `reactive-dynamic-routing-v2` @ `41c1fff` — **tertinggal 12 commit** (merge Step 8 belum dilakukan) |
| Working tree | bersih untuk file tracked; **7 item untracked**: `make_miniedit_topo.py`, `miniedit_local.py`, `starlink.mn`, `starlink_logical.mn`, `traces/bismillah.manifest.json`, `runs/20260724-152630…/`, `runs/20260724-152805…/` |
| Branch lain | `main`, `research/reactive-dynamic-routing`, `research/tdsp-lookahead` (arsip) |
| Aturan mutlak | **Claude tidak boleh `git commit` / `add` / `push`** — commit selalu dilakukan user (§11 CLAUDE.md) |

Kode: **6.156 baris Python** di 15 skrip utama (controller 1071, visualizer 1180, test_runner 847,
find_satellites 591, compare_runs 551).

---

## §2. MASALAH & KEKURANGAN YANG MASIH ADA

Diurutkan berdasarkan tingkat penghalang. Notasi tier mengikuti §16.9 CLAUDE.md.

### 2.1 ⛔ T0 — PEMBLOKIR: algoritma ISL belum bisa diganti di emulator

**Masalah.** `update_network_graph` di `controller.py` **masih membangun graph greedy secara inline**
(baris ~857 dst.), belum memanggil `topology.build_greedy_topology`.
✅ **VERIFIKASI 18 Sep:** benar — controller hanya `import handover`; tidak ada `import topology`,
dan ada komentar eksplisit di baris 17 bahwa wiring sengaja ditunda.

**Kenapa belum dikerjakan.** Konstruksi graph & set TC ISL terjalin dalam satu loop, dan TC ISL
**asimetris** (hanya di-set di sisi "pemilih") karena bergantung pada urutan seleksi incremental +
state degree-cap — informasi yang **tidak terekam** di `nx.Graph` final. Menset TC dari `G.edges`
akan membuatnya simetris (2× interface) = mengubah perilaku jaringan = melanggar aturan beku §13.8.

**Dampak.** Perbandingan algoritma ISL **berbasis performa TCP/UDP tidak bisa dilakukan sama sekali**.
Yang bisa sekarang hanya: (a) perbandingan ISL **topologis** lewat harness offline, dan
(b) perbandingan routing/handover di emulator (jalur itu sudah di-wire).

**Solusinya ("Opsi B").** `build_greedy_topology` harus mengembalikan graph **beserta metadata urutan
seleksi ISL** (siapa memilih siapa, urutan ke berapa) agar controller bisa mereproduksi TC **persis**
seperti sekarang. Butuh uji regresi: daftar `(interface, delay, bw, loss)` sebelum-sesudah harus identik.

### 2.2 🟡 T1 — CONFOUNDER: akar no-route belum dipahami

**Masalah.** Ingress dipilih **murni elevasi tertinggi**, tanpa cek apakah ia *reachable* ke egress di
graph 3-ISL → sering muncul no-route.

✅ **VERIFIKASI 18 Sep** (harness dijalankan ulang di seluruh 1.808 tick trace `bismillah`):
- `no_route_ut1` = **84/1808 (4,6%)**, `no_route_ut2` = **63/1808 (3,5%)**
- `n_components` median 1 (mean 1,44, maks 5); `n_isolated` mean 0,11 (maks 2); `n_edges` median 20
- distribusi hop UT1: 0-hop **991** (54,8%), 1-hop 394, 2-hop 217, 3+ hop 122 (hingga 9 hop)
- distribusi hop UT2: 0-hop **680** (37,6%), 1-hop 519, 2-hop 270, 3+ hop 276 (hingga 8 hop)
- handover: ingress UT1 67×, ingress UT2 59×, egress 52× dalam 30 menit
- `solve_ms` median 0,08 ms → harness sangat cepat, tak ada isu performa

**Dampak.** Algoritma ISL baru akan mengubah pola no-route → "algoritma lebih baik" bisa tertukar
dengan "artefak konstruksi graph". Selain itu **order-sensitivity 38% (§1.5)** membalik reachability
~10% di UT2 — dua sumber ketidakpastian yang harus dipisahkan sebelum klaim apa pun.

**Catatan tambahan (baru terlihat hari ini):** relokasi Bulukumba **berhasil sebagian** — UT1 kini
multi-hop di 45% tick, tapi masih bent-pipe di **54,8%** tick (UT2: 37,6%). Jadi UT1 masih "lebih
bent-pipe" daripada UT2; asumsi "UT1 kini setara UT2" perlu dinyatakan lebih hati-hati di tesis.

### 2.3 🟡 T1 — Disiplin fresh-stack belum otomatis

Flow OpenFlow **basi** dari run sebelumnya bisa membuat paket menempuh jalur yang bukan rute logis
(**forwarding mismatch**, §1.5). Auto-reset session marker hanya membersihkan state in-memory
controller, **bukan** flow di OVS. Saat ini pencegahannya = **disiplin manual** (restart controller+topo
tiap run) + `healthcheck_run.py` sebagai gerbang pasca-run. Belum ada otomatisasi/checklist yang
memaksa; satu kelalaian = satu run beracun yang mungkin lolos ke perbandingan.

### 2.4 📊 T2 — Statistik belum memenuhi syarat sendiri

Aturan beku §13.0 menuntut **minimal 3 trace berbeda jam**, laporkan median + sebaran.
Kenyataan: noise floor terbaru berasal dari **1 pasang run pada 1 trace** (23 Jul, `bismillah`).
Selain itu noise floor kemungkinan **berbeda per algoritma** (jumlah handover beda → transient-loss beda),
jadi tidak boleh diasumsikan universal. `analyze_order_sensitivity.py` juga masih memakai trace lama
(`env_test`, yang **sudah tidak ada** di `traces/`) → perlu di-run ulang di trace Bulukumba.

### 2.5 🔬 T4 — Realisme & grounding yang belum ada dasar ilmiahnya

| Item | Status |
|---|---|
| **Model loss** (`BASE_LOSS_UPLINK 0,20` / `DOWNLINK 0,08` / `GW 0,005` / `TRANSIENT_LOSS_ADD 6,0` / bentuk `1/sin(el)`) | ⚠ **tebakan rekayasa, belum di-grounding**. Kandidat rujukan: ITU-R P.618 (rain-fade Ku-band), studi pengukuran loss Starlink, model transient beam-handover. |
| **Bufferbloat / antrian tak berlimit** | netem di-set tanpa `limit` → default kernel 1000 paket. Dorman di mode normal (RTT 13–21 ms masih plausibel LEO), tapi bila algoritma baru menggeser profil loss, perilaku antrian bisa berubah. **Redesign ditolak sebagai scope creep** — cukup dicatat sebagai limitasi. |
| **`max_isl_distance_km = 2500`** | preseden Mollakhani (arXiv 2511.15861) ada, tapi literatur tak seragam (5000 km, 7000 km). Sumber kanonik untuk grounding final: Chaudhry & Yanikomeroglu 2021 (tugas baca). |
| **Kerangka 15 satelit** | proximity-based, bukan konstelasi +Grid nyata. Harus dinyatakan eksplisit sebagai batasan pemodelan. |
| **Loss struktural UDP downlink ~1,3%** | terdeteksi, dugaan drop saat pergantian rute — **belum dikonfirmasi kuantitatif**. |

### 2.6 🐛 Celah kode & kekurangan teknis yang diketahui

1. **Celah isolasi `_clear_ut_flows` per-tick (§6).** Dipanggil **di dalam** blok `if handover_needed`.
   Bila UT kehilangan rute **tanpa perubahan nama ingress** (path jadi kosong karena topologi ISL
   bergeser), isolasi tidak terpanggil tick itu → potensi bocor saat no-route.
   Sudah divalidasi aman untuk kasus umum, tapi ini **area rapuh**. Perbaikan: evaluasi isolasi tiap
   tick di luar blok handover. Dijadwalkan Tahap 4, **belum dikerjakan**.
2. **`--noise-free` menyesatkan untuk TCP.** Kode masih ada (belum ada instruksi menghapus), valid
   hanya sebagai diagnostik UDP. Risiko: dipakai salah di kemudian hari.
3. **Gambar image1–image4 tidak ada** di kedua run 23 Jul (`results/*/images/` hanya berisi
   image5–image12). ✅ VERIFIKASI 18 Sep. Artinya plot **Throughput Downlink/Uplink & Latency
   Uplink/Downlink Skenario A** tidak tergenerasi — perlu dicek apakah `tests/visualizer.py` gagal
   di empat fungsi itu atau sengaja dilewati.
4. **`starlink.mn` berisi topologi logis, bukan fisik** (identik dengan `starlink_logical.mn`).
5. **`tests/test_runner.py` & `tests/visualizer.py` belum diverifikasi ulang end-to-end** sejak
   migrasi 15 satelit (walau run 23 Jul memberi sinyal kuat bahwa jalur utamanya sehat).
6. **`pytest` belum terpasang** di `env/` — test dirancang dual-mode, sekarang jalan standalone saja.
7. **Trace lama basi untuk UT1** (semua rekaman sebelum 12 Jul memakai UT1 Makassar). Hanya
   `bismillah.jsonl` yang sah untuk analisis UT1; `smoke.jsonl` (8 Jul) hanya untuk uji fungsional.

### 2.7 🧹 Housekeeping

- **Step 8 (merge) belum dilakukan** — 12 commit tertahan di feature branch. Semua infra, tooling,
  hardening, dan relokasi UT1 **belum ada di `reactive-dynamic-routing-v2`**. Padahal semua branch
  varian Tahap 3 (`topo/*`) dan Tahap 6 (`algo/*`) direncanakan **dibuat dari branch utama** —
  jadi merge adalah prasyarat struktural, bukan sekadar kerapian.
- **7 item untracked** belum di-commit (§1.7) — termasuk 2 skrip baru yang layak masuk repo dan
  1 manifest trace yang seharusnya di-commit demi reproducibility (`.gitignore` sudah mengecualikannya).
- **CLAUDE.md belum diperbarui** untuk pekerjaan 23–27 Jul + status commit §16.

---

## §3. APA YANG SEDANG KITA LAKUKAN SAAT INI

**Jawaban jujur: proyek dalam keadaan *paused*, bukan sedang di tengah pekerjaan yang setengah jadi.**
Tidak ada file tracked yang termodifikasi; semua tes hijau; tidak ada perubahan setengah jalan di
kode inti. Yang tertinggal adalah **artefak sesi terakhir yang belum dirapikan**, bukan pekerjaan
yang terputus di tengah.

**Posisi terakhir (27 Juli) — dua utas:**

**Utas A (jalur kritis, tertahan).** Setelah trace `bismillah` direkam dan noise floor baru
divalidasi (100% coverage di 9 unit — hasil terbaik sejauh ini), langkah logis berikutnya adalah
**Tahap 3: perbandingan algoritma ISL**. Utas ini berhenti karena pemblokir §2.1 (wiring graph).
Tidak ada baris kode yang ditulis ke arah itu.

**Utas B (sampingan, terakhir disentuh).** Membuat **visualisasi topologi untuk dokumen tesis**:
`make_miniedit_topo.py` + `miniedit_local.py` (patch py3) + dua file `.mn`. Utas ini fungsional dan
pada dasarnya selesai — tinggal (a) regenerasi `starlink.mn` sebagai versi fisik supaya namanya
sesuai isinya, (b) ekspor gambarnya, (c) commit.

**Yang perlu diputuskan sekarang** (sebelum menulis kode apa pun):
1. Merge Step 8 dulu, atau lanjut di feature branch?
2. Jalur MVP mana yang dikejar duluan — **harness offline** (bisa mulai hari ini) atau
   **emulator** (harus menuntaskan Opsi B dulu)?

---

## §4. APA YANG AKAN KITA LAKUKAN SELANJUTNYA

Disusun berurutan; tiap langkah punya **Definition of Done (DoD)** agar tidak kabur.

### Langkah 0 — Pemanasan & housekeeping (±1 jam, tanpa risiko)

1. Jalankan cek cepat §0.2 (sudah hijau hari ini, ulangi sebelum mulai).
2. Rapikan 7 item untracked: commit `make_miniedit_topo.py`, `miniedit_local.py`,
   `traces/bismillah.manifest.json`; pertimbangkan `.mn` di-gitignore atau di-commit sebagai artefak dokumen.
3. Regenerasi `starlink.mn` mode fisik supaya nama & isi konsisten:
   `./env/bin/python3 make_miniedit_topo.py --out starlink.mn` (tanpa `--logical`).
4. Perbarui `CLAUDE.md`: tambahkan §17 untuk pekerjaan 23–27 Jul, koreksi status commit §16.
5. **Step 8 — merge ke branch utama** (prasyarat Tahap 3):
   ```bash
   git checkout reactive-dynamic-routing-v2
   git pull                                  # saat online
   git merge --no-ff reactive-dynamic-routing-v2__infra/replay
   ./env/bin/python3 tests/test_golden.py && ./env/bin/python3 tests/test_determinism.py
   # smoke-live 2 menit di branch utama, lalu: git push origin reactive-dynamic-routing-v2
   ```
   **DoD:** branch utama berisi 12 commit, tes hijau di sana, smoke 2 menit tanpa regresi.
   *(Commit & merge dilakukan USER — Claude tidak menjalankan perintah git tulis.)*

### Langkah 1 — MVP tercepat: perbandingan ISL **topologis** lewat harness offline

Tidak terblokir oleh wiring, deterministik, dan sudah cukup untuk satu bab tesis
("environment engineering & validation" + perbandingan struktural).

1. **Re-run diagnosis di trace Bulukumba** (menggantikan hasil `env_test` yang tracenya sudah hilang):
   ```bash
   ./env/bin/python3 analyze_order_sensitivity.py --trace traces/bismillah.jsonl --reachability
   ./env/bin/python3 replay_harness.py --trace traces/bismillah.jsonl --num-ticks 1808 \
       --algo greedy --seed 42 --out runs/
   ```
   **DoD:** angka order-sensitivity & reachability versi Bulukumba terdokumentasi, menggantikan
   angka 12 Jul (38,5% / 5,7% / 10,2%).
2. **Tuntaskan diagnosis akar no-route (Tahap 2).** Pisahkan tiga penyebab per tick no-route:
   (a) geometri memang tak memungkinkan (tak ada tetangga ≤2500 km),
   (b) artefak order-dependence greedy (permutasi lain memberi rute),
   (c) degree-cap 3 yang mengorbankan konektivitas.
   **DoD:** tabel distribusi penyebab untuk 1.808 tick + kesimpulan tertulis.
3. **Implementasikan kandidat algoritma ISL di harness** (branch `topo/*` dari branch utama):
   `sticky-greedy`, `mcf-repair`, `local-search`, `matching`, `ilp-oracle`.
   Antarmuka sudah ada: `--algo <nama>` di `replay_harness.py`.
   **DoD per algoritma:** golden test tetap hijau untuk `greedy`; metrics.csv terisi;
   deterministik (uji ulang `test_determinism` dengan algo tsb).
4. **Bandingkan secara topologis** pada ≥3 trace: n_edges, n_components, n_isolated, no-route rate,
   distribusi hop, path delay, churn edge (edges_added/removed), solve_ms.
   **DoD:** tabel median + sebaran, tiap klaim menyebut `trace_sha256` + window.

### Langkah 2 — Buka pemblokir: wiring graph "Opsi B" (prasyarat jalur emulator)

1. Perluas `build_greedy_topology` agar mengembalikan **metadata urutan seleksi ISL**
   (pasangan `(pemilih, terpilih, urutan)`), bukan hanya `nx.Graph`.
2. Ubah `update_network_graph` agar memakai modul untuk graph, dan membangun perintah TC dari
   metadata itu — **bukan** dari `G.edges`.
3. **Uji regresi wajib:** rekam daftar `(interface, delay, bw, loss)` yang dikirim ke `_run_tc_batch`
   sebelum & sesudah perubahan pada ≥5 snapshot fixture → harus **identik byte-per-byte**.
   Tambahkan sebagai test permanen (mis. `tests/test_tc_parity.py`).
4. Smoke emulator: replay 2 menit, ping UT1↔GW & UT1↔UT2 → no-route = 100% loss (jujur),
   route ada = 0% loss (anti-bocor tidak berubah).
   **DoD:** TC identik + tes hijau + smoke bersih → §13.7 point-1 akhirnya lunas, dan Tahap 3
   versi emulator terbuka.

### Langkah 3 — Perbandingan berbasis performa di emulator (Tahap 3/6)

Prasyarat: Langkah 2 selesai + disiplin berikut dipatuhi tiap run.

**SOP run (wajib, hasil pelajaran §1.5):**
1. Restart **penuh** controller + topo (bukan hanya radar) untuk tiap run → hindari flow basi.
2. Replay-vs-replay, `--speed 1.0`, `--start-tick` sama, warm-up 15 tick sebelum test.
3. Setelah run: `./env/bin/python3 healthcheck_run.py --run <id> --trace traces/<t>.jsonl`
   → tolak run ber-verdict FORWARDING-MISMATCH / LAMBAT / test-kosong.
4. Bandingkan: `compare_runs.py` → `compare_visualizer.py`; periksa `coverage_pct` di manifest.
5. **Klaim hanya sah bila selisih > noise floor** (§5.1), diukur dari ≥3 replikasi per algoritma.

### Langkah 4 — Pengetatan ilmiah & penulisan

1. **Grounding model loss** (§2.5) — atau, bila tidak sempat, bingkai jujur di tesis:
   *"perbandingan relatif di bawah model loss sintetis yang tetap dan identik untuk semua algoritma"*
   (defensible selama dinyatakan eksplisit).
2. **Replikasi ≥3 trace** berbeda jam (§13.0) → laporkan median + sebaran, per algoritma.
3. **Perbaiki celah `_clear_ut_flows`** (Tahap 4) + tambahkan kolom metrik emulator schema v2
   (`tc_apply_ms`, `flow_mods`, `stale_forced`, `dead_links_n`).
4. **Metodologi validasi komprehensif ("Bagian 9")** — masih dijanjikan, belum dibuat.
5. Tuntaskan gambar: image1–image4 yang hilang, ekspor topologi dari MiniEdit,
   plot perbandingan final.

### Prioritas yang saya sarankan

**Langkah 0 → Langkah 1 (MVP harness)** lebih dulu. Alasannya: memberi hasil riset yang bisa ditulis
**tanpa menyentuh jalur berisiko**, deterministik (tanpa noise TCP), dan sekaligus menuntaskan
diagnosis Tahap 2 yang jadi prasyarat interpretasi hasil emulator nanti. Wiring Opsi B (Langkah 2)
adalah pekerjaan rekayasa dengan risiko regresi tertinggi di proyek ini — kerjakan setelah ada hasil
di tangan, bukan sebelumnya.

---

## §5. LAMPIRAN — ANGKA KUNCI

### 5.1 Noise floor RESMI (23 Jul, trace `bismillah`, replay-vs-replay, algoritma sama)

Dihitung ulang hari ini dari `results/compare_20260723-130035_test1_vs_20260723-133001_test2/aligned/`.
`%diff` = max-based pada rata-rata; `floor med/p90` = sebaran %diff **per-tick**; `r` = Pearson.
**Beda antar-algoritma nanti hanya boleh diklaim nyata bila melampaui angka-angka ini.**

| Metrik | Unit | n | mean A | mean B | %diff | floor med | floor p90 | r |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Throughput | udp_uplink | 178 | 15,00 | 15,00 | **0,0** | 0,0 | 0,1 | −0,03 |
| Throughput | udp_downlink | 178 | 100,00 | 100,00 | **0,0** | 0,0 | 0,0 | 0,12 |
| Throughput | udp_u2u c2s / s2c | 178 | 15,00 | 15,00 | **0,0** | 0,0 | 0,1 | ≈0 |
| Throughput | tcp_uplink | 178 | 16,76 | 16,82 | 0,4 | 5,6 | 50,0 | 0,75 |
| Throughput | tcp_u2u (2 arah) | 178 | ~11,9 | ~11,9 | 2,0–2,1 | ~16,7 | 46,7–66,7 | 0,80–0,89 |
| Throughput | **tcp_downlink** | 178 | 122,05 | 102,64 | **15,9** | 12,2 | 89,5 | 0,61 |
| RTT | udp_uplink / downlink | ~162 | 7,28 / 7,49 | 7,30 / 7,57 | **0,2 / 0,9** | 0,2–1,2 | 0,6–4,0 | **0,97–0,99** |
| RTT | udp_u2u_bidir | 166 | 17,62 | 17,59 | **0,2** | 0,8 | 3,1 | **1,00** |
| RTT | tcp_uplink | 178 | 20,50 | 20,59 | 0,4 | 19,0 | 47,5 | 0,48 |
| RTT | tcp_u2u (2 arah) | 166–178 | ~18,4 | ~19,2 | 1,6–6,0 | 4,5–5,6 | 26–28 | ~0,50 |
| RTT | **tcp_downlink** | 178 | 13,28 | 11,13 | **16,2** | 18,2 | 47,9 | 0,29 |
| CWND | tcp_uplink | 177 | 34,00 | 34,37 | 1,1 | 30,9 | 66,7 | 0,55 |
| CWND | tcp_u2u (2 arah) | 177 | ~21,5 | ~22,7 | 1,1–9,2 | 29–33 | 54–69 | 0,61–0,75 |
| CWND | **tcp_downlink** | 176 | 152,34 | 108,43 | **28,8** | 31,3 | 76,7 | 0,20 |
| Loss | udp_uplink / downlink | 178 | 1,56 / 0,89 | 1,54 / 0,95 | 0,8 / 5,7 | 27–35 | 58–85 | 0,01–0,99 |
| Loss | udp_u2u c2s / s2c | 179 | 3,42 / 2,47 | 3,42 / 2,44 | 0,1 / 1,3 | 25–33 | 68–75 | 0,54–0,99 |
| Loss (retx-share) | tcp_* | 178 | 1,06–6,62 | 2,51–7,68 | 2,7–**57,9** | 44–69 | 92–100 | 0,37–0,73 |

**Cara membaca:**
- **UDP = tulang punggung klaim.** Throughput %diff 0,0%, RTT %diff ≤0,9% dengan r 0,97–1,00 →
  geometri benar-benar *controlled variable*, replay presisi.
- **TCP = berisik secara fundamental.** `tcp_downlink` paling parah (%diff 16–29%, r 0,20–0,61).
  Ini **bukan bug** — congestion control chaotic-sensitive + kernel scheduling + drop acak netem.
  Penanganannya statistik (agregat, replikasi N run), bukan eliminasi.
- **Loss per-tick floor tinggi (25–100%)** karena nilainya kecil & jarang → pembagi kecil membuat
  persentase meledak. Gunakan agregat, jangan per-tick.

### 5.2 Karakter trace `bismillah` (harness penuh 1.808 tick) — ✅ diukur 18 Sep

| Besaran | Nilai |
|---|---|
| Durasi / tick | 30 menit / 1.808 tick @1 s |
| n_edges ISL | median 20 (mean 19,84; rentang 17–22) |
| n_components | median 1 (mean 1,44; maks 5) |
| n_isolated | mean 0,11 (maks 2) |
| no-route UT1 / UT2 | 4,6% / 3,5% |
| bent-pipe (0 hop) UT1 / UT2 | 54,8% / 37,6% |
| hop maksimum UT1 / UT2 | 9 / 8 |
| handover ingress UT1 / UT2 / egress | 67 / 59 / 52 |
| churn edge | mean 0,77 edge ditambah per tick (maks 8) |
| solve_ms | median 0,08 ms |

### 5.3 Konstanta penting (jangan diubah tanpa alasan tertulis)

```
min_elevation_deg     = 25      # single-hop access constraint
max_isl_distance_km   = 2500    # preseden Mollakhani (grounding final: Chaudhry & Yanikomeroglu 2021)
degree cap ISL        = 3       # 3-laser constraint
EGRESS_HYSTERESIS_KM  = 15.0
PREEMPTION_MARGIN_DEG = 15.0
MIN/MAX_ALTITUDE_KM   = 400/700
TLE_REFRESH_SEC       = 7200
BASE_LOSS_UPLINK/DOWNLINK/GW = 0.20 / 0.08 / 0.005 %   ⚠ belum di-grounding
TRANSIENT_LOSS_ADD / DURATION = 6.0 % / 3.0 s          ⚠ belum di-grounding
Bandwidth: uplink 20 / downlink 150 / GW 1000 / ISL 2000 Mbit
```

Koordinat ground: UT1 Bulukumba (−5,548 / 120,196) · UT2 Pare-Pare (−4,013778 / 119,622667) ·
GW Makassar (−5,172707 / 119,433159).

### 5.4 Aturan kerja yang mengikat (dari CLAUDE.md)

1. **Claude tidak boleh `git commit` / `git add` / `git push`** — selesaikan di working tree, tunjukkan
   diff, commit diserahkan ke user.
2. **Spesifikasi §13 FROZEN** — bila implementasi menemukan konflik: **berhenti dan lapor**, jangan improvisasi.
3. **Jangan mengubah semantik** greedy, ingress, egress, histeresis, model loss, TC, make-before-break,
   anti-bocor tanpa persetujuan eksplisit.
4. **Order-dependence greedy sengaja dipertahankan** — itu objek penelitian, bukan bug yang harus ditambal.
5. **Validasi tiap langkah** (py_compile + ping test + cek web) sebelum lanjut; minta dasar ilmiah
   (paper/sitasi) untuk keputusan desain; nyatakan trade-off secara jujur; jangan melebihi scope.
6. **Web bukan ES modules** — jangan diubah ke import/export tanpa permintaan eksplisit.

---

*Dokumen ini menggantikan kebutuhan membaca ulang seluruh CLAUDE.md untuk orientasi.
Untuk detail implementasi (nomor baris, format CSV 29 kolom, skema manifest), CLAUDE.md tetap rujukan utama.*
