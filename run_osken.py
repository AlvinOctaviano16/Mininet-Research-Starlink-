#!/usr/bin/env python3
"""run_osken.py — peluncur controller di OS-Ken (pengganti ryu-manager).

OS-Ken 5 tidak lagi menyertakan perintah osken-manager. Biasanya dipanggil
lewat `sudo bash run_controller.sh --osken`, bukan langsung.
"""
import os
import sys

from os_ken import cfg, log

log.early_init_log()

from os_ken.base.app_manager import AppManager
from os_ken.controller import controller      # noqa: F401  daftarkan opsi OpenFlow
from os_ken.lib import hub
from os_ken.topology import switches          # noqa: F401  daftarkan --observe-links


def main():
    cfg.CONF(args=sys.argv[1:] or ['--observe-links'],
             project='os_ken', prog='run_osken.py')
    log.init_log()
    manager = AppManager.get_instance()
    manager.load_apps(['controller', 'os_ken.controller.ofp_handler'])
    services = manager.instantiate_apps(**manager.create_contexts())
    try:
        hub.joinall(services)
    except KeyboardInterrupt:
        # Thread OS-Ken 5 tidak bisa dihentikan dari luar, jadi manager.close()
        # menunggu selamanya. Aman langsung keluar: file state ditulis atomik.
        print('Controller OS-Ken dihentikan (Ctrl+C).', flush=True)
        os._exit(0)


if __name__ == '__main__':
    main()
