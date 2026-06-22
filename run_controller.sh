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

RYU_BIN="/home/octaviano16/Downloads/ryu-env-39/bin/ryu-manager"
CONTROLLER="controller.py"
MAX_RESTARTS=5
RESTART_DELAY=2

restart_count=0

while [ $restart_count -lt $MAX_RESTARTS ]; do
    echo "[WATCHDOG] Memulai ryu-manager (restart ke-$restart_count)..."
    $RYU_BIN --observe-links $CONTROLLER
    exit_code=$?

    if [ $exit_code -eq 0 ]; then
        echo "[WATCHDOG] ryu-manager berhenti normal (exit 0). Tidak restart."
        break
    fi

    restart_count=$((restart_count + 1))
    echo "[WATCHDOG] ryu-manager crash (exit $exit_code). Restart dalam ${RESTART_DELAY}s... ($restart_count/$MAX_RESTARTS)"
    sleep $RESTART_DELAY
done

if [ $restart_count -ge $MAX_RESTARTS ]; then
    echo "[WATCHDOG] GAGAL: ryu-manager crash $MAX_RESTARTS kali berturut-turut. Berhenti."
    exit 1
fi