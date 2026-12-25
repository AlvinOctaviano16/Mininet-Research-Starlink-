import { COLORS, MIN_ELEVATION_DEG, terminalColor } from './config.js';
import {
    bestElevation, islCount, linkKey, relayCount, routingSummary, satRoles, terminalMode,
} from './model.js';
import { DELAY_MAX } from './history.js';
import { $, el, setClass, setText } from './dom.js';
import { roleText } from './labels.js';
import { roleColor } from './scene.js';

const DASH = '—';
const km = v => (v === null || v === undefined ? DASH : `${v.toFixed(1)} km`);
const deg = (v, n = 2) => (v === null || v === undefined ? DASH : `${v.toFixed(n)}°`);
const hops = path => (path.length ? String(path.length - 1) : DASH);
const vars = t => ({ '--c': terminalColor(t.index) });
// Batas atas grafik: angka bulat terkecil yang memuat semua nilai.
const CHART_STEPS = [1, 2, 5, 10, 20, 50, 100, 200, 500];

/** Ringkasan sambungan untuk lencana, titik status, dan baris Status. */
export function connection(model) {
    if (model.radar.status === 'unreachable') {
        return { badge: 'API OFFLINE', live: false, title: 'API Offline', text: 'API tidak terjangkau',
                 banner: ['API OFFLINE', 'Dashboard mencoba lagi terus'] };
    }
    if (model.radar.status !== 'online') {
        return { badge: 'RADAR BERHENTI', live: false, title: 'Radar Berhenti',
                 text: 'Menunggu data radar', banner: ['RADAR BERHENTI', model.radar.message] };
    }
    if (model.controller.status !== 'online') {
        return { badge: 'CTRL OFFLINE', live: false, title: 'Controller Offline',
                 text: 'Controller tidak aktif',
                 banner: ['CONTROLLER OFFLINE', model.controller.message ?? 'Data Mininet tidak tersedia'] };
    }
    const count = `Online, ${Object.keys(model.sats).length} satelit`;
    if (model.lagging) {
        return { badge: 'CTRL TERTINGGAL', live: false, title: 'Controller Tertinggal',
                 text: count, banner: ['CONTROLLER TERTINGGAL', 'State controller lebih lama dari data radar'] };
    }
    return { badge: 'CTRL LIVE', live: true, title: 'Radar Aktif', text: count, banner: null };
}

// mode: [teks, warna di panel status, kelas di blok terminal]
const MODES = {
    'none': ['NO ROUTE', 'red', 'mode-none'],
    'bent-pipe': ['BENT-PIPE', 'yellow', 'mode-bent'],
    'multi-hop': ['MULTI-HOP', 'green', 'mode-multi'],
    'mixed': ['CAMPURAN', 'green'],
};

const shortName = name => name?.replace(/^STARLINK-/, '');
/** Slot bila kedua ujung punya slot; selain itu nama satelit, karena slot asal tidak dikirim. */
function transition({ from, to }) {
    const bySlot = (!from || from.slot) && (!to || to.slot);
    return [from, to].map(p => (!p ? '∅' : bySlot ? p.slot
        : `${shortName(p.name)}${p.slot ? ` (${p.slot})` : ''}`));
}

export class Panels {
    constructor() {
        this.layoutKey = null;
        // Layar kecil: legenda dan timeline mulai terlipat. Pilihan pengguna diingat.
        const small = innerWidth < 1600 || innerHeight < 850;
        const saved = JSON.parse(localStorage.getItem('sim-panels') ?? '{}');
        for (const panel of document.querySelectorAll('.panel')) {
            panel.classList.toggle('collapsed', saved[panel.id] ?? (small && 'foldSmall' in panel.dataset));
            panel.querySelector('.panel-header').addEventListener('click', () => {
                saved[panel.id] = panel.classList.toggle('collapsed');
                localStorage.setItem('sim-panels', JSON.stringify(saved));
            });
        }
    }

