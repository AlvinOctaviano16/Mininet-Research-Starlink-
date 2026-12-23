"""Vonis switch mati & link putus tidak boleh terpicu oleh controller yang lambat.

Jalankan dengan python Ryu:  <ryu-env>/bin/python tests/test_liveness.py
"""
import logging
import os
import sys
import time
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import networkx as nx
from sdn import new_lock, ofproto_v1_3 as ofp, ofproto_v1_3_parser as ofp_parser

import controller as ctl
import constellation as C


def make():
    c = ctl.StarlinkController.__new__(ctl.StarlinkController)
    c.logger = logging.getLogger('t')
    c._lock = new_lock()
    c.datapaths, c.connected, c.missed_echo = {}, {}, {}
    c.MAX_MISSED_ECHO = 5
    c.G, c.dead_links, c.dead_ports = nx.Graph(), set(), set()
    c.force_handover = False
    return c


def switch(dpid):
    dp = NS(id=dpid, ofproto=ofp, ofproto_parser=ofp_parser, sent=[])
    dp.send_msg = dp.sent.append
    return dp


def connect(c, dp):
    c.switch_features_handler(NS(msg=NS(datapath=dp)))


def reply(c, dp):
    c.echo_reply_handler(NS(msg=NS(datapath=dp)))


def test_stall_does_not_kill():
    c = make()
    sws = [switch(i) for i in range(1, 41)]
    for dp in sws:
        connect(c, dp)
    for n in range(20):
        # jam melompat 60 s tiap putaran = controller macet
        with mock.patch.object(time, 'time', return_value=1000.0 + 60 * n):
            c._heartbeat_step()
            for dp in sws:
                reply(c, dp)
    assert len(c.datapaths) == 40


def test_silent_switch_dropped_then_restored():
    c = make()
    dp = switch(3)
    connect(c, dp)
    for _ in range(6):
        c._heartbeat_step()
    assert 3 not in c.datapaths
    dp.sent.clear()
    c._heartbeat_step()
    assert dp.sent, 'echo tetap dikirim ke switch yang divonis'
    reply(c, dp)
    assert c.datapaths[3] is dp and c.force_handover
    assert len(dp.sent) > 1, 'flow awal dipasang ulang'


def test_disconnect_forgets_only_same_connection():
    c = make()
    old, new = switch(3), switch(3)
    connect(c, old)
    connect(c, new)
    c.switch_disconnect_handler(NS(datapath=old))
    assert c.datapaths[3] is new
    c.switch_disconnect_handler(NS(datapath=new))
    assert 3 not in c.datapaths and 3 not in c.connected


def test_lldp_expiry_ignored():
    c = make()
    c.G.add_edge('s1', 's2')
    link = NS(src=NS(dpid=1), dst=NS(dpid=2))
    c.link_delete_handler(NS(link=link))
    assert not c.dead_links and c.G.has_edge('s1', 's2')


def port_event(c, dpid, port_no, down):
    dp = switch(dpid)
    desc = NS(port_no=port_no, state=ofp.OFPPS_LINK_DOWN if down else 0)
    c.port_status_handler(NS(msg=NS(datapath=dp, reason=ofp.OFPPR_MODIFY, desc=desc)))


def test_port_status_marks_link():
    c = make()
    c.G.add_edge('s1', 's2')
    port_event(c, 1, C.isl_port(2), True)
    port_event(c, 2, C.isl_port(1), True)
    assert ('s1', 's2') in c.dead_links and not c.G.has_edge('s1', 's2')
    port_event(c, 1, C.isl_port(2), False)
    assert ('s1', 's2') in c.dead_links, 'ujung lain masih down'
    port_event(c, 2, C.isl_port(1), False)
    assert not c.dead_links
    port_event(c, 1, C.PORT_UT1, True)        # port antena, bukan ISL
    assert not c.dead_links


if __name__ == '__main__':
    tests = [f for n, f in dict(globals()).items() if n.startswith('test_')]
    for f in tests:
        f()
        print('LULUS', f.__name__)
    print(f'{len(tests)}/{len(tests)} lulus')
