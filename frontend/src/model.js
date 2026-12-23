// Mengubah respons API menjadi satu model yang dipakai peta dan panel.
// Semua fungsi di sini murni (tanpa DOM dan tanpa Cesium) agar mudah diuji.
import { LEGACY_NAMES, LEGACY_SITES, SPEED_OF_LIGHT_KM_S } from './config.js';

const num = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);

export function distanceKm(a, b) {
    const rad = Math.PI / 180;
    const h = Math.sin((b.lat - a.lat) * rad / 2) ** 2 +
        Math.cos(a.lat * rad) * Math.cos(b.lat * rad) *
        Math.sin((b.lon - a.lon) * rad / 2) ** 2;
    return 2 * 6371 * Math.asin(Math.min(1, Math.sqrt(h)));
}

export function nearest(site, candidates) {
    let best = null;
    for (const c of candidates) {
        if (!best || distanceKm(site, c) < distanceKm(site, best)) best = c;
    }
    return best;
}

export const linkKey = (a, b) => (a < b ? `${a}:${b}` : `${b}:${a}`);

export function uniqueLinks(pairs) {
    const seen = new Map();
    for (const [a, b] of pairs || []) seen.set(linkKey(a, b), [a, b]);
    return [...seen.values()];
}

/** [[dpid, port]] dari controller; termasuk port ke dish dan gateway. */
const deadPortNames = ports => (ports || []).map(([dpid, port]) => `s${dpid}-eth${port}`);

function parseSatellites(raw) {
    const sats = {};
    for (const [id, sat] of Object.entries(raw || {})) {
        const t = sat.trajectory?.[0];
        if (!t || num(t.latitude) === null || num(t.longitude) === null) continue;
        const elev = { ut1: num(t.elevation_deg) };
        const dist = { ut1: num(t.distance_user_km) };
        const gw = { gw1: num(t.distance_gw_km) };
        for (const [key, value] of Object.entries(t)) {
            let m;
            if ((m = /^elevation_ut(\d+)_deg$/.exec(key))) elev[`ut${m[1]}`] = num(value);
            else if ((m = /^distance_ut(\d+)_km$/.exec(key))) dist[`ut${m[1]}`] = num(value);
            else if ((m = /^distance_gw(\d+)_km$/.exec(key))) gw[`gw${m[1]}`] = num(value);
        }
        sats[id] = {
            id, name: sat.name ?? id,
            version: sat.version ?? null, islMax: num(sat.isl_max),
            lat: t.latitude, lon: t.longitude, altKm: num(t.altitude_km) ?? 0,
            elev, dist, gw, isl: t.isl_distance_km || {},
        };
    }
    return sats;
}

/** Elevasi tertinggi dari semua terminal (untuk label dan tooltip satelit). */
export function bestElevation(sat) {
    const values = Object.values(sat.elev).filter(v => v !== null);
    return values.length ? Math.max(...values) : null;
}

/** Delay propagasi ISL (ms). null bila rute kosong atau ada jarak yang hilang. */
export function routeDelayMs(sats, path) {
    if (!path.length) return null;
    let km = 0;
    for (let i = 0; i < path.length - 1; i++) {
        const d = sats[path[i]]?.isl[path[i + 1]];
        if (!num(d)) return null;
        km += d;
    }
    return km / SPEED_OF_LIGHT_KM_S * 1000;
}

const site = (id, name, [lat, lon]) => ({ id, name, lat, lon });

function legacySites(state) {
    const three = Boolean(state.tiga_dish);
    const where = state.lokasi || LEGACY_SITES;
    const names = three ? LEGACY_NAMES.dishThree : LEGACY_NAMES.dish;
    const list = (group, make) => Object.entries(group || {}).map(([n, pos]) => make(n, pos));
    return {
        terminals: list(where.dish, (n, pos) => site(`ut${n}`, `Dish${n} · ${names[n] ?? n}`, pos)),
        gateways: list(where.gw ?? where.gs, (n, pos) => site(`gw${n}`, `GS · ${LEGACY_NAMES.gw[n] ?? n}`, pos)),
        // Controller tanpa field "dish" belum memodelkan PoP, jadi tidak digambar.
        pops: state.dish || state.lokasi
            ? list(where.pop, (n, pos) => site(`pop${n}`, `PoP · ${LEGACY_NAMES.pop[n] ?? n}`, pos))
            : [],
    };
}

function finishTerminals(terminals, gateways, sats, profiles) {
    return terminals.map((t, index) => {
        const path = t.path || [];
        const sat = sats[t.ingress];
        return {
            ...t, index, path,
            short: t.name.split(' · ')[0],
            ingress: t.ingress || null,
            egress: t.egress || null,
            ingressName: t.ingressName ?? sat?.name ?? null,
            egressName: sats[t.egress]?.name ?? null,
            // null dari backend berarti slotnya sudah berisi satelit lain.
            elevationDeg: t.elevationDeg !== undefined ? num(t.elevationDeg) : sat?.elev[t.id] ?? null,
            distanceKm: t.distanceKm !== undefined ? num(t.distanceKm) : sat?.dist[t.id] ?? null,
            ingressOnMap: Boolean(sat) && (!t.ingressName || t.ingressName === sat.name),
            gateway: t.gateway ?? nearest(t, gateways)?.id ?? null,
            delayMs: routeDelayMs(sats, path),
            profile: profiles?.[t.id] && profiles[t.id] !== 'off' ? profiles[t.id] : null,
        };
    });
}

