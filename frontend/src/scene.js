// Peta CesiumJS. Titik, garis, dan model disimpan per id lalu diperbarui di
// tempat, tidak dihapus dan dibuat ulang tiap tick.
import {
    ArcType, Cartesian3, Color, EllipsoidTerrainProvider, HeadingPitchRoll, Material,
    Math as CMath, Model, PointPrimitiveCollection, PolylineCollection, Transforms, Viewer,
} from 'cesium';
import { COLORS, FRAME_MS, MIN_ELEVATION_DEG, terminalColors } from './config.js';
import { Earth } from './imagery.js';
import { linkKey, satRoles } from './model.js';
import { Motion } from './motion.js';

const css = (hex, alpha = 1) => Color.fromCssColorString(hex).withAlpha(alpha);
const ground = site => Cartesian3.fromDegrees(site.lon, site.lat, 0);
const inSpace = p => Cartesian3.fromDegrees(p.lon, p.lat, p.altKm * 1000);
const EARTH_KM = 6371;

// v1.0 dan v1.5 sama-sama satu panel surya. size: ukuran minimum di layar (px).
const MODELS = {
    'v1.0': { file: 'v1.5', size: 34 },
    'v1.5': { file: 'v1.5', size: 38 },
    v2mini: { file: 'v2mini', size: 46 },
    v3: { file: 'v3', size: 54 },
};
const modelFor = version => MODELS[version] ?? MODELS.v2mini;

