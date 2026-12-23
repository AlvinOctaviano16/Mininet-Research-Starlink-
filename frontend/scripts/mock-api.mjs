// API tiruan untuk mencoba dashboard tanpa Mininet, Ryu, dan radar.
//   npm run mock -- [--dish 3] [--sats 40] [--legacy] [--port 8080]
// --legacy mematikan /api/snapshot, seperti backend sebelum ada endpoint itu.
// Orbit dan routing di sini SINTETIS, hanya untuk memeriksa tampilan.
import http from 'node:http';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';

const DISH = [['Gowa', -5.233164, 119.502933], ['Pare-Pare', -4.013778, 119.622667], ['Penang', 5.3561, 100.3028]];
const DISH_TWO = [['Bulukumba', -5.548, 120.196], DISH[1]];
const GW = [['Makassar', -5.172707, 119.433159], ['Malaysia', 3.139, 101.687]];
const POP = [['Surabaya', -7.2575, 112.7521], ['Malaysia', 3.139, 101.687]];
const VERSIONS = [['v1.5', 3], ['v2mini', 3], ['v3', 6]];
const RE = 6371, ALT = 550, rad = Math.PI / 180;

const xyz = (lat, lon, r) => [Math.cos(lat * rad) * Math.cos(lon * rad),
    Math.cos(lat * rad) * Math.sin(lon * rad), Math.sin(lat * rad)].map(v => v * r);
const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
const round = v => Math.round(v * 100) / 100;

function look(site, sat) {
    const g = xyz(site[1], site[2], RE), d = dist(g, sat);
    const up = (sat[0] * g[0] + sat[1] * g[1] + sat[2] * g[2]) / RE - RE;
    return { elev: Math.asin(up / d) / rad, d };
}

/** Keadaan simulator pada detik ke-t: {mesh, state} seperti yang ditulis Python. */
export function world(t, { sats = 40, dishes = 3 } = {}) {
    const three = dishes === 3, sites = three ? DISH : DISH_TWO;
    const slots = [];
    for (let i = 1; i <= sats; i++) {
        const region = three && i > sats * 0.6 ? DISH[2] : DISH[0];
        const span = 16, phase = ((i * 7.3 + t * 0.06) % span) - span / 2;
        const lat = region[1] + phase, lon = region[2] + phase * 0.8 + ((i * 5) % 11 - 5) * 1.3;
        const lap = Math.floor((i * 7.3 + t * 0.06) / span);
        slots.push({ id: `s${i}`, name: `STARLINK-${1000 + i + lap * 100}`, region, lat, lon, p: xyz(lat, lon, RE + ALT) });
    }
    const satellites = {}, edges = [], routes = [];
    for (const s of slots) {
        const isl = {};
        const peers = slots.filter(o => o !== s && o.region === s.region)
            .map(o => [o.id, round(dist(s.p, o.p))]).sort((a, b) => a[1] - b[1]);
        for (const [id, d] of peers) isl[id] = d;
        for (const [id] of peers.slice(0, 2)) edges.push([s.id, id].sort());
        const views = sites.map(site => look(site, s.p)), gws = GW.map(g => look(g, s.p));
        const row = { time_offset_sec: 0, elevation_deg: round(views[0].elev), distance_user_km: round(views[0].d),
            distance_gw_km: round(gws[0].d), elevation_ut2_deg: round(views[1].elev), distance_ut2_km: round(views[1].d),
            ut2_visible: views[1].elev >= 25, latitude: round(s.lat), longitude: round(s.lon), altitude_km: ALT, isl_distance_km: isl };
        if (three) Object.assign(row, { elevation_ut3_deg: round(views[2].elev), distance_ut3_km: round(views[2].d), distance_gw2_km: round(gws[1].d) });
        satellites[s.id] = { name: s.name, trajectory: [row] };
    }
    sites.forEach((site, n) => {
        const gw = GW[n === 2 ? 1 : 0];
        const region = n === 2 ? DISH[2] : DISH[0];
        const best = from => slots.filter(s => s.region === region)
            .map(s => [s, look(from, s.p)]).sort((a, b) => b[1].elev - a[1].elev)[0];
        const [inSat, view] = best(site), [outSat] = best(gw);
        if (view.elev < 25) { routes.push([]); return; }
        const mid = slots.find(s => s.region === region && s !== inSat && s !== outSat);
        routes.push(inSat === outSat ? [inSat.id] : n === 1 ? [inSat.id, mid.id, outSat.id] : [inSat.id, outSat.id]);
    });
    const links = [...new Map(edges.map(e => [e.join(), e])).values()];
    const at = list => Object.fromEntries(list.map(([, lat, lon], i) => [i + 1, [lat, lon]]));
    const [first, last] = [r => r[0] ?? null, r => r.at(-1) ?? null];
    const state = {
        ingress: first(routes[0]), egress: last(routes[0]), egress_ut1: last(routes[0]), active_route: routes[0],
        ingress_ut2: first(routes[1]), egress_ut2: last(routes[1]), active_route_ut2: routes[1],
        routing_mode: routes[0].length > 1 ? 'multi-hop' : 'bent-pipe', active_isl_edges: links,
        dead_links: [], dead_ports: [], active_nodes: Object.keys(satellites),
        handover_transient: false, handover_type: null, isl_model: 'version',
        dish: { ut1: 'v4', ut2: 'off', ut3: 'off' },
    };
    if (three) Object.assign(state, { tiga_dish: true, ingress_ut3: first(routes[2]), egress_ut3: last(routes[2]),
        active_route_ut3: routes[2], lokasi: { dish: at(DISH), gs: at(GW), pop: at(POP) } });
    return { mesh: { timestamp_wita: new Date().toLocaleTimeString('en-GB'), timestep_seconds: 1, satellites }, state };
}

