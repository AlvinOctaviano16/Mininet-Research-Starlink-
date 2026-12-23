import { describe, expect, it } from 'vitest';
import { bestElevation, fromLegacy, fromSnapshot, islCount, keepSites, routeDelayMs, routingSummary, satRoles, uniqueLinks } from '../src/model.js';
import { ApiClient } from '../src/api.js';
import { apiBase } from '../src/config.js';

const sat = (name, extra = {}, isl = {}) => ({ name, trajectory: [{
    elevation_deg: 31.1, distance_user_km: 900, distance_gw_km: 950,
    elevation_ut2_deg: 77.7, distance_ut2_km: 600,
    latitude: -5, longitude: 119, altitude_km: 550, isl_distance_km: isl, ...extra }] });
const satellites = {
    s1: sat('A', {}, { s2: 299.792458, s3: 1000 }),
    s2: sat('B', {}, { s1: 299.792458, s3: 599.584916 }),
    s3: sat('C'),
};
const state = { status: 'online', ingress: 's1', egress: 's3', egress_ut1: 's3', active_route: ['s1', 's2', 's3'],
    ingress_ut2: 's2', egress_ut2: 's3', active_route_ut2: ['s2', 's3'],
    active_isl_edges: [['s1', 's2'], ['s2', 's3']], dead_links: [['s1', 's2'], ['s2', 's1']], routing_mode: 'multi-hop' };
const three = { ...state, tiga_dish: true, ingress_ut3: 's3', egress_ut3: 's3', active_route_ut3: ['s3'],
    lokasi: { dish: { 1: [-5.2, 119.5], 2: [-4, 119.6], 3: [5.4, 100.3] },
              gs: { 1: [-5.17, 119.43], 2: [3.1, 101.7] }, pop: { 1: [-7.3, 112.8], 2: [3.1, 101.7] } } };

describe('API lama', () => {
    it('dua dish: elevasi dan jarak memakai kolom milik tiap terminal', () => {
        const [a, b] = fromLegacy({ satellites }, state).terminals;
        expect([a.elevationDeg, a.distanceKm]).toEqual([31.1, 900]);
        expect([b.elevationDeg, b.distanceKm]).toEqual([77.7, 600]);
    });
    it('dua dish: PoP hanya ada bila controller memodelkannya', () => {
        expect(fromLegacy({ satellites }, state).pops).toEqual([]);
        expect(fromLegacy({ satellites }, { ...state, dish: { ut1: 'v4' } }).pops).toHaveLength(1);
    });
    it('tiga dish: terminal, gateway, dan elevasi Dish3 mengikuti data', () => {
        const with3 = Object.fromEntries(Object.entries(satellites).map(([k, s]) =>
            [k, sat(s.name, { elevation_ut3_deg: 50, distance_ut3_km: 700, distance_gw2_km: 720 })]));
        const m = fromLegacy({ satellites: with3 }, three);
        expect(m.terminals.map(t => t.gateway)).toEqual(['gw1', 'gw1', 'gw2']);
        expect(m.terminals[2]).toMatchObject({ name: 'Dish3 · Penang', elevationDeg: 50, distanceKm: 700 });
        expect(m.sats.s1.gw).toEqual({ gw1: 950, gw2: 720 });
        expect(m.pops).toHaveLength(2);
    });
    it('radar berhenti: tidak ada satelit', () => {
        const m = fromLegacy({ status: 'waiting', message: 'x' }, state);
        expect(m.radar).toEqual({ status: 'waiting', message: 'x' });
        expect(m.sats).toEqual({});
    });
    it('controller offline: rute kosong tetapi satelit tetap ada', () => {
        const m = fromLegacy({ satellites }, { status: 'offline' });
        expect(m.terminals.every(t => !t.ingress && !t.path.length)).toBe(true);
        expect(Object.keys(m.sats)).toHaveLength(3);
    });
    it('controller mati di mode tiga dish: peta tidak kembali ke dua dish', () => {
        const m = keepSites(fromLegacy({ satellites }, { status: 'offline' }), fromLegacy({ satellites }, three));
        expect(m.terminals.map(t => [t.id, t.ingress, t.path])).toEqual(
            [['ut1', null, []], ['ut2', null, []], ['ut3', null, []]]);
        expect([m.gateways.length, m.pops.length]).toEqual([2, 2]);
    });
    it('dead link dua arah dihitung sekali', () => {
        expect(fromLegacy({ satellites }, state).deadLinks).toHaveLength(1);
        expect(uniqueLinks([['s10', 's9'], ['s9', 's10']])).toHaveLength(1);
    });
});