/** Model dari dua endpoint lama: /api/satellites dan /api/state. */
export function fromLegacy(satData, stateData) {
    const sats = parseSatellites(satData.satellites);
    const radarOnline = Boolean(satData.satellites);
    const ctrlOnline = !['offline', 'error'].includes(stateData.status);
    const sites = legacySites(stateData);
    const terminals = sites.terminals.map(t => {
        const first = t.id === 'ut1';
        return ctrlOnline ? {
            ...t,
            ingress: stateData[first ? 'ingress' : `ingress_${t.id}`],
            egress: stateData[`egress_${t.id}`] ?? (first ? stateData.egress : null),
            path: stateData[first ? 'active_route' : `active_route_${t.id}`],
        } : t;
    });
    return {
        source: 'legacy',
        tick: null, tickLag: null, tickSession: null, eventSession: null,
        time: satData.timestamp_wita ?? null,
        radar: { status: radarOnline ? 'online' : 'waiting', message: satData.message ?? null },
        controller: { status: ctrlOnline ? 'online' : 'offline', message: stateData.message ?? null },
        inSync: ctrlOnline ? !stateData.state_stale : null,
        timestamp: num(stateData.timestamp),
        sats,
        gateways: sites.gateways,
        pops: sites.pops,
        terminals: finishTerminals(terminals, sites.gateways, sats, stateData.dish),
        links: ctrlOnline ? uniqueLinks(stateData.active_isl_edges) : [],
        deadLinks: ctrlOnline ? uniqueLinks(stateData.dead_links) : [],
        deadPorts: ctrlOnline ? deadPortNames(stateData.dead_ports) : [],
        events: null,
    };
}

/** Model dari /api/snapshot. */
export function fromSnapshot(s) {
    const radarOnline = s.radar?.status === 'online';
    const ctrlOnline = s.controller?.status === 'online';
    // Radar yang berhenti tetap mengirim posisi terakhir. Itu bukan posisi
    // sekarang, jadi tidak digambar.
    const sats = radarOnline ? parseSatellites(s.satellites) : {};
    const label = (prefix, site) => ({ ...site, name: `${prefix} · ${site.name}` });
    const gateways = (s.gateways || []).map(g => label('GS', g));
    const terminals = (s.terminals || []).map(t => ({
        id: t.id, name: `Dish${t.id.replace(/^ut/, '')} · ${t.name}`, lat: t.lat, lon: t.lon,
        gateway: t.gateway ?? null,
        ...(ctrlOnline ? {
            ingress: t.ingress, egress: t.egress, path: t.path,
            ingressName: t.ingress_name,
            elevationDeg: t.elevation_deg, distanceKm: t.distance_km,
        } : {}),
    }));
    const net = ctrlOnline ? s.network : null;
    return {
        source: 'snapshot',
        tick: num(s.tick),
        tickLag: num(s.tick) !== null && num(s.controller?.mesh_tick) !== null
            ? s.tick - s.controller.mesh_tick : null,
        tickSession: s.session_id ?? null,             // berganti saat radar restart
        eventSession: s.controller?.started_at ?? null, // berganti saat controller restart
        time: s.timestamp_wita ?? null,
        radar: { status: radarOnline ? 'online' : 'waiting', message: s.radar?.message ?? null },
        controller: { status: s.controller?.status ?? 'offline', message: s.controller?.message ?? null },
        inSync: s.in_sync ?? null,
        timestamp: num(s.server_time),
        sats,
        gateways,
        pops: (s.pops || []).map(p => label('PoP', p)),
        terminals: finishTerminals(terminals, gateways, sats, net?.dish),
        links: uniqueLinks(net?.active_isl_edges),
        deadLinks: uniqueLinks(net?.dead_links),
        deadPorts: deadPortNames(net?.dead_ports),
        events: Array.isArray(s.handover_events) ? s.handover_events : null,
    };
}

/**
 * API lama hanya mengirim susunan lokasi lewat state controller. Saat controller
 * mati, susunan terakhir dipertahankan supaya peta tidak pindah mode.
 */
export function keepSites(model, previous) {
    if (!previous || model.source !== 'legacy' || model.controller.status === 'online') return model;
    return {
        ...model,
        gateways: previous.gateways,
        pops: previous.pops,
        terminals: previous.terminals.map(t => ({
            ...t, ingress: null, egress: null, ingressName: null, egressName: null, path: [],
            elevationDeg: null, distanceKm: null, delayMs: null, ingressOnMap: false })),
    };
}

/** Semua peran satu satelit, mis. ingress Dish1 sekaligus egress Dish2. */
export function satRoles(model, satId) {
    const roles = [];
    for (const t of model.terminals) {
        if (t.ingress === satId) roles.push({ kind: 'ingress', terminal: t });
        if (t.egress === satId) roles.push({ kind: 'egress', terminal: t });
    }
    if (!roles.length) {
        const t = model.terminals.find(x => x.path.includes(satId));
        if (t) roles.push({ kind: 'relay', terminal: t });
    }
    return roles;
}

/** 'none' | 'bent-pipe' | 'multi-hop' untuk satu terminal. */
export const terminalMode = t =>
    (!t.ingress ? 'none' : t.path.length <= 1 ? 'bent-pipe' : 'multi-hop');

/** Mode semua terminal; 'mixed' bila tidak sama. (Field routing_mode hanya mewakili UT1.) */
export function routingSummary(model) {
    const modes = new Set(model.terminals.map(terminalMode));
    return modes.size === 1 ? [...modes][0] : 'mixed';
}

export function relayCount(model) {
    const relays = new Set();
    for (const t of model.terminals) t.path.slice(1, -1).forEach(id => relays.add(id));
    return relays.size;
}

export const islCount = (model, satId) =>
    model.links.filter(([a, b]) => a === satId || b === satId).length;
