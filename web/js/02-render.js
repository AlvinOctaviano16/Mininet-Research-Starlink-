function updateHtmlLabels(sats) {
        const overlay = document.getElementById('label-overlay');
        const usedIds = new Set();

        // Update ground labels (User & Gateway)
        const groundEntries = [
            { id: 'user_terminal',   text: 'Dish1 · Bulukumba', cls: 'user',    pos: userPos,    offsetY: 16 },
            { id: 'gateway',         text: 'GS · Makassar',   cls: 'gateway', pos: gatewayPos, offsetY: 16 },
            { id: 'pop',             text: 'PoP · Surabaya',  cls: 'gateway', pos: popPos,     offsetY: 16 },
            { id: 'user_terminal_2', text: 'Dish2 · Pare-Pare', cls: 'user2',   pos: user2Pos,   offsetY: 16 }
        ];
        if (tigaDish) {
            groundEntries[0].text = 'Dish1 · Gowa';
            groundEntries[0].pos  = userPos;
            groundEntries.push(
                { id: 'user_terminal_3', text: 'Dish3 · Penang',     cls: 'user3',   pos: user3Pos,    offsetY: 16 },
                { id: 'gateway_2',       text: 'GS+PoP · Malaysia',  cls: 'gateway', pos: gateway2Pos, offsetY: 16 });
        }
        for (const g of groundEntries) {
            const screenPos = Cesium.SceneTransforms.wgs84ToWindowCoordinates(viewer.scene, g.pos);
            if (!screenPos) continue;

            let el = document.getElementById('html-label-' + g.id);
            if (!el) {
                el = document.createElement('div');
                el.id = 'html-label-' + g.id;
                el.className = 'ground-label ' + g.cls;
                overlay.appendChild(el);
            }
            el.textContent = g.text;
            el.style.left = screenPos.x + 'px';
            el.style.top  = (screenPos.y + g.offsetY) + 'px';
            usedIds.add('html-label-' + g.id);
        }

        // Update satellite labels
        for (const [s_id, sat] of Object.entries(sats)) {
            const traj    = sat.trajectory[0];
            const satPos  = Cesium.Cartesian3.fromDegrees(traj.longitude, traj.latitude, traj.altitude_km * 1000);
            const screenPos = Cesium.SceneTransforms.wgs84ToWindowCoordinates(viewer.scene, satPos);
            if (!screenPos) continue;

            const isIngress    = ctrlOnline && s_id === ingressId;
            const isEgress     = ctrlOnline && s_id === egressId;
            const isIngressUt2 = ctrlOnline && s_id === ingressUt2Id && !isIngress && !isEgress;
            const isIngressUt3 = ctrlOnline && s_id === ingressUt3Id;
            const isRelay      = ctrlOnline &&
                (activeRoute.includes(s_id) || activeRouteUt2.includes(s_id) ||
                 activeRouteUt3.includes(s_id)) &&
                !isIngress && !isEgress && !isIngressUt2 && !isIngressUt3;

            let cls = 'sat-label';
            let role = '';
            if (isIngress)         { cls += ' ingress';     role = 'IN·DISH1'; }
            else if (isEgress)     { cls += ' egress';      role = 'EGRESS'; }
            else if (isIngressUt2) { cls += ' ingress-ut2'; role = 'IN·DISH2'; }
            else if (isIngressUt3) { cls += ' ingress-ut3'; role = 'IN·DISH3'; }
            else if (isRelay)      { cls += ' relay';       role = 'RELAY';  }

            const elId = 'html-label-' + s_id;
            let el = document.getElementById(elId);
            if (!el) {
                el = document.createElement('div');
                el.id = elId;
                el.onclick = () => focusOnSatellite(s_id);
                overlay.appendChild(el);
            }
            el.className = cls;
            el.innerHTML = `
                <span class="sat-id">${s_id}</span>
                <span class="sat-elev">${elevasiSat(traj).toFixed(1)}°</span>
                ${role ? `<span class="sat-role">${role}</span>` : ''}
            `;
            el.style.left = screenPos.x + 'px';
            el.style.top  = screenPos.y + 'px';
            usedIds.add(elId);
        }

        // Remove labels untuk entity yang tidak ada lagi
        Array.from(overlay.children).forEach(child => {
            if (!usedIds.has(child.id)) {
                child.remove();
            }
        });
    }

    // ── QH1 FIX: Guard flag untuk mencegah concurrent fetchAPI ───
    // MASALAH LAMA: setInterval(fetchAPI, 1000) tidak peduli apakah
    // eksekusi sebelumnya sudah selesai. Jika fetch + render > 1 detik,
    // dua instance fetchAPI berjalan bersamaan dan clearEntities()
    // dipanggil dua kali → entity orphan atau double render di CesiumJS.
    //
    // SOLUSI: Flag isFetching memastikan hanya satu instance yang
    // berjalan di satu waktu. Interval berikutnya dijadwalkan via
    // setTimeout rekursif di akhir fetchAPI — setelah eksekusi selesai.
    let isFetching = false;
    // ─────────────────────────────────────────────────────────────

    // ── Color helpers ─────────────────────────────────────────────
    const COL_INGRESS    = Cesium.Color.fromCssColorString('#ff3333');
    const COL_EGRESS     = Cesium.Color.fromCssColorString('#ff8800');
    const COL_RELAY      = Cesium.Color.fromCssColorString('#ffee00');
    const COL_IDLE       = Cesium.Color.fromCssColorString('#888888');
    const COL_SIG_USER   = Cesium.Color.fromCssColorString('#ff3333').withAlpha(0.9);
    const COL_SIG_GW     = Cesium.Color.fromCssColorString('#ff8800').withAlpha(0.9);
    const COL_ISL_IDLE   = Cesium.Color.fromCssColorString('#44aaff').withAlpha(0.55);
    const COL_ISL_ACTIVE = Cesium.Color.fromCssColorString('#ffee00').withAlpha(0.95);
    const COL_ISL_DEAD   = Cesium.Color.fromCssColorString('#ff0000').withAlpha(0.85);
    const COL_SIG_UT2    = Cesium.Color.fromCssColorString('#44ddff').withAlpha(0.9);

    // ── QH3 FIX: ISL threshold disesuaikan dengan controller ─────
    // MASALAH LAMA: HTML pakai 2000km, controller pakai 2500km.
    // Link 2000-2500km bisa dipakai routing tapi tidak divisualisasikan
    // → rute aktif tidak muncul glow kuning di peta.
    // SOLUSI: Samakan threshold dengan nilai di controller.py
    const ISL_MAX_DISTANCE_KM = 2500;
    // ─────────────────────────────────────────────────────────────

    // ── Remove helpers ────────────────────────────────────────────
    function clearEntities(arr) {
        arr.forEach(e => viewer.entities.remove(e));
        arr.length = 0;
    }

    // ── Signal polyline ───────────────────────────────────────────
    function makeSignalLine(fromPos, toPos, color, width = 1.8) {
        const mid = Cesium.Cartesian3.lerp(fromPos, toPos, 0.5, new Cesium.Cartesian3());
        const midGeo = Cesium.Cartographic.fromCartesian(mid);
        midGeo.height += 20000;
        const midLifted = Cesium.Cartographic.toCartesian(midGeo);

        return viewer.entities.add({
            polyline: {
                positions: [fromPos, midLifted, toPos],
                width,
                material: new Cesium.PolylineGlowMaterialProperty({ glowPower: 0.3, color }),
                clampToGround: false,
                arcType: Cesium.ArcType.NONE
            }
        });
    }

    // ── ISL idle polyline ─────────────────────────────────────────
    function makeIslLine(posA, posB) {
        return viewer.entities.add({
            polyline: {
                positions: [posA, posB],
                width: 2.0,
                material: new Cesium.PolylineGlowMaterialProperty({
                    glowPower: 0.25,
                    color: COL_ISL_IDLE
                }),
                clampToGround: false,
                arcType: Cesium.ArcType.NONE
            }
        });
    }

    // ── ISL aktif (rute Dynamic Routing) ─────────────────────────
    function makeActiveIslLine(posA, posB) {
        return viewer.entities.add({
            polyline: {
                positions: [posA, posB],
                width: 6.0,
                material: new Cesium.PolylineGlowMaterialProperty({
                    glowPower: 0.55,
                    taperPower: 1.0,
                    color: COL_ISL_ACTIVE
                }),
                clampToGround: false,
                arcType: Cesium.ArcType.NONE
            }
        });
    }

    // ── ISL aktif UT2 (rute Dynamic Routing UT2→GW) ──────────────
    function makeActiveIslLineUT2(posA, posB, warna = '#44ddff') {
        return viewer.entities.add({
            polyline: {
                positions: [posA, posB],
                width: 5.0,
                material: new Cesium.PolylineGlowMaterialProperty({
                    glowPower: 0.45,
                    taperPower: 1.0,
                    color: Cesium.Color.fromCssColorString(warna).withAlpha(0.90)
                }),
                clampToGround: false,
                arcType: Cesium.ArcType.NONE
            }
        });
    }

    // ── Garis downlink egress → Gateway (lengkapi rantai rute) ────
    // Menghubungkan satelit egress ke Gateway di tanah, melengkapi
    // visualisasi rute: UT → ingress → [ISL] → egress → GW.
    // width & glow disamakan dengan rute agar terbaca satu kesatuan.
    function makeEgressDownlink(satPos, color, width, keGs = gatewayPos) {
        const mid = Cesium.Cartesian3.lerp(satPos, keGs, 0.5, new Cesium.Cartesian3());
        const midGeo = Cesium.Cartographic.fromCartesian(mid);
        midGeo.height += 20000;
        const midLifted = Cesium.Cartographic.toCartesian(midGeo);
        return viewer.entities.add({
            polyline: {
                positions: [satPos, midLifted, keGs],
                width,
                material: new Cesium.PolylineGlowMaterialProperty({
                    glowPower: 0.4, taperPower: 1.0, color
                }),
                clampToGround: false,
                arcType: Cesium.ArcType.NONE
            }
        });
    }

    // ── ISL dead (putus) ──────────────────────────────────────────
    function makeDeadIslLine(posA, posB) {
        return viewer.entities.add({
            polyline: {
                positions: [posA, posB],
                width: 2.5,
                material: new Cesium.PolylineDashMaterialProperty({
                    color: COL_ISL_DEAD,
                    dashLength: 12.0,
                    dashPattern: 255
                }),
                clampToGround: false,
                arcType: Cesium.ArcType.NONE
            }
        });
    }

    // ── Update UI teks ────────────────────────────────────────────