import { BoundingSphere, Cartesian3, HeadingPitchRange, Math as CMath, Matrix4 } from 'cesium';
import { distanceKm } from './model.js';

const SETTLE_MS = 3000;   // lama inersia kamera setelah input terakhir

/** Tampilan awal yang memuat semua terminal dan gateway. */
export function homeView(model) {
    const sites = [...model.terminals, ...model.gateways];
    let spread = 0;
    for (const a of sites) for (const b of sites) spread = Math.max(spread, distanceKm(a, b));
    if (spread < 600) return { lat: -5.20, lon: 119.46, pitch: -58, range: 2500000 };
    const mid = key => {
        const v = sites.map(s => s[key]);
        return (Math.min(...v) + Math.max(...v)) / 2;
    };
    return { lat: mid('lat'), lon: mid('lon'), pitch: -70, range: spread * 2200 };
}

export class CameraControl {
    constructor(satScene, onChange) {
        this.camera = satScene.viewer.camera;
        this.scene = satScene;
        this.free = false;
        this.view = null;
        this.onChange = onChange;
        // Pemeriksaan tabrakan dengan bumi menghitung ulang posisi kamera terkunci
        // tiap frame. Pembulatannya terbaca sebagai gerakan dan memicu render terus,
        // jadi saat terkunci pemeriksaan hanya menyala selama pengguna menggerakkan kamera.
        this.controller = satScene.viewer.scene.screenSpaceCameraController;
        for (const type of ['pointerdown', 'pointermove', 'wheel']) {
            satScene.viewer.canvas.addEventListener(type, event => {
                if (type !== 'pointermove' || event.buttons) this.#guard();
            }, { capture: true, passive: true });
        }
    }

    #guard() {
        this.controller.enableCollisionDetection = true;
        clearTimeout(this.settle);
        this.settle = setTimeout(() => {
            this.controller.enableCollisionDetection = this.free;
        }, SETTLE_MS);
    }

    /** Pasang tampilan awal, dan ulangi hanya bila susunan lokasi berubah. */
    setHome(model) {
        const view = homeView(model);
        if (this.view && JSON.stringify(view) === JSON.stringify(this.view)) return;
        this.view = view;
        if (!this.free) this.#lock();
    }

    #target() {
        const { lat, lon, pitch, range } = this.view;
        return [Cartesian3.fromDegrees(lon, lat, 0), new HeadingPitchRange(0, CMath.toRadians(pitch), range)];
    }

    #lock() {
        this.camera.lookAt(...this.#target());
        this.free = false;
        this.controller.enableCollisionDetection = false;
        this.onChange();
    }

    #unlock() {
        this.camera.cancelFlight();
        this.camera.lookAtTransform(Matrix4.IDENTITY);
        this.free = true;
        this.controller.enableCollisionDetection = true;
        this.onChange();
    }

    toggle() { if (this.free) this.reset(); else this.#unlock(); }

    reset() {
        this.#unlock();
        const [center, offset] = this.#target();
        this.camera.flyToBoundingSphere(new BoundingSphere(center, 0), {
            offset, duration: 1.5, complete: () => this.#lock(),
        });
        this.free = false;
        this.onChange();
    }

    focus(sat) {
        this.#unlock();
        const center = Cartesian3.fromDegrees(sat.lon, sat.lat, sat.altKm * 1000);
        this.camera.flyToBoundingSphere(new BoundingSphere(center, 0), {
            offset: new HeadingPitchRange(0, CMath.toRadians(-60), 900000), duration: 1,
        });
    }
}
