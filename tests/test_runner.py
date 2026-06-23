"""
/home/octaviano16/Documents/Starlink-Research/mininet-implementation/tests/test_runner.py
Starlink SDN — Baseline Test Runner
====================================
Dijalankan dari Mininet CLI setelah topo.py + controller.py + find_satellites.py aktif:

    mininet> py exec(open('tests/test_runner.py').read(), {**globals(), 'net': net})

MENGAPA PERINTAH ITU BENTUKNYA BEGITU:
  - globals()      : Diperlukan agar konstanta (RESULTS_TCP, GW_IP, dll.) masuk ke
                     global scope dan bisa diakses oleh semua fungsi di dalam file ini.
                     Tanpa ini → NameError: name 'RESULTS_TCP' is not defined.
  - 'net': net     : Mininet CLI menyimpan objek `net` sebagai local variable lewat
                     getLocals(), bukan di globals(). Jadi perlu diteruskan secara
                     eksplisit agar terlihat oleh kode di dalam exec.
                     Tanpa ini → NameError: name 'net' is not defined.
Pastikan controller sudah online (controller_state.json terbarui) sebelum menjalankan ini.

Output:
    results/tcp/   — tcp_uplink.json, tcp_downlink.json, ping_*.log, cwnd_*.log, handover_*.csv
    results/udp/   — udp_uplink.json, udp_downlink.json, ping_*.log, handover_*.csv
"""

import os
import sys
import json
import time
import threading
import subprocess
from datetime import datetime

# ══ Konfigurasi ═══════════════════════════════════════════════════════════════

DURATION      = 180       # detik per arah per protokol
UDP_BITRATE_UP   = '15M'       # target bitrate UDP (simulasi HD video call)
UDP_BITRATE_DOWN = '100M'  # 67% kapasitas downlink (150Mbps)
PING_INTERVAL = '0.2'      # interval ping dalam detik (resolusi per 200ms)
CWND_INTERVAL = 1.0        # interval polling ss -tin dalam detik
HW_INTERVAL   = 0.5        # interval polling controller_state.json

USER_IP = '10.0.0.1'
GW_IP   = '10.0.0.254'

# FIX #4: Path absolut iperf3 agar ditemukan di dalam Mininet namespace.
# PATH di namespace tidak selalu sama dengan PATH di terminal host.
# Jalankan `which iperf3` di terminal sebelum test untuk memverifikasi.
import shutil as _shutil
IPERF3_BIN = _shutil.which('iperf3') or '/usr/bin/iperf3'

# Path relatif dari root MININET-IMPLEMENTATION/ (working dir Mininet)
CTRL_STATE  = 'controller_state.json'
RESULTS_TCP = 'results/tcp'
RESULTS_UDP = 'results/udp'

# ══ Setup ═════════════════════════════════════════════════════════════════════

def setup_directories():
    """Buat folder hasil jika belum ada."""
    for d in [RESULTS_TCP, RESULTS_UDP]:
        os.makedirs(d, exist_ok=True)
    print(f'[SETUP] Direktori hasil siap: {RESULTS_TCP}/, {RESULTS_UDP}/')


def wait_for_controller(timeout=30):
    """
    Verifikasi controller online sebelum test dimulai.
    Controller dianggap online jika controller_state.json ada dan
    diperbarui dalam 5 detik terakhir.
    """
    print(f'[SETUP] Memverifikasi controller online (timeout={timeout}s)...')
    for i in range(timeout):
        try:
            with open(CTRL_STATE, 'r') as f:
                data = json.load(f)
            age = time.time() - data.get('timestamp', 0)
            if age < 5 and data.get('ingress'):
                print(f'[SETUP] ✅ Controller online.')
                print(f'         Ingress : {data.get("ingress")}')
                print(f'         Egress  : {data.get("egress")}')
                print(f'         Path    : {" → ".join(data.get("active_route", []))}')
                print(f'[SETUP] Menunggu TC netem settle (3 detik)...')
                time.sleep(3)
                return True
        except Exception:
            pass
        time.sleep(1)
        sys.stdout.write(f'\r[SETUP] Menunggu controller... ({i+1}/{timeout}s)')
        sys.stdout.flush()
    print(f'\n[ERROR] Controller tidak online setelah {timeout} detik.')
    return False


