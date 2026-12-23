#!/bin/bash
# run_controller.sh — Watchdog untuk Ryu controller
# Jalankan ini sebagai pengganti menjalankan ryu-manager langsung.
#
# MASALAH (QT3):
#   failMode='secure' + hard_timeout=0 membuat controller menjadi
#   single point of failure. Jika crash, semua switch drop semua
#   paket dan test 180 detik gagal total.
#
# SOLUSI:
#   Script ini memantau proses ryu-manager dan restart otomatis
#   jika crash. Delay 2 detik antar restart agar tidak spam.
#   Batas maksimum 5 restart berturut-turut untuk mencegah
#   infinite loop jika ada bug fatal.
#
# PENGGUNAAN:
#   sudo bash run_controller.sh
#
# DIAGNOSTIK NOISE FLOOR (§15.11) — nol-kan loss acak (netem):
#   sudo NOISE_FREE=1 bash run_controller.sh      (bila sudoers izinkan env)
#   sudo bash run_controller.sh --noise-free       (selalu jalan; fallback)
#
# PENERAPAN NETEM (sim/satellite-versions): satu proses `tc -batch` per tick
#   (default tetap cara lama, satu proses `tc` per interface):
#   sudo bash run_controller.sh --tc-batch         (boleh digabung: --noise-free --tc-batch)
#
# LOG PER-SESI (env-1, 12 Jul): seluruh output controller direkam ke
#   logs/controller_<timestamp>.log (sekaligus tampil di terminal via tee).
#   Motivasi: run anomali (mis. run-B RTT drift) tak bisa didiagnosis bila log
#   hilang. Semua restart dalam satu sesi menumpuk di satu file.

RYU_BIN="${RYU_BIN:-/home/octaviano16/Downloads/ryu-env-39/bin/ryu-manager}"
OSKEN_PYTHON="${OSKEN_PYTHON:-env-osken/bin/python}"    # hanya untuk --osken
CONTROLLER="controller.py"
MAX_RESTARTS=5
RESTART_DELAY=2

# Flag --noise-free → export NOISE_FREE=1 agar diwarisi ryu-manager (child).
# sudo menghapus env, jadi jalur arg ini fallback yang selalu bekerja.
for arg in "$@"; do
    if [ "$arg" = "--noise-free" ]; then
        export NOISE_FREE=1
        echo "[WATCHDOG] ⚠ NOISE_FREE=1 aktif — controller akan nol-kan loss acak (§15.11, diagnostik)."
    fi
done

# Flag --tc-batch → TC_MODE=batch (controller.py membaca env ini).
for arg in "$@"; do
    if [ "$arg" = "--tc-batch" ]; then
        export TC_MODE=batch
        echo "[WATCHDOG] TC_MODE=batch aktif — netem diterapkan lewat satu proses tc -batch per tick."
    fi
done

# Flag --uniform-isl → ISL_MODEL=uniform (3 ISL untuk semua, perilaku lama).
for arg in "$@"; do
    if [ "$arg" = "--uniform-isl" ]; then
        export ISL_MODEL=uniform
        echo "[WATCHDOG] ISL_MODEL=uniform — versi satelit diabaikan."
    fi
done

# Flag --no-path-reinstall → perilaku lama (flow hanya dipasang saat handover).
for arg in "$@"; do
    if [ "$arg" = "--no-path-reinstall" ]; then
        export PATH_REINSTALL=0
        echo "[WATCHDOG] PATH_REINSTALL=0 — flow tidak dipasang ulang saat path berubah."
    fi
done

# Flag --no-handover-loss → tanpa loss 6% saat handover geometri (dipakai
# bersama jadwal15.py yang menyuntik gangguan slot 15 detik).
for arg in "$@"; do
    if [ "$arg" = "--no-handover-loss" ]; then
        export HANDOVER_LOSS=0
        echo "[WATCHDOG] HANDOVER_LOSS=0 — loss transient handover dimatikan."
    fi
