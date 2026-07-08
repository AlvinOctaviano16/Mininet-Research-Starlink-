# TASK: Implementasi fitur infra/replay (Tahap 1 alur riset)

> Untuk Claude Code. SUMBER KEBENARAN SPESIFIKASI = CLAUDE.md §13 (FROZEN).
> File ini hanya urutan eksekusi + kriteria lulus. Jika ada konflik antara
> file ini dan CLAUDE.md §13, yang menang §13 — dan LAPORKAN konfliknya.
> Gaya kerja wajib: CLAUDE.md §12 (diff sebelum/sesudah per langkah, tunggu
> validasi user, jangan lanjut jika test merah).

## Tujuan (1 kalimat)

Membuat mode record/replay pada find_satellites.py + harness offline dengan
CSV logger deterministik, supaya semua algoritma topologi/routing berikutnya
diuji pada trace ephemeris yang identik (controlled variable).

## Scope

MASUK: find_satellites.py (CLI mode), file baru topology.py, handover.py,
replay_harness.py, tests/ (reference_impl, fixtures, golden, determinism),
controller.py (HANYA 2 titik wrapper — lihat Step 4), direktori traces/ runs/.

KELUAR (JANGAN DISENTUH): web/, api.py, topo.py, run_controller.sh,
tests/test_runner.py, tests/visualizer.py, semantik algoritma apa pun,
celah _clear_ut_flows (Tahap 4). Larangan lengkap: CLAUDE.md §13.8.

## Langkah eksekusi (URUT, satu commit logis per langkah)

### Step 0 — Persiapan
- Catatan konvensi (CLAUDE.md §11): infra/replay adalah FITUR PELENGKAP,
  bukan varian eksperimen (varian = mekanisme simulasi / algoritma /
  topologi berbeda). Target akhir fitur ini = branch utama
  `reactive-dynamic-routing-v2`. Branch di bawah hanya SAFETY NET sementara
  agar branch utama tidak tercemar jika implementasi gagal di tengah;
  di-merge kembali di Step 8.
- `git checkout reactive-dynamic-routing-v2 && git pull`
- `git checkout -b reactive-dynamic-routing-v2__infra/replay`
- Buat direktori `traces/` dan `runs/` + `.gitkeep`. Tambah `runs/*/` dan
  `traces/*.jsonl` ke .gitignore (artefak besar; manifest boleh di-commit).
- LULUS JIKA: `git branch --show-current` ==
  `reactive-dynamic-routing-v2__infra/replay`.

### Step 1 — CLI find_satellites.py (§13.4)
- argparse: `--live`, `--record PATH` (hanya valid bersama --live),
  `--duration N` (opsional), `--replay PATH`, `--start-tick N` (default 0),
  `--num-ticks M` (opsional), `--speed X` (default 1.0).
- Tanpa mode → print usage ke stderr, exit code 2.
- Mode live: JANGAN ubah satu pun semantik logika yang ada.
- Hook record: tepat setelah `os.replace(tmp_filename, json_filename)`
  (baris ~261): append `json.dumps(ephemeris_db) + "\n"` ke file record
  (mode append, flush per baris).
- Trace manifest ditulis di try/finally saat perekaman berhenti — field
  persis §13.3 (sha256 file, num_ticks, recorded_start/end ISO8601+08:00,
  git commit via subprocess `git rev-parse HEAD`, konstanta).
- Mode replay: fungsi terpisah `run_replay(...)`. TANPA import/panggilan
  Skyfield, TANPA download TLE, TANPA logika slot, TANPA tulis
  slot_assignment_state.json. Per tick: parse baris → tulis compact ke
  mesh_ephemeris_dynamic.json via pola tmp+os.replace yang SAMA → sleep(1/speed).
  Verifikasi manifest ada + sha256 cocok SEBELUM mulai; mismatch → exit keras.