/** Kejadian handover di antara dua keadaan, bentuknya seperti dari controller. */
export function diffEvents(before, after, firstId, tick) {
    const events = [], now = Date.now() / 1000;
    const key = (n, role) => (role === 'ingress' && n === 1 ? 'ingress' : `${role}_ut${n}`);
    for (const n of after.state.tiga_dish ? [1, 2, 3] : [1, 2]) for (const role of ['ingress', 'egress']) {
        const slot = [before, after].map(w => w.state[key(n, role)]);
        const [from, to] = [before, after].map((w, i) => w.mesh.satellites[slot[i]]?.name ?? null);
        if (from !== to) events.push({ id: firstId + events.length, timestamp: now, mesh_tick: tick, terminal: `ut${n}`, role, from, to, to_slot: slot[1] });
    }
    return events;
}

function main() {
    const { values: opt } = parseArgs({ options: {
        dish: { type: 'string', default: '3' }, sats: { type: 'string', default: '40' },
        port: { type: 'string', default: '8080' }, legacy: { type: 'boolean', default: false } } });
    const shape = { sats: Number(opt.sats), dishes: Number(opt.dish) };
    const startedAt = Date.now() / 1000;
    let tick = 0, current = world(0, shape), events = [];
    setInterval(() => {
        const next = world(++tick, shape);
        events = [...events, ...diffEvents(current, next, (events.at(-1)?.id ?? 0) + 1, tick)].slice(-50);
        current = next;
    }, 1000);
    const snapshot = () => {
        const { mesh, state } = current;
        const online = { status: 'online', age_seconds: 0.2, message: null };
        const three = Boolean(state.tiga_dish);
        const sites = (prefix, list) => list.slice(0, three ? 2 : 1).map(([name, lat, lon], i) => ({ id: `${prefix}${i + 1}`, name, lat, lon }));
        return {
            server_time: Date.now() / 1000, session_id: startedAt, tick, timestamp_wita: mesh.timestamp_wita, in_sync: true,
            radar: online, controller: { ...online, mesh_tick: tick, started_at: startedAt },
            mode: three ? 'tiga-dish' : 'dua-dish',
            satellites: Object.fromEntries(Object.entries(mesh.satellites).map(([id, s], i) => {
                const [version, isl_max] = VERSIONS[i % VERSIONS.length];
                return [id, { ...s, version, isl_max }];
            })),
            terminals: (three ? DISH : DISH_TWO).map(([name, lat, lon], i) => {
                const id = `ut${i + 1}`;
                const path = state[i ? `active_route_${id}` : 'active_route'];
                const row = mesh.satellites[path[0]]?.trajectory[0] ?? {};
                return { id, name, lat, lon, gateway: i === 2 ? 'gw2' : 'gw1', ingress: path[0] ?? null,
                    ingress_name: mesh.satellites[path[0]]?.name ?? null, egress: path.at(-1) ?? null, path,
                    elevation_deg: row[i ? `elevation_${id}_deg` : 'elevation_deg'] ?? null,
                    distance_km: row[i ? `distance_${id}_km` : 'distance_user_km'] ?? null };
            }),
            gateways: sites('gw', GW), pops: sites('pop', POP), network: state, handover_events: events,
        };
    };
    http.createServer((req, res) => {
        const body = req.url === '/api/satellites' ? current.mesh
            : req.url === '/api/state' ? { ...current.state, timestamp: Date.now() / 1000, status: 'online' }
            : req.url === '/api/snapshot' && !opt.legacy ? snapshot() : null;
        res.writeHead(body ? 200 : 404, { 'content-type': 'application/json', 'access-control-allow-origin': '*' });
        res.end(JSON.stringify(body ?? { detail: 'Not Found' }));
    }).listen(Number(opt.port), '127.0.0.1', () =>
        console.log(`API tiruan di http://127.0.0.1:${opt.port} (${shape.sats} satelit, ${shape.dishes} dish${opt.legacy ? ', endpoint lama' : ''})`));
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) main();
