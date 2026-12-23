import { defineConfig } from 'vite';
import { viteStaticCopy } from 'vite-plugin-static-copy';

// Aset runtime CesiumJS (worker, tekstur, widget) disajikan dari /cesium
// supaya dashboard tidak bergantung pada CDN.
const cesiumBuild = 'node_modules/cesium/Build/Cesium';

export default defineConfig({
    base: './',
    define: { CESIUM_BASE_URL: JSON.stringify('./cesium/') },
    plugins: [
        viteStaticCopy({
            targets: ['Assets', 'ThirdParty', 'Widgets', 'Workers'].map(dir => ({
                src: `${cesiumBuild}/${dir}/**/*`,
                dest: 'cesium',
                rename: { stripBase: 4 },
            })),
        }),
    ],
    server: { host: '127.0.0.1', port: 3000 },
    preview: { host: '127.0.0.1', port: 3000 },
    build: { chunkSizeWarningLimit: 6000 },
    test: { include: ['test/**/*.test.js'] },
});