- LULUS JIKA:
  a. `./env/bin/python3 find_satellites.py` → exit code 2 + usage.
  b. `--live` selama 30 detik: mesh_ephemeris_dynamic.json ter-update ~1 Hz,
     struktur JSON identik dengan sebelum perubahan (bandingkan keys).
  c. `--live --record traces/smoke.jsonl --duration 60` → tepat 60 baris
     (`wc -l`), manifest ada, `sha256sum traces/smoke.jsonl` == field sha256.
  d. `--replay traces/smoke.jsonl --start-tick 10 --num-ticks 20` →
     mesh file berganti 20 kali; isi tiap injeksi == parse baris terkait.

### Step 2 — Fixtures
- Dari traces/smoke.jsonl (Step 1c), salin 5 baris yang tersebar (mis. tick
  0, 15, 30, 45, 59) menjadi `tests/fixtures/snapshot_00.json` … `_04.json`
  (di-pretty-print boleh, isi identik).
- LULUS JIKA: 5 file valid `json.load`, masing-masing punya key
  `timestamp_wita`, `satellites`, dan tiap satelit punya `isl_distance_km`.

### Step 3 — Salinan beku (SEBELUM ekstraksi — urutan ini penting)
- Buat `tests/reference_impl.py`: salin VERBATIM (a) blok konstruksi graph
  dari `controller.update_network_graph` (hanya bagian nx.Graph, tanpa TC),
  (b) blok LANGKAH 1-3 dari `calculate_handover_points`, dibungkus fungsi
  standalone dengan signature sama seperti yang akan dibuat di Step 4.
  Referensi self.* diganti parameter. JANGAN mengubah logika sedikit pun.
- Tandai file dengan header "FROZEN — jangan pernah edit".
- LULUS JIKA: `python3 -m py_compile tests/reference_impl.py`.

### Step 4 — Ekstraksi modul + wrapper controller (§13.7)
- `topology.py::build_greedy_topology(snapshot, dead_links=frozenset())`
  → nx.Graph. Semantik VERBATIM: urutan iterasi dict, sorted 3-NN,
  ≤2500 km, degree-cap break/continue, skip dead_links, weight = jarak/c ms.
  DILARANG memperbaiki order-dependence / menambah hysteresis.
- `handover.py::select_handover_points(snapshot, G, state, is_port_alive=None)`
  → dict {ingress_ut1, ingress_ut1_elev, ingress_ut2, ingress_ut2_elev,
  egress, egress_gw_km, path_ut1, path_ut2}. `state` dict berisi
  `active_egress_name` (hysteresis §6 LANGKAH 2). `is_port_alive=None`
  → anggap semua hidup (mode offline).
- controller.py: `update_network_graph` pakai `topology.build_greedy_topology`
  untuk membangun self.G (bagian TC TIDAK berubah); `calculate_handover_points`
  pakai `handover.select_handover_points` dengan is_port_alive dari datapaths
  nyata, lalu mapping ke return 8-tuple lama TANPA perubahan perilaku.
- `tests/test_golden.py`: untuk 5 fixture × (graph: edge set + weight sama;
  keputusan: seluruh field sama) — bandingkan modul baru vs reference_impl.
  Untuk handover, uji juga 2 tick berurutan (state hysteresis terbawa).
- LULUS JIKA: pytest golden hijau; `py_compile` controller.py hijau;
  smoke live: jalankan stack lengkap (§2) 2 menit — controller log normal,
  ping UT1→GW berperilaku sama seperti sebelum perubahan.

### Step 5 — replay_harness.py + CSV + run manifest (§13.5, §13.6)
- CLI: `--trace PATH --start-tick N --num-ticks M --algo greedy --seed S
  --out runs/`. Verifikasi manifest+sha256 trace (mismatch → exit keras).
- Loop stateful: state hysteresis + nilai tick sebelumnya (untuk kolom
  handover_* dan edges_added/removed). Tick pertama window: handover=0,
  edges_added/removed=0.
- Tulis metrics.csv PERSIS 29 kolom §13.6 (urutan & nama header persis) +
  run manifest lengkap (csv_sha256 diisi di akhir).
- LULUS JIKA:
  a. Jalan pada traces/smoke.jsonl penuh → runs/<id>/metrics.csv 60 baris
     data + header; header == daftar §13.6.
  b. Spot-check manual 3 tick: nilai n_edges/ingress/egress masuk akal
     dibanding log live.