done

# Flag --dish=NAMA (kedua dish), --dish1=, --dish2=, --dish-az=, --dish-tilt=
# → batas bidang pandang untuk pemilihan ingress (dish.py). Default: off.
# Nama: off, v4, mini, actuated, hp.
for arg in "$@"; do
    case "$arg" in
        --dish=*)      export DISH="${arg#*=}" ;;
        --dish1=*)     export DISH1="${arg#*=}" ;;
        --dish2=*)     export DISH2="${arg#*=}" ;;
        --dish-az=*)   export DISH_AZIMUTH="${arg#*=}" ;;
        --dish-tilt=*) export DISH_TILT="${arg#*=}" ;;
    esac
done

# Flag --tiga-dish → TIGA_DISH=1 (Gowa, Pare-Pare, Penang; 80 slot satelit).
# Harus sama dengan topo.py, find_satellites.py, dan jadwal15.py.
# --dish3=, --dish3-az=, --dish3-tilt= hanya untuk dish di Penang.
for arg in "$@"; do
    case "$arg" in
        --tiga-dish)    export TIGA_DISH=1 ;;
        --dish3=*)      export DISH3="${arg#*=}" ;;
        --dish3-az=*)   export DISH3_AZIMUTH="${arg#*=}" ;;
        --dish3-tilt=*) export DISH3_TILT="${arg#*=}" ;;
    esac
done

# Flag --osken → jalankan di OS-Ken (requirements-osken.txt), bukan Ryu.
# Jangan campur hasil Ryu dan OS-Ken dalam satu perbandingan eksperimen.
FRAMEWORK=ryu
RUN_CMD=("$RYU_BIN" --observe-links "$CONTROLLER")
for arg in "$@"; do
    if [ "$arg" = "--osken" ]; then
        FRAMEWORK=os-ken
        RUN_CMD=("$OSKEN_PYTHON" run_osken.py --observe-links)
        echo "[WATCHDOG] Framework controller: OS-Ken."
    fi
done

# Log per-sesi: satu file untuk seluruh sesi (semua restart append ke sini).
mkdir -p logs
LOGFILE="logs/controller_$(date +%Y%m%d-%H%M%S).log"
echo "[WATCHDOG] Log sesi → $LOGFILE  (FRAMEWORK=$FRAMEWORK, NOISE_FREE=${NOISE_FREE:-0}, TC_MODE=${TC_MODE:-proc}, ISL_MODEL=${ISL_MODEL:-version}, HANDOVER_LOSS=${HANDOVER_LOSS:-1}, DISH=${DISH:-off}, DISH1=${DISH1:--}, DISH2=${DISH2:--}, TIGA_DISH=${TIGA_DISH:-0}, DISH3=${DISH3:--})"

restart_count=0

while [ $restart_count -lt $MAX_RESTARTS ]; do
    echo "[WATCHDOG] Memulai controller (restart ke-$restart_count)..." | tee -a "$LOGFILE"
    # tee → output ke terminal DAN file. PIPESTATUS[0] = exit-code controller
    # (BUKAN tee, yg selalu 0) — wajib agar logika restart watchdog tetap benar.
    "${RUN_CMD[@]}" 2>&1 | tee -a "$LOGFILE"
    exit_code=${PIPESTATUS[0]}

    if [ $exit_code -eq 0 ]; then
        echo "[WATCHDOG] controller berhenti normal (exit 0). Tidak restart."
        break
    fi

    restart_count=$((restart_count + 1))
    echo "[WATCHDOG] controller crash (exit $exit_code). Restart dalam ${RESTART_DELAY}s... ($restart_count/$MAX_RESTARTS)"
    sleep $RESTART_DELAY
done

if [ $restart_count -ge $MAX_RESTARTS ]; then
    echo "[WATCHDOG] GAGAL: controller crash $MAX_RESTARTS kali berturut-turut. Berhenti."
    exit 1
fi