describe('snapshot', () => {
    const online = { status: 'online', message: null };
    const snap = { tick: 7, session_id: 1, server_time: 5, in_sync: true, radar: online,
        controller: { ...online, mesh_tick: 5, started_at: 2 }, satellites,
        terminals: [{ id: 'ut1', name: 'Gowa', lat: -5.2, lon: 119.5, gateway: 'gw1', ingress: 's1', ingress_name: 'A',
                      egress: 's3', path: ['s1', 's3'], elevation_deg: 40, distance_km: 800 }],
        gateways: [{ id: 'gw1', name: 'Makassar', lat: -5.17, lon: 119.43 }], pops: [], network: state, handover_events: [] };
    it('membaca nama, tick, dan selisih tick', () => {
        const m = fromSnapshot(snap);
        expect(m.terminals[0]).toMatchObject({ name: 'Dish1 · Gowa', short: 'Dish1', elevationDeg: 40, ingressOnMap: true });
        expect(m.tickLag).toBe(2);
        expect(fromSnapshot({ ...snap, network: { ...state, dead_ports: [[8, 2]] } }).deadPorts).toEqual(['s8-eth2']);
        expect(m.gateways[0].name).toBe('GS · Makassar');
    });
    it('slot yang sudah berganti satelit tidak memakai elevasi satelit baru', () => {
        const t = { ...snap.terminals[0], ingress_name: 'LAMA', elevation_deg: null, distance_km: null };
        expect(fromSnapshot({ ...snap, terminals: [t] }).terminals[0]).toMatchObject({ elevationDeg: null, ingressOnMap: false });
    });
    it('radar berhenti: posisi terakhir tidak dianggap posisi sekarang', () => {
        expect(fromSnapshot({ ...snap, radar: { status: 'waiting', message: 'm' } }).sats).toEqual({});
    });
    it('controller waiting dan network null tidak merusak model', () => {
        const m = fromSnapshot({ ...snap, controller: { status: 'waiting', message: 'm' }, network: null });
        expect(m.links).toEqual([]);
        expect(m.terminals[0].path).toEqual([]);
    });
});

describe('perhitungan', () => {
    const m = fromLegacy({ satellites }, state);
    it('delay rute dari jarak ISL; null bila ada lompatan tanpa jarak', () => {
        expect(routeDelayMs(m.sats, ['s1', 's2', 's3'])).toBeCloseTo(3, 9);
        expect(routeDelayMs(m.sats, ['s1', 'hilang', 's3'])).toBeNull();
        expect(routeDelayMs(m.sats, ['s1'])).toBe(0);
        expect(routeDelayMs(m.sats, [])).toBeNull();
    });
    it('peran satelit mencakup semua terminal', () => {
        expect(satRoles(m, 's2').map(r => [r.kind, r.terminal.id])).toEqual([['ingress', 'ut2']]);
        expect(satRoles(m, 's3').map(r => r.kind)).toEqual(['egress', 'egress']);
        expect(satRoles(m, 'x')).toEqual([]);
        expect(satRoles(fromLegacy({ satellites }, { ...state, active_route_ut2: [], ingress_ut2: null }), 's2')[0].kind).toBe('relay');
    });
    it('mode gabungan: sama semua, campuran, atau tanpa rute', () => {
        expect(routingSummary(m)).toBe('multi-hop');
        expect(routingSummary(fromLegacy({ satellites }, { ...state, active_route: ['s1'] }))).toBe('mixed');
        expect(routingSummary(fromLegacy({ satellites }, { status: 'offline' }))).toBe('none');
    });
    it('elevasi terbaik dan jumlah ISL', () => {
        expect(bestElevation(m.sats.s1)).toBe(77.7);
        expect(islCount(m, 's2')).toBe(2);
    });
});

describe('ApiClient', () => {
    const reply = (status, body) => ({ ok: status === 200, status, json: async () => body });
    it('kembali ke endpoint lama bila snapshot 404, dan mencoba lagi nanti', async () => {
        const calls = [];
        const client = new ApiClient('http://x', async url => {
            calls.push(url.replace('http://x', ''));
            if (url.endsWith('snapshot')) return reply(404);
            return reply(200, url.endsWith('state') ? state : { satellites });
        });
        expect((await client.load(0)).source).toBe('legacy');
        await client.load(1000);
        expect(calls.filter(c => c === '/api/snapshot')).toHaveLength(1);
        await client.load(31000);
        expect(calls.filter(c => c === '/api/snapshot')).toHaveLength(2);
    });
    it('galat server tidak dianggap endpoint lama', async () => {
        await expect(new ApiClient('http://x', async () => reply(500)).load(0)).rejects.toThrow('500');
    });
    it('alamat API dari URL, lalu env, lalu bawaan', () => {
        expect(apiBase('?api=http://a:1/', { VITE_API_BASE: 'http://b' })).toBe('http://a:1');
        expect(apiBase('', { VITE_API_BASE: 'http://b' })).toBe('http://b');
        expect(apiBase()).toBe('http://127.0.0.1:8080');
    });
});
