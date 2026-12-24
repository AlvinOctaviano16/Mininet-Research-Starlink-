// Citra bumi. Gaya "satellite" seluruhnya disajikan lokal, jadi tetap tampil
// tanpa internet. Asal berkas di public/earth/ dijelaskan di README.
import {
    Credit, GeographicTilingScheme, JulianDate, Rectangle,
    SingleTileImageryProvider, UrlTemplateImageryProvider,
} from 'cesium';

const credit = html => new Credit(html, true);   // true: selalu tampil di layar
const WORLD = Rectangle.fromDegrees(-180, -90, 180, 90);

export class Earth {
    constructor(viewer) {
        this.viewer = viewer;
        const layers = viewer.imageryLayers;
        const add = provider => layers.addImageryProvider(provider);
        const single = (url, size, html) => add(new SingleTileImageryProvider({
            url, tileWidth: size[0], tileHeight: size[1], rectangle: WORLD, credit: credit(html),
        }));

        single('./earth/global.jpg', [4096, 2048], 'NASA Blue Marble');
        // Asia Tenggara, sekitar 600 m per piksel.
        this.region = add(new UrlTemplateImageryProvider({
            url: './earth/asean/{z}/{x}/{y}.jpg',
            tilingScheme: new GeographicTilingScheme(),
            rectangle: Rectangle.fromDegrees(94, -12, 128, 10),
            tileWidth: 512, tileHeight: 512, minimumLevel: 3, maximumLevel: 6,
            credit: credit('© ESA WorldCover 2021, modified Copernicus Sentinel data'),
        }));
        this.streets = add(new UrlTemplateImageryProvider({
            url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
            credit: credit('© OpenStreetMap contributors'),
            maximumLevel: 19,
        }));
        this.night = single('./earth/night.jpg', [2048, 1024], 'NASA Black Marble');
        this.night.dayAlpha = 0;
        this.night.nightAlpha = 0.9;
        this.night.brightness = 2.2;

        const { globe } = viewer.scene;
        // Terang-gelap dihitung di semua jarak kamera, bukan hanya dari jauh.
        globe.lightingFadeOutDistance = 0;
        globe.lightingFadeInDistance = 1;
        globe.atmosphereLightIntensity = 5;   // kabut tipis, warna citra tidak pudar
        this.setStyle('satellite');
        this.setDayNight(false);
    }

    /** 'satellite' atau 'streets'. Tile jalan hanya diunduh saat dipilih. */
    setStyle(style) {
        this.streets.show = style === 'streets';
        this.region.show = !this.streets.show;
        this.viewer.scene.requestRender();
    }

    setDayNight(on) {
        this.night.show = on;
        this.viewer.scene.globe.enableLighting = on;
        this.tick();
    }

    /** Posisi matahari mengikuti jam komputer. */
    tick() { this.viewer.clock.currentTime = JulianDate.now(); }
}
