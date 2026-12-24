import { describe, expect, it } from 'vitest';
import { bearing, Motion, TRAIL_POINTS } from '../src/motion.js';

const sat = (lat, lon, name = 'A') => ({ s1: { id: 's1', name, lat, lon, altKm: 550 } });

describe('bearing', () => {
    it('dihitung searah jarum jam dari utara', () => {
        expect(bearing({ lat: 0, lon: 0 }, { lat: 1, lon: 0 })).toBeCloseTo(0);
        expect(bearing({ lat: 0, lon: 0 }, { lat: 0, lon: 1 })).toBeCloseTo(90);
        expect(bearing({ lat: 0, lon: 0 }, { lat: -1, lon: 0 })).toBeCloseTo(180);
    });
});

describe('Motion', () => {
    it('bergeser dari tick lama ke tick baru dan berhenti di sana', () => {
        const m = new Motion();
        m.update(sat(0, 0), 0);
        m.update(sat(0.1, 0), 1000);
        expect(m.at('s1', 1000).lat).toBeCloseTo(0);
        expect(m.at('s1', 1500).lat).toBeCloseTo(0.05);
        expect(m.at('s1', 9000).lat).toBe(0.1);
        expect(m.moving(1500)).toBe(true);
        expect(m.moving(9000)).toBe(false);
    });

    it('langsung ke posisi terbaru saat gerak halus dimatikan', () => {
        const m = new Motion();
        m.smooth = false;
        m.update(sat(0, 0), 0);
        m.update(sat(0.1, 0), 1000);
        expect(m.at('s1', 1000).lat).toBe(0.1);
        expect(m.moving(1000)).toBe(false);
    });

    it('posisi yang sama tidak mengulang gerak atau menambah jejak', () => {
        const m = new Motion();
        m.update(sat(0, 0), 0);
        m.update(sat(0.1, 0), 1000);
        m.update(sat(0.1, 0), 1500);
        expect(m.at('s1', 1500).lat).toBeCloseTo(0.05);
        expect(m.tracks.get('s1').trail).toHaveLength(1);
    });

    it('slot yang diisi satelit lain tidak ditarik dari satelit lama', () => {
        const m = new Motion();
        m.update(sat(0, 0), 0);
        m.update(sat(0.1, 0), 1000);
        m.update(sat(0.2, 0, 'B'), 2000);
        expect(m.at('s1', 2000).lat).toBe(0.2);
        expect(m.trail('s1', 2000)).toEqual([]);
        m.update(sat(9, 0, 'B'), 3000);      // loncatan jauh dengan nama sama
        expect(m.at('s1', 3000).lat).toBe(9);
    });

    it('jejak dibatasi dan satelit yang hilang dibuang', () => {
        const m = new Motion();
        for (let i = 0; i < 80; i++) m.update(sat(i * 0.05, 0), i * 1000);
        expect(m.trail('s1', 1e6)).toHaveLength(TRAIL_POINTS);
        m.update({}, 1e6);
        expect(m.at('s1', 1e6)).toBe(null);
    });
});