    update(model, history) {
        this.#layout(model);
        this.#status(model, history);
        model.terminals.forEach(t => this.#terminal(t));
        this.#egress(model);
        this.#chart(model, history);
        this.handovers(history);
    }

    // Blok per terminal dibuat dari daftar, hanya saat susunannya berubah.
    #layout(model) {
        const key = JSON.stringify([model.pops.length, model.terminals.map(t => [t.id, t.name, t.profile])]);
        if (key === this.layoutKey) return;
        this.layoutKey = key;
        const row = (t, field, label) => el('div', { class: 'ut-row' },
            el('span', { class: 'ut-k' }, label), el('span', { class: 'ut-v', id: `${t.id}-${field}` }, DASH));
        $('terminal-list').replaceChildren(...model.terminals.map(t =>
            el('div', { class: 'ut-block', vars: vars(t) },
                el('div', { class: 'ut-title' }, `▸ ${t.name}${t.profile ? ` · FOV ${t.profile}` : ''}`),
                row(t, 'ingress', 'Ingress'), row(t, 'mode', 'Mode'),
                row(t, 'path', 'Path'), row(t, 'delay', 'Delay ISL'))));
        $('chart-legend').replaceChildren(...model.terminals.map(t =>
            el('div', { class: 'dc-leg-item', vars: vars(t) },
                el('span', { class: 'dc-leg-line' }), t.short,
                el('span', { class: 'dc-leg-val', id: `dc-${t.id}` }, DASH))));
        const svgNs = 'http://www.w3.org/2000/svg';
        $('dc-lines').replaceChildren(...model.terminals.map(t => {
            const path = document.createElementNS(svgNs, 'path');
            path.id = `dc-line-${t.id}`;
            path.setAttribute('stroke', terminalColor(t.index));
            return path;
        }));
        const legend = (cls, color, text) => el('div', { class: 'legend-item', vars: { '--c': color } },
            el('div', { class: cls }), el('span', {}, text));
        $('legend-list').replaceChildren(
            ...model.terminals.map(t => legend('legend-dot', terminalColor(t.index), `${t.short}: ingress, sinyal, rute`)),
            legend('legend-dot', COLORS.egress, 'Egress dan sinyal gateway'),
            legend('legend-dot', COLORS.relay, 'Satelit relay'),
            legend('legend-dot', COLORS.idle, 'Satelit idle'),
            legend('legend-line', COLORS.isl, 'ISL di luar rute'),
            legend('legend-line dashed', COLORS.dead, 'ISL putus'),
            ...(model.pops.length ? [legend('legend-line dashed', COLORS.pop, 'Serat optik ke PoP')] : []));
    }

    #status(model, history) {
        const c = connection(model);
        const online = model.radar.status === 'online';
        const ctrl = online && model.controller.status === 'online';
        setClass($('connection-dot'), c.live ? '' : 'offline');
        setText($('panel-title'), c.title);
        setText($('source-badge'), c.badge);
        setClass($('source-badge'), c.live ? 'live' : 'offline');
        setText($('stat-status'), c.text);
        setClass($('stat-status'), `stat-value ${c.live ? 'green' : 'red'}`);
        $('status-banner').hidden = !c.banner;
        if (c.banner) {
            setText($('banner-title'), `⚠ ${c.banner[0]}`);
            setText($('banner-text'), c.banner[1] ?? '');
        }
        const summary = ctrl ? routingSummary(model) : null;
        $('bent-pipe-banner').hidden = summary !== 'bent-pipe';