- `tests/test_determinism.py`: jalankan harness 2× (trace fixture kecil,
  seed sama) → kedua CSV identik setelah kolom solve_ms dibuang.
- LULUS JIKA: pytest determinism hijau.

### Step 6 — Validasi end-to-end replay in-emulator
- Jalankan topo.py + run_controller.sh + `find_satellites.py --replay
  traces/smoke.jsonl --speed 1.0`. Controller HARUS memproses tick beruntun
  (log "Mendeteksi Perubahan Posisi Satelit") tanpa error, ping berperilaku
  konsisten dengan isi trace.
- LULUS JIKA: 60 tick replay habis tanpa exception controller; tidak ada
  perilaku anti-bocor yang berubah (ping bocor = FAIL).

### Step 7 — Commit & dokumentasi
- Commit per konvensi §11 (feat(infra): …). Update angka baris file di
  CLAUDE.md §4 jika berubah signifikan. JANGAN mengubah isi §13.

### Step 8 — Merge kembali ke branch utama (WAJIB, hanya setelah persetujuan
### eksplisit user)
- Prasyarat: SEMUA item Definition of Done di bawah hijau + user menyatakan
  setuju secara eksplisit.
- `git checkout reactive-dynamic-routing-v2`
- `git merge --no-ff reactive-dynamic-routing-v2__infra/replay`
  (--no-ff agar jejak fitur tetap terlihat di history)
- Jalankan ulang DI BRANCH UTAMA: pytest penuh + smoke live 2 menit (§2).
- Push branch utama. Feature branch boleh dihapus setelahnya
  (`git branch -d reactive-dynamic-routing-v2__infra/replay`) atau disimpan
  sebagai arsip — keputusan user.
- Alasan step ini: semua branch varian Tahap 3 (`topo/*`) dan Tahap 6
  (`algo/*`) dibuat DARI `reactive-dynamic-routing-v2` — infra harus sudah
  ada di sana, bukan tertinggal di branch samping.
- LULUS JIKA: `reactive-dynamic-routing-v2` memuat semua file baru §13.7,
  pytest hijau di branch utama, `git log --oneline -3` menunjukkan merge
  commit.

## Definition of Done (checklist final)

- [ ] Semua LULUS JIKA di atas terpenuhi, pytest seluruhnya hijau
- [ ] `find_satellites.py` tanpa argumen → exit 2
- [ ] Mode --live regresi-nol (struktur JSON & perilaku identik)
- [ ] Trace + manifest + verifikasi sha256 bekerja dua arah (record & load)
- [ ] Harness deterministik (test resmi hijau)
- [ ] Controller berubah HANYA di 2 titik wrapper; diff controller.py
      ditunjukkan ke user sebelum commit
- [ ] Tidak ada file di daftar KELUAR yang tersentuh (`git diff --stat` bersih)
- [ ] Step 8 selesai: fitur ter-merge --no-ff ke `reactive-dynamic-routing-v2`,
      pytest hijau di branch utama

## PROMPT SIAP-PASTE UNTUK CLAUDE CODE

```
Baca CLAUDE.md sepenuhnya, khususnya §13 (spesifikasi FROZEN) dan §12 (gaya
kerja). Lalu baca TASK_infra_replay.md dan kerjakan Step 0 sampai Step 8
BERURUTAN. Aturan main: (1) satu step = satu unit kerja — tunjukkan diff
sebelum/sesudah dan hasil "LULUS JIKA" step itu, lalu BERHENTI menunggu
validasi saya sebelum step berikutnya; (2) jangan menyentuh apa pun di
daftar KELUAR/larangan §13.8; (3) jangan "memperbaiki" atau "merapikan"
kode di luar scope — termasuk bug order-dependence greedy yang memang
sengaja dipertahankan; (4) jika spesifikasi §13 konflik dengan realitas
kode, BERHENTI dan laporkan, jangan improvisasi. Mulai dari Step 0.
```
