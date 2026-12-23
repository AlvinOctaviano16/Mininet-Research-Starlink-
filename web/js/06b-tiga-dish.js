    // ── Mode tiga dish (Dish3 Penang, GS dan PoP Malaysia) ───────
    // Dipanggil 04-api.js bila controller_state.json berisi "tiga_dish".
    // Mode dua dish tidak menyentuh apa pun di file ini.
    const COL_SIG_UT3 = Cesium.Color.fromCssColorString('#ff66cc').withAlpha(0.9);
    let user3Pos = null, gateway2Pos = null;

    function setupTigaDish(lokasi) {
        if (tigaDish) return;
        tigaDish = true;
        const posisi = ([lat, lon]) => Cesium.Cartesian3.fromDegrees(lon, lat, 0);
        userPos     = posisi(lokasi.dish['1']);
        user3Pos    = posisi(lokasi.dish['3']);
        gateway2Pos = posisi(lokasi.gs['2']);
        viewer.entities.getById('user_terminal').position = userPos;

        const titik = (id, position, color) => viewer.entities.add({
            id, position,
            point: { pixelSize: 10, color, outlineColor: Cesium.Color.BLACK, outlineWidth: 2 }
        });
        titik('user_terminal_3', user3Pos, COL_SIG_UT3);
        titik('gateway_2', gateway2Pos, Cesium.Color.ORANGE);

        // Jalur darat antar wilayah: PoP Surabaya → PoP Malaysia
        viewer.entities.add({
            id: 'fiber_pop_pop',
            polyline: {
                positions: [popPos, posisi(lokasi.pop['2'])],
                width: 2.0,
                material: new Cesium.PolylineDashMaterialProperty({
                    color: Cesium.Color.WHITE.withAlpha(0.6), dashLength: 14.0
                }),
                clampToGround: true
            }
        });

        document.querySelectorAll('.hanya-tiga').forEach(el => el.style.display = '');
        document.querySelector('.egress-shared .ut-k').textContent = 'Egress per GS';
        document.getElementById('cs-hops').previousElementSibling.textContent = 'Hops Dish1 / 2 / 3';

        // Kamera mundur agar Sulawesi dan Penang sama-sama terlihat.
        viewer.camera.lookAt(
            Cesium.Cartesian3.fromDegrees(110.0, 0.0, 0),
            new Cesium.HeadingPitchRange(0, Cesium.Math.toRadians(-70), 5200000));
    }
