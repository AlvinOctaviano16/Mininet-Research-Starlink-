import { describe, expect, it } from 'vitest';
import { History, LagMonitor } from '../src/history.js';

const term = (id, ingress, egress, names = {}) => ({ id, short: id.replace('ut', 'Dish'), ingress, egress,
    ingressName: names.in ?? ingress, egressName: names.out ?? egress, delayMs: 1 });
const model = (terminals, extra = {}) => ({ tick: null, tickSession: null, eventSession: null, time: 't', timestamp: 1,
    radar: { status: 'online' }, controller: { status: 'online' }, events: null, terminals, ...extra });

describe('handover dari selisih (API lama)', () => {
    it('akuisisi pertama bukan handover; egress bersama dicatat sekali', () => {
        const h = new History();
        h.record(model([term('ut1', 's1', 's3'), term('ut2', 's2', 's3')]), 0);
        expect(h.handovers).toEqual([]);
        h.record(model([term('ut1', 's4', 's5'), term('ut2', 's2', 's5')]), 0);
        expect(h.handovers.map(e => [e.label, e.terminals])).toEqual([
            ['EGRESS', ['ut1', 'ut2']], ['Dish1', ['ut1']]]);
    });
    it('satelit baru di slot yang sama adalah handover', () => {
        const h = new History();
        h.record(model([term('ut1', 's1', 's1', { in: 'A', out: 'A' })]), 0);
        h.record(model([term('ut1', 's1', 's1', { in: 'B', out: 'B' })]), 0);
        expect(h.handovers).toHaveLength(2);
    });
    it('controller mati lalu hidup tidak dihitung sebagai handover', () => {
        const h = new History();
        h.record(model([term('ut1', 's1', 's1')]), 0);
        h.record(model([term('ut1', null, null)], { controller: { status: 'offline' } }), 0);
        h.record(model([term('ut1', 's9', 's9')]), 0);
        expect(h.handovers).toEqual([]);
    });
});

describe('handover dari controller (snapshot)', () => {
    const ev = (id, role = 'ingress', terminal = 'ut1') => ({ id, role, terminal, timestamp: 1, from: 'A', to: 'B', to_slot: 's2' });
    const at = (events, extra = {}) => model([term('ut1', 's1', 's1')], { events, eventSession: 1, tickSession: 1, ...extra });
    it('tiap id dicatat sekali, juga saat radar restart', () => {
        const h = new History();
        h.record(at([ev(1)]), 0);
        h.record(at([ev(1), ev(2)]), 0);
        h.record(at([ev(1), ev(2)], { tickSession: 2 }), 0);
        expect(h.handovers).toHaveLength(2);
    });
    it('controller restart: id mulai lagi dari 1', () => {
        const h = new History();
        h.record(at([ev(1), ev(2)]), 0);
        h.record(at([ev(1)], { eventSession: 2 }), 0);
        expect(h.handovers).toHaveLength(3);
    });
    it('egress yang sama untuk dua terminal digabung', () => {
        const h = new History();
        h.record(at([ev(1, 'egress', 'ut1'), ev(2, 'egress', 'ut2')]), 0);
        expect(h.handovers).toHaveLength(1);
    });
});

describe('tick', () => {
    it('menghitung tick terlewat, dan tidak menggandakan titik grafik', () => {
        const h = new History();
        const at = (tick, tickSession = 1) => model([term('ut1', 's1', 's1')], { tick, tickSession });
        expect([1, 1, 2, 5].map(t => h.record(at(t), 0))).toEqual([true, false, true, true]);
        expect(h.missedTicks).toBe(2);
        expect(h.delays.get('ut1')).toHaveLength(3);
        h.record(at(100, 2), 0);   // radar restart bukan tick terlewat
        expect(h.missedTicks).toBe(2);
    });
});

describe('controller tertinggal', () => {
    const at = (inSync, tickLag, tickSession = 1) => ({ inSync, tickLag, tickSession });
    it('API lama: basi sesaat bukan peringatan; lebih dari 5 detik adalah peringatan', () => {
        const m = new LagMonitor();
        expect([0, 2000, 5000].map(t => m.check(at(false, null), t))).toEqual([false, false, false]);
        expect(m.check(at(false, null), 5001)).toBe(true);
        expect(m.check(at(true, null), 5500)).toBe(false);
        expect(m.check(at(false, null), 6000)).toBe(false);
    });
    it('tertinggal 2-5 tick terus-menerus itu wajar (terukur di Mininet, 40 slot)', () => {
        const m = new LagMonitor();
        expect([0, 10000, 60000].some(t => m.check(at(false, 5), t))).toBe(false);
    });
    it('selisih lebih dari 10 tick diperingatkan, kecuali sesi baru saja berganti', () => {
        const m = new LagMonitor();
        m.check(at(true, 0), 0);
        expect(m.check(at(false, 11), 6000)).toBe(true);
        expect(m.check(at(false, 11, 2), 6100)).toBe(false);
    });
});
