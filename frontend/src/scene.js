// Peta CesiumJS. Titik dan garis disimpan per id lalu diperbarui di tempat,
// tidak dihapus dan dibuat ulang tiap tick.
import {
    ArcType, buildModuleUrl, Cartesian3, Cartographic, Color, Credit, EllipsoidTerrainProvider,
    ImageryLayer, Material, PointPrimitiveCollection, PolylineCollection,
    TileMapServiceImageryProvider, UrlTemplateImageryProvider, Viewer,
} from 'cesium';
import { COLORS, terminalColors } from './config.js';
import { linkKey, satRoles } from './model.js';

const css = (hex, alpha = 1) => Color.fromCssColorString(hex).withAlpha(alpha);
const ground = site => Cartesian3.fromDegrees(site.lon, site.lat, 0);

// Peta bawaan Cesium ada di bawah, OSM di atasnya. Tanpa internet, tile OSM
// gagal dimuat dan peta bawaan yang terlihat.
function addImagery(viewer) {
    viewer.imageryLayers.add(ImageryLayer.fromProviderAsync(
        TileMapServiceImageryProvider.fromUrl(buildModuleUrl('Assets/Textures/NaturalEarthII'))));
    viewer.imageryLayers.addImageryProvider(new UrlTemplateImageryProvider({
        url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
        credit: new Credit('© OpenStreetMap contributors', true),   // true: selalu tampil
        maximumLevel: 19,
    }));
}

/** Titik tengah garis bumi-satelit dinaikkan 20 km agar garis tidak menembus bumi. */
function lifted(a, b) {
    const mid = Cartographic.fromCartesian(Cartesian3.midpoint(a, b, new Cartesian3()));
    mid.height += 20000;
    return [a, Cartographic.toCartesian(mid), b];
}

/** Kumpulan primitive ber-id: set() membuat atau memperbarui, sweep() membuang sisanya. */
class Pool {
    constructor(create, update, remove) {
        Object.assign(this, { create, update, remove });
        this.items = new Map();
        this.used = new Set();
    }

    set(id, spec) {
        this.used.add(id);
        const item = this.items.get(id);
        if (item) this.update(item, spec);
        else this.items.set(id, this.create(id, spec));
    }

    sweep() {
        for (const [id, item] of this.items) {
            if (!this.used.has(id)) { this.remove(item); this.items.delete(id); }
        }
        this.used.clear();
    }
}

export class SatScene {
    constructor(container) {
        this.viewer = new Viewer(container, {
            baseLayer: false,
            terrainProvider: new EllipsoidTerrainProvider(),
            baseLayerPicker: false, geocoder: false, animation: false, timeline: false,
            navigationHelpButton: false, infoBox: false, selectionIndicator: false,
            sceneModePicker: false, homeButton: false, fullscreenButton: false,
            // Render hanya saat kamera atau data berubah.
            requestRenderMode: true, maximumRenderTimeChange: Infinity,
        });
        addImagery(this.viewer);
        const { primitives } = this.viewer.scene;
        const points = primitives.add(new PointPrimitiveCollection());
        const lines = primitives.add(new PolylineCollection());
        this.positions = new Map();   // id satelit atau situs -> Cartesian3

        this.points = new Pool(
            (id, s) => points.add({
                id: s.pickId, position: s.position, pixelSize: s.size, color: s.color,
                outlineColor: Color.BLACK, outlineWidth: s.outline ?? 2,
            }),
            (p, s) => {
                p.position = s.position;
                p.pixelSize = s.size;
                p.color = s.color;
                p.outlineWidth = s.outline ?? 2;
            },
            p => points.remove(p));
        this.lines = new Pool(
            (id, s) => lines.add({
                positions: s.positions, width: s.width, arcType: ArcType.NONE,
                material: Material.fromType(s.type, s.uniforms),
            }),
            // Gaya garis tetap per id, jadi hanya posisinya yang berubah.
            (l, s) => { l.positions = s.positions; },
            l => lines.remove(l));
    }