def cleanup(user, gateway):
    """Bersihkan proses iperf3/ping yang mungkin masih berjalan dari sesi sebelumnya."""
    print('[SETUP] Membersihkan proses lama...')
    for node in [user, gateway]:
        node.cmd('pkill -9 -f iperf3 2>/dev/null')
        node.cmd('pkill -9 -f ping 2>/dev/null')
    time.sleep(1)

# ══ Thread: Handover Watcher ══════════════════════════════════════════════════

def handover_watcher(output_csv, stop_event, shared_t_start=None):
    # ── QTR4 FIX: Inisialisasi state SEBELUM loop ───────────────
    # MASALAH: prev_ingress/egress/path dimulai dari None, lalu
    # iterasi pertama di-skip via "if prev_ingress is not None".
    # Handover yang terjadi di window 0-500ms awal hilang selamanya.
    #
    # SOLUSI: Baca controller_state.json SEBELUM loop untuk mengisi
    # prev_ingress/egress/path dengan kondisi awal. Iterasi pertama
    # di loop sudah bisa langsung mendeteksi perubahan.
    prev_ingress = None
    prev_egress  = None
    prev_path    = None

    try:
        with open(CTRL_STATE, 'r') as jf:
            init_data = json.load(jf)
        prev_ingress = init_data.get('ingress', '')
        prev_egress  = init_data.get('egress', '')
        prev_path    = '|'.join(init_data.get('active_route', []))
        print(f'[WATCHER] State awal: ingress={prev_ingress}, '
              f'egress={prev_egress}, path={prev_path}')
    except Exception:
        print(f'[WATCHER] Tidak bisa baca state awal — '
              f'mulai dari kosong (iterasi pertama tetap di-skip)')
    # ─────────────────────────────────────────────────────────────

    t_start = shared_t_start if shared_t_start else time.time()

    with open(output_csv, 'w', buffering=1) as f:
        f.write('timestamp_unix,timestamp_human,elapsed_s,'
                'prev_ingress,new_ingress,prev_egress,new_egress,'
                'prev_path,active_path,hop_count\n')

        while not stop_event.is_set():
            try:
                with open(CTRL_STATE, 'r') as jf:
                    data = json.load(jf)

                cur_ingress = data.get('ingress', '')
                cur_egress  = data.get('egress',  '')
                cur_route   = data.get('active_route', [])
                cur_path    = '|'.join(cur_route)
                hop_count   = len(cur_route)   # 1=direct, 2=single-ISL, 3+=relay
                ts_unix     = time.time()
                ts_human    = datetime.fromtimestamp(ts_unix).strftime('%H:%M:%S.%f')[:-3]
                elapsed     = round(ts_unix - t_start, 3)

                # FIX relay: deteksi perubahan di SELURUH path, bukan hanya ingress/egress.
                # Ini menangkap kasus relay satellite berganti tanpa ingress/egress berubah,
                # contoh: s1→s5→s9 berubah ke s1→s3→s9 (ingress=egress=sama, relay beda).
                path_changed = (
                    cur_ingress != prev_ingress or
                    cur_egress  != prev_egress  or
                    cur_path    != prev_path        # ← deteksi relay change
                )

                if path_changed:
                    if prev_ingress is not None:   # lewati iterasi pertama (inisialisasi)
                        # Tentukan tipe handover untuk label di terminal
                        if cur_ingress != prev_ingress and cur_egress != prev_egress:
                            hw_type = 'FULL'
                        elif cur_ingress != prev_ingress:
                            hw_type = 'INGRESS'
                        elif cur_egress != prev_egress:
                            hw_type = 'EGRESS'
                        else:
                            hw_type = 'RELAY'   # hanya relay tengah yang berubah

                        f.write(f'{ts_unix:.3f},{ts_human},{elapsed},'
                                f'{prev_ingress},{cur_ingress},'
                                f'{prev_egress},{cur_egress},'
                                f'{prev_path},{cur_path},{hop_count}\n')
                        print(f'\n[HANDOVER/{hw_type}] {ts_human} (+{elapsed}s): '
                              f'{prev_ingress}→{cur_ingress} | {prev_egress}→{cur_egress} '
                              f'| path: {cur_path} ({hop_count} hop)')

                    prev_ingress = cur_ingress
                    prev_egress  = cur_egress
                    prev_path    = cur_path

            except Exception:
                pass   # file mungkin sedang ditulis secara atomik

            stop_event.wait(HW_INTERVAL)

    print(f'[WATCHER] Selesai → {output_csv}')

