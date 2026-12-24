// Membuat public/models/*.glb: model satelit sederhana per versi.
//   node scripts/build-models.mjs
// Bentuknya ILUSTRASI agar versi mudah dibedakan (satu panel surya untuk v1.5,
// dua untuk v2 mini dan v3), bukan gambar teknik. Bayangan ditulis di warna
// vertex (material unlit) supaya satelit tetap terbaca di sisi malam.
import { mkdirSync, writeFileSync } from 'node:fs';

const SILVER = '#c9d3dd', BUS = '#f2f5f8', DARK = '#39434f', CELL = '#2f6fe0', GOLD = '#d9a441';
const linear = hex => [1, 3, 5].map(i => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
});

/** Kotak: pusat dan ukuran dalam (maju, kiri, atas), meter. */
const box = (center, size, color) => ({ center, size, color });

function panel(side, start, length, width, cells) {
    const mid = side * (start + length / 2);
    const parts = [
        box([0, side * start / 2, 0], [0.35, start, 0.2], SILVER),
        box([0, mid, 0], [width, length, 0.08], SILVER),
    ];
    const step = length / cells;
    for (let i = 0; i < cells; i++) for (const row of [-1, 1]) {
        parts.push(box([row * width / 4, side * (start + step * (i + 0.5)), 0],
            [width / 2 - 0.25, step - 0.25, 0.16], CELL));
    }
    return parts;
}

const bus = (length, width) => [
    box([0, 0, 0], [length, width, 0.5], BUS),
    box([0, 0, -0.35], [length * 0.85, width * 0.8, 0.25], DARK),       // antena menghadap bumi
    box([length * 0.3, 0, 0.4], [length * 0.2, width * 0.5, 0.35], GOLD),
];

const MODELS = {
    'v1.5': [...bus(4, 2.6), ...panel(1, 2.2, 9, 3.2, 6)],
    v2mini: [...bus(4.6, 3), ...panel(1, 2.4, 9, 3.8, 5), ...panel(-1, 2.4, 9, 3.8, 5)],
    v3: [...bus(7, 4), ...panel(1, 3, 11, 6, 5), ...panel(-1, 3, 11, 6, 5)],
};

function glb(parts) {
    const pos = [], col = [], idx = [];
    for (const { center, size, color } of parts) {
        for (let axis = 0; axis < 3; axis++) for (const sign of [-1, 1]) {
            const shade = axis < 2 ? 0.45 : sign > 0 ? 1 : 0.7;
            const rgb = linear(color).map(c => c * shade);
            const [u, v] = [(axis + 1) % 3, (axis + 2) % 3];
            const first = pos.length / 3;
            for (const [a, b] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) {
                const p = [...center];
                p[axis] += sign * size[axis] / 2;
                p[u] += a * size[u] / 2;
                p[v] += b * size[v] / 2;
                // (maju, kiri, atas) ke sumbu glTF: x kiri, y atas, z maju.
                pos.push(p[1], p[2], p[0]);
                col.push(...rgb);
            }
            const quad = sign > 0 ? [0, 1, 2, 0, 2, 3] : [0, 2, 1, 0, 3, 2];
            idx.push(...quad.map(i => first + i));
        }
    }
    const count = pos.length / 3;
    const range = pick => [0, 1, 2].map(k => pick(...pos.filter((_, i) => i % 3 === k)));
    const arrays = [new Float32Array(pos), new Float32Array(col), new Uint16Array(idx)];
    let offset = 0;
    const bufferViews = arrays.map((a, i) => {
        const view = { buffer: 0, byteOffset: offset, byteLength: a.byteLength, target: i < 2 ? 34962 : 34963 };
        offset += a.byteLength;
        return view;
    });
    const vec3 = i => ({ bufferView: i, componentType: 5126, count, type: 'VEC3' });
    const json = JSON.stringify({
        asset: { version: '2.0', generator: 'build-models.mjs' },
        scene: 0, scenes: [{ nodes: [0] }], nodes: [{ mesh: 0 }],
        meshes: [{ primitives: [{ attributes: { POSITION: 0, COLOR_0: 1 }, indices: 2, material: 0 }] }],
        extensionsUsed: ['KHR_materials_unlit'],
        materials: [{ extensions: { KHR_materials_unlit: {} } }],
        accessors: [{ ...vec3(0), min: range(Math.min), max: range(Math.max) }, vec3(1),
            { bufferView: 2, componentType: 5123, count: idx.length, type: 'SCALAR' }],
        bufferViews, buffers: [{ byteLength: offset }],
    });
    const pad = (buffer, fill) => Buffer.concat([buffer, Buffer.alloc((4 - buffer.length % 4) % 4, fill)]);
    const chunk = (type, data) => {
        const head = Buffer.alloc(8);
        head.writeUInt32LE(data.length, 0);
        head.write(type, 4, 'latin1');
        return Buffer.concat([head, data]);
    };
    const body = Buffer.concat([
        chunk('JSON', pad(Buffer.from(json), ' ')),
        chunk('BIN\0', pad(Buffer.concat(arrays.map(a => Buffer.from(a.buffer))), 0)),
    ]);
    const header = Buffer.alloc(12);
    header.write('glTF', 0, 'latin1');
    header.writeUInt32LE(2, 4);
    header.writeUInt32LE(12 + body.length, 8);
    return Buffer.concat([header, body]);
}

const out = new URL('../public/models/', import.meta.url);
mkdirSync(out, { recursive: true });
for (const [name, parts] of Object.entries(MODELS)) writeFileSync(new URL(`${name}.glb`, out), glb(parts));