    #glow(id, positions, color, width, glowPower) {
        this.lines.set(id, {
            positions, width, type: Material.PolylineGlowType,
            uniforms: { color, glowPower, taperPower: 1 },
        });
    }

    #dash(id, positions, color, width, dashLength) {
        this.lines.set(id, {
            positions, width, type: Material.PolylineDashType,
            uniforms: { color, gapColor: Color.TRANSPARENT, dashLength, dashPattern: 255 },
        });
    }

    update(model, layers) {
        this.positions.clear();
        this.#sites(model);
        this.#satellites(model, layers);
        this.#links(model, layers);
        this.points.sweep();
        this.lines.sweep();
        this.viewer.scene.requestRender();
    }

    #sites(model) {
        const dot = (site, color) => {
            const position = ground(site);
            this.positions.set(site.id, position);
            this.points.set(`site:${site.id}`, { position, size: 10, color });
        };
        model.terminals.forEach(t => dot(t, css(terminalColors(t.index).ground)));
        model.gateways.forEach(g => dot(g, css(COLORS.egress)));
        model.pops.forEach(p => dot(p, css(COLORS.pop)));

        // Serat optik: tiap gateway ke PoP-nya, lalu PoP ke PoP.
        const fiber = (a, b) => {
            if (!a || !b || (a.lat === b.lat && a.lon === b.lon)) return;
            this.#dash(`fiber:${a.id}:${b.id}`, surfaceLine(a, b), css(COLORS.pop, 0.6), 2, 14);
        };
        model.pops.forEach((p, i) => {
            fiber(model.gateways[i], p);
            if (i > 0) fiber(model.pops[i - 1], p);
        });
    }

    #satellites(model, layers) {
        for (const sat of Object.values(model.sats)) {
            const position = Cartesian3.fromDegrees(sat.lon, sat.lat, sat.altKm * 1000);
            this.positions.set(sat.id, position);
            const [role] = satRoles(model, sat.id);
            if (!role && !layers.idleSats) continue;
            this.points.set(`sat:${sat.id}`, {
                pickId: { satId: sat.id }, position,
                color: css(role ? roleColor(role) : COLORS.idle),
                size: !role ? 7 : role.kind === 'ingress' ? 13 : role.kind === 'egress' ? 12 : 11,
                outline: role ? 2 : 1.5,
            });
        }
    }

    #links(model, layers) {
        const at = id => this.positions.get(id);
        const dead = new Set(model.deadLinks.map(([a, b]) => linkKey(a, b)));
        const both = (a, b) => model.sats[a] && model.sats[b];
        if (layers.islIdle) {
            for (const [a, b] of model.links) {
                if (!both(a, b) || dead.has(linkKey(a, b))) continue;
                this.#glow(`isl:${linkKey(a, b)}`, [at(a), at(b)], css(COLORS.isl, 0.55), 2, 0.25);
            }
        }
        for (const [a, b] of model.deadLinks) {
            if (both(a, b)) {
                this.#dash(`dead:${linkKey(a, b)}`, [at(a), at(b)], css(COLORS.dead, 0.85), 2.5, 12);
            }
        }
        for (const t of model.terminals) {
            const color = terminalColors(t.index);
            const up = t.ingressOnMap && at(t.ingress);
            const down = model.sats[t.egress] && at(t.egress);
            const gw = t.gateway && at(t.gateway);
            if (layers.signals) {
                if (up) this.#glow(`up:${t.id}`, lifted(at(t.id), up), css(color.accent, 0.9), 5, 0.3);
                if (down && gw) {
                    this.#glow(`gw:${t.gateway}:${t.egress}`, lifted(gw, down), css(COLORS.egress, 0.9), 5, 0.3);
                }
            }
            if (layers.routes) {
                for (let i = 0; i < t.path.length - 1; i++) {
                    const [a, b] = [t.path[i], t.path[i + 1]];
                    if (both(a, b)) {
                        this.#glow(`route:${t.id}:${i}`, [at(a), at(b)], css(color.route, 0.95), 6 - t.index % 3, 0.5);
                    }
                }
                if (down && gw) {
                    this.#glow(`down:${t.id}:${t.gateway}`, lifted(down, gw), css(color.route, 0.9), 6 - t.index % 3, 0.4);
                }
            }
        }
    }
}

export function roleColor(role) {
    if (role.kind === 'ingress') return terminalColors(role.terminal.index).accent;
    if (role.kind === 'egress') return COLORS.egress;
    return COLORS.relay;
}

/** Garis di permukaan bumi, dipecah agar tidak memotong lengkung bumi. */
function surfaceLine(a, b, steps = 24) {
    const out = [];
    for (let i = 0; i <= steps; i++) {
        const f = i / steps;
        out.push(Cartesian3.fromDegrees(a.lon + (b.lon - a.lon) * f, a.lat + (b.lat - a.lat) * f, 2000));
    }
    return out;
}