# ══ Thread: CWND Monitor (khusus TCP) ════════════════════════════════════════

def cwnd_monitor(client_node, target_ip, output_log, stop_event):
    """
    Jalankan `ss -tin dst <target_ip>` di namespace client setiap CWND_INTERVAL detik.
    Parse nilai cwnd, rtt, dan bytes_in_flight untuk analisis TCP behavior.

    FIX #2: Parameter target_ip menggantikan hardcode GW_IP.
    - Uplink   : client=user,    target_ip=GW_IP   → filter ke 10.0.0.254
    - Downlink : client=gateway, target_ip=USER_IP → filter ke 10.0.0.1
    Tanpa fix ini, downlink CWND selalu N/A karena ss tidak menemukan socket yang cocok.

    Menggunakan node.popen() (bukan node.cmd()) agar thread-safe —
    tidak menggunakan pipe stdin/stdout node yang sama dengan iperf3.

    Format CSV:
        timestamp_unix, elapsed_s, cwnd_pkts, rtt_ms, rtt_var_ms, bytes_in_flight
    """
    t_start = time.time()

    with open(output_log, 'w', buffering=1) as f:
        f.write('timestamp_unix,elapsed_s,cwnd_pkts,rtt_ms,rtt_var_ms,bytes_in_flight\n')

        while not stop_event.is_set():
            ts_unix = time.time()
            elapsed = round(ts_unix - t_start, 3)

            cwnd = rtt = rtt_var = bytes_flight = 'N/A'

            try:
                # FIX #2: gunakan target_ip (parameter), bukan GW_IP (hardcode)
                proc = client_node.popen(
                    ['ss', '-tin', 'dst', target_ip],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL
                )
                out, _ = proc.communicate(timeout=2)
                lines  = out.decode('utf-8', errors='ignore').split('\n')

                for line in lines:
                    if 'cwnd' not in line:
                        continue
                    for token in line.split():
                        if token.startswith('cwnd:'):
                            cwnd = token.split(':')[1].rstrip(',')
                        elif token.startswith('rtt:'):
                            parts = token.split(':')[1].split('/')
                            rtt     = parts[0]
                            rtt_var = parts[1] if len(parts) > 1 else 'N/A'
                        elif token.startswith('bytes_in_flight:'):
                            bytes_flight = token.split(':')[1].rstrip(',')

            except Exception:
                pass

            f.write(f'{ts_unix:.3f},{elapsed},{cwnd},{rtt},{rtt_var},{bytes_flight}\n')
            stop_event.wait(CWND_INTERVAL)

    print(f'[CWND]    Selesai → {output_log}')

# ══ Thread: Ping Kontinyu ════════════════════════════════════════════════════

def run_ping(pinger_node, target_ip, output_log, stop_event, shared_t_start=None):
    """
    Ping berkelanjutan dengan interval PING_INTERVAL detik.
    Flag -D: sertakan Unix timestamp di setiap baris (wajib untuk visualisasi).
    Menggunakan popen agar bisa diterminasi bersih via stop_event.
    """
    with open(output_log, 'w') as log_f:
        proc = pinger_node.popen(
            ['ping', '-i', PING_INTERVAL, '-D', target_ip],
            stdout=log_f,
            stderr=subprocess.DEVNULL
        )
        stop_event.wait()    # tunggu sinyal berhenti dari orchestrator
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f'[PING]    Selesai → {output_log}')

# ══ iperf3 Runner ════════════════════════════════════════════════════════════