// Garis dengan inti terang, pinggiran lembut, dan pulsa yang berjalan dari
// ujung awal ke ujung akhir. time tetap 0 saat gerak halus dimatikan.
new Material({
    translucent: true,
    fabric: {
        type: 'SimFlow',
        uniforms: { color: Color.WHITE, time: 0, count: 3 },
        source: `
            czm_material czm_getMaterial(czm_materialInput materialInput) {
                czm_material material = czm_getDefaultMaterial(materialInput);
                float side = abs(materialInput.st.t - 0.5) * 2.0;
                float core = 1.0 - smoothstep(0.18, 0.42, side);
                float halo = pow(1.0 - side, 2.0) * 0.4;
                float pulse = smoothstep(0.55, 0.95, fract(materialInput.st.s * count - time));
                pulse *= 1.0 - smoothstep(0.95, 1.0, fract(materialInput.st.s * count - time));
                material.diffuse = vec3(0.0);
                material.emission = mix(color.rgb, vec3(1.0), pulse * core * 0.75);
                material.alpha = color.a * clamp(core * (0.7 + 0.3 * pulse) + halo * (0.6 + pulse), 0.0, 1.0);
                return material;
            }`,
    },
});
// Jejak: makin lama makin pudar.
new Material({
    translucent: true,
    fabric: {
        type: 'SimTrail',
        uniforms: { color: Color.WHITE },
        source: `
            czm_material czm_getMaterial(czm_materialInput materialInput) {
                czm_material material = czm_getDefaultMaterial(materialInput);
                float side = abs(materialInput.st.t - 0.5) * 2.0;
                material.diffuse = vec3(0.0);
                material.emission = color.rgb;
                material.alpha = color.a * pow(materialInput.st.s, 1.6) * (1.0 - side * side);
                return material;
            }`,
    },
});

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
            // Render hanya saat kamera atau data berubah, atau saat gerak halus menyala.
            requestRenderMode: true, maximumRenderTimeChange: Infinity,
        });
        // Pengelompokan entity bawaan Cesium (tidak dipakai di sini) membaca heading tiap
        // frame. Pembulatannya menggeser kamera terkunci, lalu Cesium merender terus.
        // Properti ini internal: periksa lagi saat versi Cesium dinaikkan.
        this.viewer.dataSourceDisplay.defaultDataSource.clustering._removeEventListener?.();
        this.earth = new Earth(this.viewer);
        const { primitives } = this.viewer.scene;
        const points = primitives.add(new PointPrimitiveCollection());
        const lines = primitives.add(new PolylineCollection());
        this.positions = new Map();   // id satelit atau situs -> Cartesian3 yang tampil
        this.motion = new Motion();
        this.lastFrame = 0;

        this.points = new Pool(
            (id, s) => {
                const p = points.add({ id: s.pickId });
                this.#stylePoint(p, s);
                return p;
            },
            (p, s) => this.#stylePoint(p, s),
            p => points.remove(p));
        // Garis punya `ends` (dua id yang bisa bergerak), `trail` (id satelit),
        // atau `positions` yang tetap.
        this.lines = new Pool(
            (id, s) => ({
                ...s,
                line: lines.add({
                    positions: this.#path(s), width: s.width, arcType: ArcType.NONE,
                    material: Material.fromType(s.type, s.uniforms),
                }),
            }),
            (item, s) => {
                Object.assign(item, s);
                item.line.positions = this.#path(s);
                Object.assign(item.line.material.uniforms, s.uniforms);
            },
            item => lines.remove(item.line));
        this.models = new Pool(
            (id, s) => {
                const item = { ...s, model: null, removed: false };
                Model.fromGltfAsync({
                    url: `./models/${s.file}.glb`, id: s.pickId,
                    minimumPixelSize: s.size, modelMatrix: this.#frame(s.satId),
                }).then(model => {
                    if (item.removed) { model.destroy(); return; }
                    item.model = primitives.add(model);
                    this.#placeModel(item);
                    this.viewer.scene.requestRender();
                }, error => console.warn(`Model ${s.file} gagal dimuat:`, error.message));
                return item;
            },
            (item, s) => { Object.assign(item, s); this.#placeModel(item); },
            item => {
                item.removed = true;
                if (item.model) primitives.remove(item.model);
            });
        requestAnimationFrame(now => this.#frameLoop(now));
    }

    setSmooth(on) { this.motion.smooth = on; }

    #stylePoint(p, s) {
        p.position = s.position;
        p.pixelSize = s.size;
        p.color = s.color;
        p.outlineColor = s.outlineColor ?? Color.BLACK;
        p.outlineWidth = s.outline ?? 2;
    }

    #path({ ends, trail, positions }) {
        if (ends) return ends.map(id => this.positions.get(id));
        if (trail) {
            return [...this.motion.trail(trail, performance.now()).map(inSpace), this.positions.get(trail)];
        }
        return positions;
    }

    #frame(satId) {
        // Sumbu maju model adalah timur pada heading 0; arah gerak dihitung dari utara.
        const heading = CMath.toRadians((this.motion.heading(satId) ?? 45) - 90);
        return Transforms.headingPitchRollToFixedFrame(
            this.positions.get(satId), new HeadingPitchRoll(heading, 0, 0));
    }

    #placeModel(item) {
        if (!item.model) return;
        item.model.modelMatrix = this.#frame(item.satId);
        item.model.minimumPixelSize = item.size;
    }

    // Antara dua tick hanya posisi dan pulsa yang ditulis ulang, paling cepat
    // sekali per FRAME_MS. Tab yang tersembunyi tidak memanggil fungsi ini.
    #frameLoop(now) {
        requestAnimationFrame(next => this.#frameLoop(next));
        if (!this.motion.smooth || now - this.lastFrame < FRAME_MS) return;
        const moving = this.motion.moving(now);
        const flows = [...this.lines.items.values()].filter(i => i.type === 'SimFlow');
        if (!moving && !flows.length) return;
        this.lastFrame = now;
        for (const { line } of flows) line.material.uniforms.time = (now / 1400) % 1;
        if (moving) this.#move(now);
        this.viewer.scene.requestRender();
    }

    #move(now) {
        for (const id of this.motion.tracks.keys()) {
            const position = inSpace(this.motion.at(id, now));
            this.positions.set(id, position);
            const point = this.points.items.get(`sat:${id}`);
            if (point) point.position = position;
        }
        for (const item of this.models.items.values()) this.#placeModel(item);
        for (const item of this.lines.items.values()) {
            if (item.ends || item.trail) item.line.positions = this.#path(item);
        }
    }

    update(model, layers, selected = null) {
        const now = performance.now();
        this.motion.update(model.sats, now);
        this.earth.tick();
        this.positions.clear();
        for (const id of this.motion.tracks.keys()) this.positions.set(id, inSpace(this.motion.at(id, now)));
        this.#sites(model);
        this.#satellites(model, layers, selected);
        this.#links(model, layers);
        this.points.sweep();
        this.lines.sweep();
        this.models.sweep();
        this.viewer.scene.requestRender();
    }

    #line(id, type, spec, color, width, uniforms = {}) {
        this.lines.set(id, { ...spec, type, width, uniforms: { color, ...uniforms } });
    }

    #flow(id, a, b, color, width) {
        const km = Cartesian3.distance(this.positions.get(a), this.positions.get(b)) / 1000;
        this.#line(id, 'SimFlow', { ends: [a, b] }, color, width, { count: Math.max(1, Math.round(km / 350)) });
    }

    #glow(id, ends, color, width, glowPower) {
        this.#line(id, Material.PolylineGlowType, { ends }, color, width, { glowPower, taperPower: 1 });
    }

    #dash(id, spec, color, width, dashLength) {
        this.#line(id, Material.PolylineDashType, spec, color, width,
            { gapColor: Color.TRANSPARENT, dashLength, dashPattern: 255 });
    }

    #sites(model) {
        const dot = (site, color, size = 11) => {
            const position = ground(site);
            this.positions.set(site.id, position);
            this.points.set(`site:${site.id}`, {
                position, size, color: css(color), outlineColor: Color.WHITE, outline: 2,
            });
            this.points.set(`halo:${site.id}`, {
                position, size: size + 13, color: css(color, 0.18), outlineColor: css(color, 0.55), outline: 1,
            });
        };
        model.terminals.forEach(t => dot(t, terminalColors(t.index).ground, 12));
        model.gateways.forEach(g => dot(g, COLORS.egress));
        model.pops.forEach(p => dot(p, COLORS.pop, 9));

        // Serat optik: tiap gateway ke PoP-nya, lalu PoP ke PoP.
        const fiber = (a, b) => {
            if (!a || !b || (a.lat === b.lat && a.lon === b.lon)) return;
            this.#dash(`fiber:${a.id}:${b.id}`, { positions: surfaceLine(a, b) }, css(COLORS.pop, 0.75), 2, 14);
        };
        model.pops.forEach((p, i) => {
            fiber(model.gateways[i], p);
            if (i > 0) fiber(model.pops[i - 1], p);
        });
    }

    #satellites(model, layers, selected) {
        for (const sat of Object.values(model.sats)) {
            const [role] = satRoles(model, sat.id);
            const chosen = sat.id === selected;
            if (!role && !chosen && !layers.idleSats) continue;
            const color = role ? roleColor(role) : COLORS.idle;
            const { file, size } = modelFor(sat.version);
            const pickId = { satId: sat.id };
            // Berkas ikut dalam id: slot yang berganti versi mendapat model baru.
            this.models.set(`sat:${sat.id}:${file}`, {
                satId: sat.id, pickId, file, size: size * (chosen ? 1.5 : role ? 1.15 : 1),
            });
            // Lingkaran peran. Untuk satelit idle hanya titik kecil di badan
            // model, yang tetap terlihat bila model gagal dimuat.
            this.points.set(`sat:${sat.id}`, role || chosen
                ? { pickId, position: this.positions.get(sat.id), size: size + (chosen ? 34 : 12),
                    color: css(color, 0.14), outlineColor: css(chosen && !role ? '#ffffff' : color, 0.95), outline: 2 }
                : { pickId, position: this.positions.get(sat.id), size: 5, color: css('#dfe8f2', 0.9), outline: 0 });
            if (layers.trails) {
                this.#line(`trail:${sat.id}`, 'SimTrail', { trail: sat.id },
                    css(role ? color : '#a9c8ff', role ? 0.85 : 0.45), role ? 4 : 3);
            }
            if (chosen) {
                this.#line('coverage', Material.ColorType, { positions: coverageRing(sat) },
                    css('#ffffff', 0.8), 2);
                this.#dash('nadir', { positions: [ground(sat), inSpace(sat)] }, css('#ffffff', 0.5), 1.5, 10);
            }
        }
    }

    #links(model, layers) {
        const dead = new Set(model.deadLinks.map(([a, b]) => linkKey(a, b)));
        const both = (a, b) => model.sats[a] && model.sats[b];
        if (layers.islIdle) {
            for (const [a, b] of model.links) {
                if (!both(a, b) || dead.has(linkKey(a, b))) continue;
                this.#line(`isl:${linkKey(a, b)}`, Material.ColorType, { ends: [a, b] }, css(COLORS.isl, 0.42), 1.5);
            }
        }
        for (const [a, b] of model.deadLinks) {
            if (both(a, b)) {
                this.#dash(`dead:${linkKey(a, b)}`, { ends: [a, b] }, css(COLORS.dead, 0.95), 3, 12);
            }
        }
        for (const t of model.terminals) {
            const color = terminalColors(t.index);
            const down = model.sats[t.egress] && t.gateway && this.positions.has(t.gateway);
            if (layers.signals) {
                if (t.ingressOnMap) this.#flow(`up:${t.id}`, t.id, t.ingress, css(color.accent, 0.95), 8);
                if (down) this.#glow(`gw:${t.gateway}:${t.egress}`, [t.gateway, t.egress], css(COLORS.egress, 0.8), 14, 0.2);
            }
            if (layers.routes) {
                const width = 10 - t.index % 3 * 2;
                for (let i = 0; i < t.path.length - 1; i++) {
                    const [a, b] = [t.path[i], t.path[i + 1]];
                    if (both(a, b)) this.#flow(`route:${t.id}:${i}`, a, b, css(color.route, 1), width);
                }
                if (down) this.#flow(`down:${t.id}`, t.egress, t.gateway, css(color.route, 0.95), width);
            }
        }
    }
}

export function roleColor(role) {
    if (role.kind === 'ingress') return terminalColors(role.terminal.index).accent;
    if (role.kind === 'egress') return COLORS.egress;
    return COLORS.relay;
}

/** Batas wilayah yang melihat satelit pada elevasi minimum atau lebih (bumi bulat). */
function coverageRing(sat) {
    const elev = CMath.toRadians(MIN_ELEVATION_DEG);
    const angle = Math.acos(EARTH_KM / (EARTH_KM + sat.altKm) * Math.cos(elev)) - elev;
    const [lat, lon] = [CMath.toRadians(sat.lat), CMath.toRadians(sat.lon)];
    const ring = [];
    for (let i = 0; i <= 90; i++) {
        const az = i / 90 * CMath.TWO_PI;
        const y = Math.asin(Math.sin(lat) * Math.cos(angle) + Math.cos(lat) * Math.sin(angle) * Math.cos(az));
        const x = lon + Math.atan2(Math.sin(az) * Math.sin(angle) * Math.cos(lat),
            Math.cos(angle) - Math.sin(lat) * Math.sin(y));
        ring.push(Cartesian3.fromRadians(x, y, 3000));
    }
    return ring;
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
