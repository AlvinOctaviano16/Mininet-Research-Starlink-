#!/bin/bash
# Jalankan perintah di namespace sendiri dengan Open vSwitch sendiri, tanpa sudo.
#
#   bash tools/ruang_isolasi.sh python3 tools/uji_kesetaraan.py --trace ...
#
# "root" di dalamnya hanya berlaku di namespace itu: jaringan, switch, dan
# proses laptop tidak terlihat dan tidak berubah. Semuanya hilang saat selesai.
# Modul kernel openvswitch dan sch_netem harus sudah termuat.
if [ "$1" != "--di-dalam" ]; then
    exec unshare --user --map-root-user --net --mount --pid --fork \
        --kill-child --mount-proc bash "$(realpath "$0")" --di-dalam "$@"
fi
shift
set -e
ulimit -n "$(ulimit -Hn)"
D=$(mktemp -d /tmp/ovs-isolasi.XXXXXX)
trap 'rm -rf "$D"' EXIT
export OVS_RUNDIR=$D OVS_LOGDIR=$D OVS_DBDIR=$D
ip link set lo up
ovsdb-tool create "$D/conf.db" /usr/share/openvswitch/vswitch.ovsschema
ovsdb-server "$D/conf.db" --remote="punix:$D/db.sock" --pidfile --detach \
    --log-file 2>"$D/err" || { cat "$D/err"; exit 1; }
ovs-vsctl --no-wait init
ovs-vswitchd --pidfile --detach --log-file 2>"$D/err" || { cat "$D/err"; exit 1; }
"$@"