def run_iperf3(client_node, server_ip, protocol, output_json,
               duration, bitrate=None, label=''):
    """
    Jalankan satu sesi iperf3 (TCP atau UDP).
    Blocking selama `duration` detik — ini adalah "clock" dari test.

    Returns True jika output JSON valid, False jika ada error.
    """
    udp_flag     = '-u' if protocol == 'UDP' else ''
    bitrate_flag = f'-b {bitrate}' if bitrate else ''

    # FIX #3: stderr dipisahkan ke file .err, tidak dicampur ke JSON dengan 2>&1.
    #          Jika iperf3 gagal connect, pesan error tidak merusak struktur JSON.
    # FIX #4: Gunakan IPERF3_BIN (path absolut) bukan 'iperf3' bare.
    err_file = output_json + '.err'
    server_output_flag = '--get-server-output' if protocol == 'UDP' else ''

    cmd = (
        f'{IPERF3_BIN} -c {server_ip} -t {duration} -i 1 -J '
        f'{udp_flag} {bitrate_flag} {server_output_flag} '
        f'> {output_json} 2>{err_file}'
    )

    print(f'[{protocol:3s}] {label}: iperf3 client berjalan ({duration}s)...')
    proc = client_node.popen(cmd, shell=True)
    proc.wait()   # BLOCKING — semua thread monitor berjalan paralel selama ini

    # Validasi output
    try:
        with open(output_json, 'r') as f:
            data = json.load(f)
        if 'error' in data:
            print(f'[ERROR] iperf3 melaporkan error: {data["error"]}')
            return False
        intervals = len(data.get('intervals', []))
        print(f'[{protocol:3s}] {label}: selesai ({intervals} interval). → {output_json}')
        return True
    except Exception as e:
        # FIX #3: Tampilkan isi .err untuk membantu debug
        print(f'[ERROR] Output iperf3 tidak valid ({output_json}): {e}')
        try:
            with open(err_file, 'r') as ef:
                err_content = ef.read().strip()
            if err_content:
                print(f'[ERROR] stderr iperf3: {err_content}')
        except Exception:
            pass
        return False

# ══ Satu Arah Test (direction-agnostic) ══════════════════════════════════════

