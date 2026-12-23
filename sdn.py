"""sdn.py — satu tempat memilih framework controller: Ryu atau OS-Ken.

Lingkungan Python yang dipakai menentukan pilihannya: Ryu bila terpasang
(ryu-env-39), selain itu OS-Ken (env-osken, lihat requirements-osken.txt).

Perbedaan yang penting: Ryu menjalankan semua loop bergantian (eventlet),
sedangkan OS-Ken 5 memakai thread asli. Karena itu state controller dijaga
new_lock(); di Ryu lock itu kosong, jadi urutan kerjanya tidak berubah.
"""

import contextlib
import threading

try:
    from ryu.base import app_manager
    from ryu.controller import ofp_event
    from ryu.controller.handler import (
        CONFIG_DISPATCHER, DEAD_DISPATCHER, MAIN_DISPATCHER, set_ev_cls)
    from ryu.lib import hub
    from ryu.ofproto import ofproto_v1_3, ofproto_v1_3_parser
    from ryu.topology import event, switches
    FRAMEWORK = 'ryu'
    App = app_manager.RyuApp
except ModuleNotFoundError as e:
    if e.name != 'ryu':
        raise                 # Ryu ada tetapi rusak: jangan diam-diam pindah
    from os_ken.base import app_manager
    from os_ken.controller import ofp_event
    from os_ken.controller.handler import (
        CONFIG_DISPATCHER, DEAD_DISPATCHER, MAIN_DISPATCHER, set_ev_cls)
    from os_ken.lib import hub
    from os_ken.ofproto import ofproto_v1_3, ofproto_v1_3_parser
    from os_ken.topology import event, switches
    FRAMEWORK = 'os_ken'
    App = app_manager.OSKenApp


def new_lock():
    return threading.RLock() if FRAMEWORK == 'os_ken' else contextlib.nullcontext()
