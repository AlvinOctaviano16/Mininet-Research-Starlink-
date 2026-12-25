import '@fontsource/share-tech-mono';
import '@fontsource/orbitron/400.css';
import '@fontsource/orbitron/700.css';
import 'cesium/Build/Cesium/Widgets/widgets.css';
import './styles.css';
import { ScreenSpaceEventHandler, ScreenSpaceEventType } from 'cesium';
import { apiBase, POLL_MS } from './config.js';
import { ApiClient, startPolling } from './api.js';
import { fromLegacy, keepSites } from './model.js';
import { History, LagMonitor } from './history.js';
import { SatScene } from './scene.js';
import { Labels } from './labels.js';
import { CameraControl } from './camera.js';
import { Panels, renderPopup, renderTooltip } from './panels.js';
import { $ } from './dom.js';

const FAILURES_BEFORE_OFFLINE = 3;

const layers = {};   // diisi dari kotak centang di index.html
const history = new History();
const lag = new LagMonitor();
const client = new ApiClient(apiBase(location.search, import.meta.env));
const scene = new SatScene('cesiumContainer');
const labels = new Labels($('label-overlay'), scene, id => select(id));
const camera = new CameraControl(scene, () => {
    $('btn-free-cam').textContent = camera.free ? '🔒 LOCK CAM' : '🔓 FREE CAM';
    $('btn-free-cam').classList.toggle('active', camera.free);
});
const panels = new Panels();

let model = null;
let failures = 0;
let selected = null;
let unlockedBySelect = false;   // kamera dilepas oleh klik satelit, bukan oleh tombol
let hovered = null;
const mouse = { x: 0, y: 0 };

function render() {
    scene.update(model, layers, selected);
    labels.update(model, layers);
    renderPopup(model, selected);
    renderTooltip(model, hovered, mouse);
}

// Poll lebih cepat dari tick, jadi sebagian besar isinya sama. Yang sama tidak
// digambar ulang.
const fingerprint = m => JSON.stringify([m.time, m.tick, m.radar, m.controller, m.lagging,
    m.terminals, m.links, m.deadLinks, m.deadPorts, m.tickLag, m.events?.at(-1)?.id]);
let shown = null;

function show(next) {
    const key = fingerprint(next);
    if (key === shown) return;
    shown = key;
    model = next;
    history.record(model, Date.now());
    camera.setHome(model);
    panels.update(model, history);
    render();
}

async function tick() {
    let next;
    try {
        next = await client.load();
        failures = 0;
    } catch (error) {
        failures++;
        if (failures < FAILURES_BEFORE_OFFLINE && model) return;
        if (failures <= FAILURES_BEFORE_OFFLINE) console.warn('API tidak terjangkau:', error.message);
        next = fromLegacy({}, { status: 'offline' });
        next.radar.status = 'unreachable';
        next.time = model?.time ?? null;
    }
    next = keepSites(next, model);
    next.lagging = lag.check(next, Date.now());
    show(next);
}

function select(id) {
    if (!model.sats[id]) return;
    selected = id;
    unlockedBySelect ||= !camera.free;
    $('btn-deselect').hidden = false;
    camera.focus(model.sats[id]);
    render();
}

function deselect() {
    selected = null;
    unlockedBySelect = false;
    $('btn-deselect').hidden = true;
    render();
}

for (const box of document.querySelectorAll('[data-layer]')) {
    layers[box.dataset.layer] = box.checked;
    box.addEventListener('change', () => {
        layers[box.dataset.layer] = box.checked;
        $('label-overlay').classList.toggle('labels-hidden', !layers.labels);
        if (model) render();
    });
}
$('label-overlay').classList.toggle('labels-hidden', !layers.labels);
// Pilihan tampilan diingat di browser ini.
const saved = JSON.parse(localStorage.getItem('sim-view') ?? '{}');
const view = {
    style: 'satellite', dayNight: false,
    smooth: !matchMedia('(prefers-reduced-motion: reduce)').matches, ...saved,
};
function applyView() {
    scene.earth.setStyle(view.style);
    scene.earth.setDayNight(view.dayNight);
    scene.setSmooth(view.smooth);
    scene.viewer.scene.requestRender();
}
for (const input of document.querySelectorAll('[data-view]')) {
    const key = input.dataset.view;
    const prop = input.type === 'checkbox' ? 'checked' : 'value';
    input[prop] = view[key];
    input.addEventListener('change', () => {
        view[key] = input[prop];
        localStorage.setItem('sim-view', JSON.stringify(view));
        applyView();
    });
}
applyView();
$('btn-free-cam').addEventListener('click', () => { unlockedBySelect = false; camera.toggle(); });
$('btn-reset-cam').addEventListener('click', () => { deselect(); camera.reset(); });
// Menutup satelit mengembalikan kamera ke keadaan sebelum satelit diklik.
function close() {
    const relock = unlockedBySelect && camera.free;
    deselect();
    if (relock) camera.reset();
}
$('btn-deselect').addEventListener('click', close);
$('sat-info-close').addEventListener('click', close);
$('ho-clear').addEventListener('click', event => {
    event.stopPropagation();
    history.clearHandovers();
    panels.handovers(history);
});

const { canvas } = scene.viewer.scene;
// Garis dan jejak bertemu tepat di satelit dan bisa menutupinya, jadi bila yang
// kena bukan satelit, lapisan di bawahnya ikut diperiksa.
function pickSat(position) {
    const top = scene.viewer.scene.pick(position);
    if (!top || top.id?.satId) return top?.id.satId ?? null;
    return scene.viewer.scene.drillPick(position, 6).find(hit => hit.id?.satId)?.id.satId ?? null;
}
const input = new ScreenSpaceEventHandler(canvas);
input.setInputAction(click => {
    const id = pickSat(click.position);
    if (id) select(id);
}, ScreenSpaceEventType.LEFT_CLICK);
input.setInputAction(move => {
    Object.assign(mouse, { x: move.endPosition.x, y: move.endPosition.y });
    if (!model) return;
    hovered = pickSat(move.endPosition);
    canvas.style.cursor = hovered ? 'pointer' : 'default';
    renderTooltip(model, hovered, mouse);
}, ScreenSpaceEventType.MOUSE_MOVE);
// moveStart, bukan changed: changed membaca heading tiap frame, yang menggeser
// kamera terkunci akibat pembulatan dan memicu render terus-menerus.
scene.viewer.camera.moveStart.addEventListener(() => {
    hovered = null;
    $('hover-tooltip').hidden = true;
});

show(fromLegacy({}, { status: 'offline' }));
startPolling(tick, POLL_MS);

// Dipakai uji browser dan konsol; bukan API publik.
globalThis.__sim = { scene, camera, history, get model() { return model; } };
