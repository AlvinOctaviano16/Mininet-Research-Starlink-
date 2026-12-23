// Label HTML di atas peta. Isi ditulis saat data berubah; posisi dihitung saat
// scene benar-benar dirender (kamera bergerak atau ada tick baru).
import { Cartesian2, Ellipsoid, EllipsoidalOccluder, SceneTransforms } from 'cesium';
import { COLORS, terminalColors } from './config.js';
import { bestElevation, satRoles } from './model.js';
import { el, setText } from './dom.js';
import { roleColor } from './scene.js';

const ROLE_TEXT = { ingress: 'IN', egress: 'OUT', relay: 'RELAY' };

export function roleText(roles) {
    return roles.map(r => (r.kind === 'relay' ? 'RELAY'
        : `${ROLE_TEXT[r.kind]}·${r.terminal.short.toUpperCase()}`)).join(' ');
}

export class Labels {
    constructor(overlay, satScene, onSelect) {
        this.overlay = overlay;
        this.scene = satScene.viewer.scene;
        this.positions = satScene.positions;
        this.onSelect = onSelect;
        this.items = new Map();
        this.scene.postRender.addEventListener(() => this.place());
    }

    #item(id, make) {
        this.used.add(id);
        if (!this.items.has(id)) {
            const node = make();
            this.overlay.append(node);
            this.items.set(id, node);
        }
        return this.items.get(id);
    }

    update(model, layers) {
        this.used = new Set();
        const sites = [
            ...model.terminals.map(t => [t, terminalColors(t.index).ground]),
            ...model.gateways.map(g => [g, COLORS.gateway]),
            ...model.pops.map(p => [p, COLORS.pop]),
        ];
        const seen = new Map();   // situs di titik yang sama berbagi satu label
        for (const [site, color] of sites) {
            const key = `${site.lat},${site.lon}`;
            if (seen.has(key)) {
                const first = seen.get(key);
                setText(first.node, `${first.name} + ${site.name}`);
                continue;
            }
            const node = this.#item(site.id, () => el('div', { class: 'ground-label' }));
            node.style.setProperty('--c', color);
            setText(node, site.name);
            seen.set(key, { node, name: site.name });
        }
        for (const sat of Object.values(model.sats)) {
            const roles = satRoles(model, sat.id);
            if (!roles.length && !layers.idleSats) continue;
            const node = this.#item(sat.id, () => el('div',
                { class: 'sat-label', onclick: () => this.onSelect(sat.id) },
                el('span', { class: 'sat-id' }), el('span', { class: 'sat-elev' }),
                el('span', { class: 'sat-role' })));
            const [idEl, elevEl, roleEl] = node.children;
            const elev = bestElevation(sat);
            setText(idEl, sat.id);
            setText(elevEl, elev === null ? '' : `${elev.toFixed(1)}°`);
            setText(roleEl, roleText(roles));
            node.classList.toggle('active', roles.length > 0);
            node.style.setProperty('--c', roles.length ? roleColor(roles[0]) : '#ffffff');
        }
        for (const [id, node] of this.items) {
            if (!this.used.has(id)) { node.remove(); this.items.delete(id); }
        }
    }

    place() {
        const occluder = new EllipsoidalOccluder(Ellipsoid.WGS84, this.scene.camera.positionWC);
        const point = new Cartesian2();
        for (const [id, node] of this.items) {
            const position = this.positions.get(id);
            const visible = position && occluder.isPointVisible(position) &&
                SceneTransforms.worldToWindowCoordinates(this.scene, position, point);
            node.style.display = visible ? '' : 'none';
            if (visible) {
                node.style.left = `${point.x.toFixed(1)}px`;
                node.style.top = `${point.y.toFixed(1)}px`;
            }
        }
    }
}
