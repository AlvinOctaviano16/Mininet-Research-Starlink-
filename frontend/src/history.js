// Riwayat handover dan delay. Tanpa DOM dan tanpa Cesium.
import { LAG_WARNING_MS, LAG_WARNING_TICKS } from './config.js';

export const HANDOVER_MAX = 100;
export const DELAY_MAX = 40;

const endpoint = (slot, name) => (slot ? { slot, name: name ?? null } : null);
// Slot yang sama bisa diisi satelit lain, jadi nama ikut dibandingkan.
const same = (a, b) => a?.slot === b?.slot &&
    (!a || !b || !a.name || !b.name || a.name === b.name);

/** Menentukan kapan controller yang tertinggal layak diberi peringatan. */
export class LagMonitor {
    constructor() { this.since = null; this.session = undefined; this.sessionAt = 0; }

    check(model, now) {
        if (model.tickSession !== this.session) {
            this.session = model.tickSession;
            this.sessionAt = now;
            this.since = null;
        }
        if (model.inSync !== false) { this.since = null; return false; }
        // Setelah radar restart, state masih memakai nomor tick sesi lama.
        if (model.tickLag !== null) {
            return now - this.sessionAt > LAG_WARNING_MS && model.tickLag > LAG_WARNING_TICKS;
        }
        this.since ??= now;   // API lama tidak mengirim nomor tick
        return now - this.since > LAG_WARNING_MS;
    }
}

export class History {
    constructor() {
        this.handovers = [];       // terbaru di depan: {ts, kind, label, terminals, from, to}
        this.delays = new Map();   // id terminal -> [ms | null]
        this.missedTicks = 0;
        this.tickCount = 0;
        this.previous = null;
        this.lastEventId = 0;
        this.eventSession = null;
        this.tickSession = null;
        this.lastTick = null;
        this.lastTime = null;
    }

    clearHandovers() { this.handovers = []; }

    /** Catat satu model. now = Date.now(). Mengembalikan true bila tick baru. */
    record(model, now) {
        this.#handovers(model, now);
        if (model.radar.status !== 'online') return false;
        if (model.tickSession !== this.tickSession) {
            this.tickSession = model.tickSession;
            this.lastTick = null;
        }
        const fresh = model.tick !== null
            ? model.tick !== this.lastTick : model.time !== this.lastTime;
        if (!fresh) return false;
        if (model.tick !== null && this.lastTick !== null && model.tick > this.lastTick + 1) {
            this.missedTicks += model.tick - this.lastTick - 1;
        }
        this.lastTick = model.tick;
        this.lastTime = model.time;
        this.tickCount++;

        for (const t of model.terminals) {
            const series = this.delays.get(t.id) || [];
            series.push(t.delayMs);
            if (series.length > DELAY_MAX) series.shift();
            this.delays.set(t.id, series);
        }
        return true;
    }

    #push(entry) {
        this.handovers.unshift(entry);
        if (this.handovers.length > HANDOVER_MAX) this.handovers.pop();
    }

    #handovers(model, now) {
        if (model.controller.status !== 'online') { this.previous = null; return; }
        if (model.events) { this.#fromEvents(model, now); return; }
        if (model.radar.status !== 'online') return;
        // API lama: bandingkan antar-poll. Akuisisi pertama bukan handover.
        const before = this.previous;
        this.previous = new Map(model.terminals.map(t => [t.id, {
            ingress: endpoint(t.ingress, t.ingressName),
            egress: endpoint(t.egress, t.egressName),
        }]));
        if (!before) return;
        const ts = model.timestamp ? model.timestamp * 1000 : now;
        const found = [];
        for (const t of model.terminals) {
            for (const kind of ['ingress', 'egress']) {
                const from = before.get(t.id)?.[kind];
                const to = this.previous.get(t.id)[kind];
                if (from !== undefined && !same(from, to)) {
                    found.push({ ts, kind, terminal: t.id, label: t.short, from, to });
                }
            }
        }
        this.#add(found);
    }

    #fromEvents(model, now) {
        if (model.eventSession !== this.eventSession) {
            this.eventSession = model.eventSession;
            this.lastEventId = 0;
        }
        const fresh = model.events.filter(e => e.id > this.lastEventId).sort((a, b) => a.id - b.id);
        if (!fresh.length) return;
        this.lastEventId = fresh.at(-1).id;
        this.#add(fresh.map(e => ({
            ts: e.timestamp ? e.timestamp * 1000 : now,
            kind: e.role === 'egress' ? 'egress' : 'ingress',
            terminal: e.terminal,
            label: model.terminals.find(t => t.id === e.terminal)?.short ?? e.terminal,
            from: e.from ? { slot: null, name: e.from } : null,
            to: e.to ? { slot: e.to_slot ?? null, name: e.to } : null,
        })));
    }

    /** Egress bersama beberapa terminal pada saat yang sama dicatat sekali. */
    #add(entries) {
        const shared = new Map();
        for (const { terminal, ...entry } of entries) {
            entry.terminals = [terminal];
            if (entry.kind === 'egress') {
                entry.label = 'EGRESS';
                const key = JSON.stringify([entry.ts, entry.from, entry.to]);
                if (shared.has(key)) { shared.get(key).terminals.push(terminal); continue; }
                shared.set(key, entry);
            }
            this.#push(entry);
        }
    }
}