def run_one_direction(client, server, server_ip, client_ip,
                      protocol, label, results_dir,
                      duration, bitrate=None, enable_cwnd=False):
    """
    Jalankan satu arah test (uplink atau downlink) untuk protokol tertentu.
    Urutan:
        1. Start iperf3 server di `server` node
        2. Start semua thread monitor
        3. Jalankan iperf3 client (blocking = clock)
        4. Set stop_event → semua thread berhenti
        5. Join semua thread
        6. Kill iperf3 server

    QTR2 — THREAD SAFETY:
    Semua thread monitor (run_ping, cwnd_monitor) menggunakan node.popen()
    yang thread-safe karena membuat subprocess terpisah via mnexec.

    JANGAN gunakan node.cmd() di dalam thread — node.cmd() menggunakan
    shared stdin/stdout pipe yang TIDAK thread-safe. Pelanggaran akan
    menyebabkan output corrupt atau deadlock tanpa error yang jelas.

    node.cmd() hanya boleh dipanggil SEBELUM thread.start() atau
    SETELAH thread.join() selesai (setup/teardown phase).
    """
    suffix = label.lower()

    # 1. Bersihkan dan start server
    server.cmd(f'pkill -9 -f {IPERF3_BIN} 2>/dev/null; sleep 0.3')

    # ── QTR1 FIX: Retry loop untuk iperf3 server ────────────────
    # MASALAH: iperf3 -s -1 (single connection) langsung mati setelah
    # melayani satu koneksi. Jika client gagal connect di percobaan
    # pertama (server belum siap), server sudah mati dan tidak ada
    # mekanisme retry. time.sleep(1.5) sebagai satu-satunya buffer.
    #
    # SOLUSI: Start server, lalu verifikasi ia benar-benar listening
    # sebelum lanjut ke client. Retry sampai 3 kali jika gagal.
    server_json = f'{results_dir}/{protocol.lower()}_{suffix}_server.json'
    server_ready = False
    for attempt in range(3):
        server.cmd(f'{IPERF3_BIN} -s -1 -J > {server_json} 2>/dev/null &')
        time.sleep(1.5)
        # Cek apakah iperf3 server benar-benar jalan
        check = server.cmd(f'pgrep -f "{IPERF3_BIN} -s"').strip()
        if check:
            server_ready = True
            break
        print(f'[WARN] iperf3 server belum siap, retry... ({attempt+1}/3)')
        server.cmd(f'pkill -9 -f {IPERF3_BIN} 2>/dev/null; sleep 0.5')

    if not server_ready:
        print(f'[ERROR] iperf3 server gagal start setelah 3 percobaan')
    # ─────────────────────────────────────────────────────────────

    # 2. Siapkan thread monitor
    stop_event = threading.Event()

    # ── QV2 FIX: Shared timestamp untuk semua thread ─────────────
    # MASALAH: Setiap thread menghitung t_start sendiri-sendiri.
    # Ping mulai ~100ms sebelum iperf3. Di grafik 180 detik,
    # handover marker dan latency spike bisa misalign.
    #
    # SOLUSI: Satu t_start yang di-share ke semua thread.
    # Semua elapsed_s dihitung dari titik yang sama.
    shared_t_start = time.time()
    print(f'[DEBUG] shared_t_start = {shared_t_start:.6f}')
    # ── QV2 FIX: Simpan t_start ke file agar visualizer bisa baca ──
    with open(f'{results_dir}/t_start_{suffix}.txt', 'w') as f:
        f.write(f'{shared_t_start:.6f}\n')
    # ────────────────────────────────────────────────────────────────

    threads = [
        threading.Thread(
            target=run_ping,
            args=(client, server_ip, f'{results_dir}/ping_{suffix}.log',
                  stop_event, shared_t_start),
            name=f'ping-{suffix}',
            daemon=True
        ),
        threading.Thread(
            target=handover_watcher,
            args=(f'{results_dir}/handover_{suffix}.csv',
                  stop_event, shared_t_start),
            name=f'watcher-{suffix}',
            daemon=True
        ),
    ]

    if enable_cwnd:
        threads.append(threading.Thread(
            target=cwnd_monitor,
            # FIX #2: Teruskan server_ip sebagai target_ip (bukan hardcode GW_IP).
            # Uplink: client=user, target_ip=GW_IP → benar.
            # Downlink: client=gateway, target_ip=USER_IP → sekarang benar.
            args=(client, server_ip, f'{results_dir}/cwnd_{suffix}.log', stop_event),
            name=f'cwnd-{suffix}',
            daemon=True
        ))

    for t in threads:
        t.start()

    # 3. Jalankan iperf3 client — blocking selama `duration` detik
    run_iperf3(
        client_node=client,
        server_ip=server_ip,
        protocol=protocol,
        output_json=f'{results_dir}/{protocol.lower()}_{suffix}.json',
        duration=duration,
        bitrate=bitrate,
        label=label
    )

    # 4 & 5. Stop semua monitor dan tunggu selesai
    stop_event.set()
    for t in threads:
        t.join(timeout=10)

    # 6. Pastikan server bersih
    server.cmd('pkill -9 -f iperf3 2>/dev/null')
    time.sleep(2)

# ══ Skenario TCP ══════════════════════════════════════════════════════════════

def run_tcp_scenario(user, gateway):
    print('\n' + '═'*62)
    print('  SKENARIO 1 — TCP BASELINE  (Simulasi File Transfer)')
    print(f'  Durasi: {DURATION}s × 2 arah = {DURATION*2}s total')
    print('═'*62)

    # Uplink: user → gateway
    print(f'\n[TCP] ── UPLINK (user → gateway) ──')
    run_one_direction(
        client=user, server=gateway,
        server_ip=GW_IP, client_ip=USER_IP,
        protocol='TCP', label='uplink',
        results_dir=RESULTS_TCP,
        duration=DURATION,
        enable_cwnd=True    # CWND hanya untuk TCP
    )

    # Jeda antar arah
    print('[TCP] Jeda 5 detik sebelum downlink test...')
    time.sleep(5)

    # Downlink: gateway → user
    print(f'\n[TCP] ── DOWNLINK (gateway → user) ──')
    run_one_direction(
        client=gateway, server=user,
        server_ip=USER_IP, client_ip=GW_IP,
        protocol='TCP', label='downlink',
        results_dir=RESULTS_TCP,
        duration=DURATION,
        enable_cwnd=True
    )

    print('\n[TCP] ✅ Skenario TCP selesai.\n')