        const sats = online ? String(Object.keys(model.sats).length) : DASH;
        setText($('stat-count'), sats);
        setText($('cs-active'), sats);
        setText($('stat-time'), model.time ?? DASH);
        const [mode, color] = MODES[summary] ?? [DASH, 'dim'];
        setText($('stat-routing-mode'), mode);
        setClass($('stat-routing-mode'), `stat-value ${color}`);
        const broken = [
            ...model.deadLinks.map(([a, b]) => linkKey(a, b).replace(':', '↔')), ...model.deadPorts];
        setText($('stat-dead-links'), !ctrl ? DASH : !broken.length ? 'Semua normal' : [
            model.deadLinks.length && `${model.deadLinks.length} link`,
            model.deadPorts.length && `${model.deadPorts.length} port`].filter(Boolean).join(', ') + ' putus');
        $('stat-dead-links').className = `stat-value ${!ctrl ? 'dim' : broken.length ? 'red' : 'green'}`;
        setText($('cs-relay'), ctrl ? String(relayCount(model)) : DASH);
        setText($('cs-isl'), ctrl ? String(model.links.length) : DASH);
        setText($('cs-hops'), ctrl ? model.terminals.map(t => hops(t.path)).join(' / ') : DASH);
        setText($('tick-num'), model.radar.status === 'online' ? String(model.tick ?? history.tickCount) : DASH);
        setText($('tick-lag'), ctrl && model.tickLag > 0 ? ` · rute dari tick ${model.tick - model.tickLag}` : '');
        setText($('tick-missed'), history.missedTicks ? ` · ${history.missedTicks} terlewat` : '');
        $('hw-dead-row').hidden = !(ctrl && broken.length);
        setText($('hw-dead'), broken.join(', '));
        this.ctrl = ctrl;
    }

    #terminal(t) {
        const [ing, mode, path, delay] = ['ingress', 'mode', 'path', 'delay'].map(f => $(`${t.id}-${f}`));
        setText(ing, this.ctrl && t.ingress ? `${t.ingress} · ${deg(t.elevationDeg, 1)}` : DASH);
        const [text, , cls] = this.ctrl ? MODES[terminalMode(t)] : [DASH, '', ''];
        setText(mode, text);
        setClass(mode, `ut-v ${cls}`.trim());
        setText(path, (this.ctrl && t.path.join(' → ')) || DASH);
        setText(delay, this.#delay(t));
    }

    #delay(t) {
        if (!this.ctrl) return DASH;
        if (t.path.length === 1) return 'bent-pipe';
        return t.delayMs === null ? DASH : `${t.delayMs.toFixed(2)} ms`;
    }

    #egress(model) {
        const rows = model.gateways.map(g => {
            const ids = [...new Set(model.terminals
                .filter(t => this.ctrl && t.gateway === g.id && t.egress).map(t => t.egress))];
            const text = ids.map(id => {
                const sat = model.sats[id];
                const d = sat?.gw[g.id];
                return sat ? `${id} (${sat.name})${d ? ` · ${d.toFixed(0)}\u00a0km` : ''}` : id;
            }).join(', ');
            return [`Egress ${g.name}`, text || DASH];
        });
        const key = JSON.stringify(rows);
        if (key === this.egressKey) return;
        this.egressKey = key;
        $('egress-list').replaceChildren(...rows.map(([k, v]) => el('div', { class: 'egress-shared' },
            el('span', { class: 'ut-k' }, k), el('span', { class: 'ut-v' }, v))));
    }

    #chart(model, history) {
        const W = 280, H = 70, pad = 4, left = 44;   // left: ruang tulisan sumbu
        const all = model.terminals.flatMap(t => history.delays.get(t.id) || []);
        const top = Math.max(0, ...all.filter(v => v !== null));
        const yMax = CHART_STEPS.find(step => step >= top) ?? Math.ceil(top);
        setText($('dc-ymax'), `${yMax} ms`);
        for (const t of model.terminals) {
            setText($(`dc-${t.id}`), this.#delay(t));
            let d = '', pen = 'M';   // data kosong menjadi celah, bukan nol
            (history.delays.get(t.id) || []).forEach((v, i) => {
                if (v === null) { pen = 'M'; return; }
                const x = left + (i / (DELAY_MAX - 1)) * (W - pad - left);
                const y = H - pad - (v / yMax) * (H - 2 * pad);
                d += `${pen}${x.toFixed(1)},${y.toFixed(1)}`;
                pen = 'L';
            });
            $(`dc-line-${t.id}`).setAttribute('d', d);
        }
    }

    handovers(history) {
        const now = Date.now();
        const list = history.handovers;
        setText($('ho-count'), String(list.length));
        setText($('ho-rate'), `${list.filter(e => now - e.ts < 60000).length}/min`);
        if (list[0] === this.lastHandover && list.length === this.handoverCount) return;
        this.lastHandover = list[0];
        this.handoverCount = list.length;
        const title = p => (p ? [p.slot, p.name].filter(Boolean).join(' ') : 'tidak ada');
        $('ho-list').replaceChildren(...(list.length ? list.map((e, i) => {
            const color = e.kind === 'egress' ? COLORS.egress
                : $(`${e.terminals[0]}-ingress`)?.closest('.ut-block').style.getPropertyValue('--c') || '#fff';
            const [from, to] = transition(e);
            return el('div', { class: `ho-entry${i === 0 && now - e.ts < 3000 ? ' ho-fresh' : ''}`,
                               title: `${title(e.from)} → ${title(e.to)}`, vars: { '--c': color } },
                el('span', { class: 'ho-time' }, new Date(e.ts).toLocaleTimeString('en-GB')),
                el('span', { class: 'ho-badge' }, e.label),
                el('span', { class: 'ho-transition' }, from,
                    el('span', { class: 'ho-arrow' }, '→'), to));
        }) : [el('div', { class: 'ho-empty' }, 'Belum ada handover terekam…')]));
    }
}

