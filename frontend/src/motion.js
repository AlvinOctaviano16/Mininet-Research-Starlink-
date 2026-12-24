// Gerak satelit di antara dua tick. Tanpa DOM dan tanpa Cesium.
// Radar hanya mengirim posisi tiap tick. Tampilan bergeser dari posisi yang
// sedang terlihat ke posisi tick terbaru, jadi gambar tertinggal paling lama
// satu tick; tidak ada posisi yang diramal.
import { distanceKm } from './model.js';

export const TRAIL_POINTS = 45;
const JUMP_KM = 200;            // lebih jauh dari ini berarti slot diisi satelit lain
const [MIN_MS, MAX_MS] = [300, 2000];

const RAD = Math.PI / 180;
const wrap = deg => ((deg + 540) % 360) - 180;

/** Arah gerak dari a ke b, derajat searah jarum jam dari utara. */
export function bearing(a, b) {
    const dLon = (b.lon - a.lon) * RAD;
    const y = Math.sin(dLon) * Math.cos(b.lat * RAD);
    const x = Math.cos(a.lat * RAD) * Math.sin(b.lat * RAD) -
        Math.sin(a.lat * RAD) * Math.cos(b.lat * RAD) * Math.cos(dLon);
    return (Math.atan2(y, x) / RAD + 360) % 360;
}

const mix = (a, b, f) => ({
    lat: a.lat + (b.lat - a.lat) * f,
    lon: wrap(a.lon + wrap(b.lon - a.lon) * f),
    altKm: a.altKm + (b.altKm - a.altKm) * f,
});

export class Motion {
    constructor() {
        this.tracks = new Map();   // id slot -> {name, from, to, start, heading, trail}
        this.lastMove = null;
        this.duration = 1000;
        this.smooth = true;
    }

    /** Catat posisi terbaru. Pemanggilan ulang dengan posisi yang sama diabaikan. */
    update(sats, now) {
        const list = Object.values(sats);
        const moved = list.some(s => {
            const t = this.tracks.get(s.id);
            return t && (t.to.lat !== s.lat || t.to.lon !== s.lon);
        });
        if (moved) {
            if (this.lastMove !== null) {
                const gap = Math.min(MAX_MS, Math.max(MIN_MS, now - this.lastMove));
                this.duration += (gap - this.duration) * 0.3;   // redam selisih fase poll
            }
            this.lastMove = now;
        }
        for (const sat of list) {
            const to = { lat: sat.lat, lon: sat.lon, altKm: sat.altKm };
            const old = this.tracks.get(sat.id);
            if (!old || old.name !== sat.name || distanceKm(old.to, to) > JUMP_KM) {
                this.tracks.set(sat.id, { name: sat.name, from: to, to, start: now, heading: null, trail: [] });
            } else if (old.to.lat !== to.lat || old.to.lon !== to.lon) {
                const from = this.at(sat.id, now);
                old.heading = bearing(old.to, to);
                old.trail = [...old.trail, old.to].slice(-TRAIL_POINTS);
                Object.assign(old, { from, to, start: now });
            }
        }
        for (const id of this.tracks.keys()) if (!sats[id]) this.tracks.delete(id);
    }

    #progress(track, now) {
        return this.smooth ? Math.min(1, Math.max(0, (now - track.start) / this.duration)) : 1;
    }

    /** Posisi yang ditampilkan pada saat `now`. */
    at(id, now) {
        const t = this.tracks.get(id);
        if (!t) return null;
        const f = this.#progress(t, now);
        return f >= 1 ? t.to : mix(t.from, t.to, f);
    }

    heading(id) { return this.tracks.get(id)?.heading ?? null; }

    /** Posisi tick sebelumnya, terlama dulu. Titik yang belum dilewati tampilan tidak ikut. */
    trail(id, now) {
        const t = this.tracks.get(id);
        if (!t) return [];
        return this.#progress(t, now) < 1 ? t.trail.slice(0, -1) : t.trail;
    }

    moving(now) {
        return this.smooth && this.lastMove !== null && now - this.lastMove < this.duration + 100;
    }
}