# ══ Skenario UDP ══════════════════════════════════════════════════════════════

def run_udp_scenario(user, gateway):
    print('\n' + '═'*62)
    print(f'  SKENARIO 2 — UDP BASELINE')
    print(f'  Uplink: {UDP_BITRATE_UP}bps | Downlink: {UDP_BITRATE_DOWN}bps')
    print(f'  Durasi: {DURATION}s × 2 arah = {DURATION*2}s total')
    print('═'*62)

    # Uplink: user → gateway
    print(f'\n[UDP] ── UPLINK (user → gateway) ──')
    run_one_direction(
        client=user, server=gateway,
        server_ip=GW_IP, client_ip=USER_IP,
        protocol='UDP', label='uplink',
        results_dir=RESULTS_UDP,
        duration=DURATION,
        bitrate=UDP_BITRATE_UP,
        enable_cwnd=False
    )

    print('[UDP] Jeda 5 detik sebelum downlink test...')
    time.sleep(5)

    # Downlink: gateway → user
    print(f'\n[UDP] ── DOWNLINK (gateway → user) ──')
    run_one_direction(
        client=gateway, server=user,
        server_ip=USER_IP, client_ip=GW_IP,
        protocol='UDP', label='downlink',
        results_dir=RESULTS_UDP,
        duration=DURATION,
        bitrate=UDP_BITRATE_DOWN,
        enable_cwnd=False
    )

    print('\n[UDP] ✅ Skenario UDP selesai.\n')

# ══ Entry Point (dijalankan via exec() dari Mininet CLI) ══════════════════════

print('\n' + '═'*62)
print('  STARLINK SDN — BASELINE TEST RUNNER')
print(f'  TCP + UDP | {DURATION}s per arah | UDP UP: {UDP_BITRATE_UP}bps | DOWN: {UDP_BITRATE_DOWN}bps')
print('═'*62 + '\n')

setup_directories()
print(f'[SETUP] iperf3 binary : {IPERF3_BIN}')

if not wait_for_controller(timeout=30):
    print('[ABORT] Test dibatalkan. Jalankan controller.py dan pastikan')
    print('        controller_state.json diperbarui sebelum mencoba lagi.')
else:
    # Guard: pastikan `net` tersedia di scope ini.
    # `net` tidak otomatis ada di globals() Mininet CLI — ia hidup di locals (getLocals()).
    # Perintah yang benar meneruskannya secara eksplisit:
    #   SALAH : py exec(open('tests/test_runner.py').read(), globals())
    #   BENAR : py exec(open('tests/test_runner.py').read(), {**globals(), 'net': net})
    try:
        _net_ref = net  # noqa: F821
    except NameError:
        print('[ABORT] Variabel `net` tidak ditemukan di scope exec.')
        print('        Gunakan perintah yang benar (perhatikan {**globals(), net: net}):')
        print("        py exec(open('tests/test_runner.py').read(), {**globals(), 'net': net})")
        raise SystemExit(1)

    _user    = _net_ref.get('user')
    _gateway = _net_ref.get('gateway')

    cleanup(_user, _gateway)

    _t_total_start = time.time()

    run_tcp_scenario(_user, _gateway)

    print('[INFO] Jeda 10 detik sebelum skenario UDP...')
    time.sleep(10)

    run_udp_scenario(_user, _gateway)

    _elapsed = round(time.time() - _t_total_start)
    print('\n' + '═'*62)
    print('  ✅ SEMUA TEST SELESAI')
    print(f'  Total waktu: {_elapsed}s (~{_elapsed//60}m{_elapsed%60}s)')
    print(f'  Hasil TCP : {RESULTS_TCP}/')
    print(f'  Hasil UDP : {RESULTS_UDP}/')
    print('  Langkah selanjutnya:')
    print('    python3 tests/visualizer.py')
    print('═'*62 + '\n')