/** Baris rincian satelit, dipakai popup dan tooltip. */
function satRows(model, sat) {
    const rows = [['Elevasi terbaik', deg(bestElevation(sat))], ['Altitude', km(sat.altKm)]];
    for (const t of model.terminals) {
        if (sat.dist[t.id] !== undefined) rows.push([`Jarak ${t.short}`, km(sat.dist[t.id])]);
    }
    for (const g of model.gateways) {
        if (sat.gw[g.id] !== undefined) rows.push([`Jarak ${g.name}`, km(sat.gw[g.id])]);
    }
    if (sat.version) rows.push(['Versi', sat.version]);
    rows.push(['ISL aktif', `${islCount(model, sat.id)}${sat.islMax === null ? '' : ` dari maks ${sat.islMax}`} link`]);
    return rows;
}

const grid = rows => rows.flatMap(([k, v]) =>
    [el('span', { class: 'ht-k' }, k), el('span', { class: 'ht-v' }, v)]);

function roleOf(model, sat) {
    const roles = satRoles(model, sat.id);
    return { text: roleText(roles) || 'IDLE', color: roles.length ? roleColor(roles[0]) : COLORS.idle };
}

export function renderPopup(model, satId) {
    const sat = model.sats[satId];
    $('sat-info-popup').hidden = !sat;
    if (!sat) return;
    const role = roleOf(model, sat);
    setText($('sat-info-title'), `${sat.id.toUpperCase()} · ${sat.name}`);
    $('sat-info-role').style.setProperty('--c', role.color);
    setText($('sat-info-role'), role.text);
    $('sat-info-rows').replaceChildren(...grid(satRows(model, sat)));
}

export function renderTooltip(model, satId, mouse) {
    const tip = $('hover-tooltip');
    const sat = satId && model.sats[satId];
    tip.hidden = !sat;
    if (!sat) return;
    const role = roleOf(model, sat);
    tip.style.setProperty('--c', role.color);
    setText($('ht-id'), sat.id.toUpperCase());
    setText($('ht-role'), role.text);
    setText($('ht-name'), sat.name);
    $('ht-grid').replaceChildren(...grid(satRows(model, sat)));
    const elev = bestElevation(sat) ?? 0;
    const pct = (elev - MIN_ELEVATION_DEG) / (90 - MIN_ELEVATION_DEG) * 100;
    $('ht-elev-fill').style.width = `${Math.max(0, Math.min(100, pct))}%`;
    const pad = 16;
    const flip = (pos, size, limit) => (pos + pad + size > limit ? pos - size - pad : pos + pad);
    tip.style.left = `${flip(mouse.x, tip.offsetWidth, innerWidth)}px`;
    tip.style.top = `${flip(mouse.y, tip.offsetHeight, innerHeight)}px`;
}
