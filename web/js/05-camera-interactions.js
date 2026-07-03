let freeCamMode     = false;
    let selectedSatId   = null;
    let followSatellite = false;

    // ── Unlock camera dari lookAt ────────────────────────────────
    function toggleFreeCam() {
        freeCamMode = !freeCamMode;
        const btn = document.getElementById('btn-free-cam');
        if (freeCamMode) {
            // Unlock: simpan posisi saat ini lalu reset lookAtTransform
            viewer.camera.lookAtTransform(Cesium.Matrix4.IDENTITY);
            btn.textContent = '🔒 LOCK CAM';
            btn.classList.add('active');
        } else {
            resetCamera();
            btn.textContent = '🔓 FREE CAM';
            btn.classList.remove('active');
        }
    }

    // ── Reset kamera ke posisi default ────────────────────────────
    function resetCamera() {
        freeCamMode     = false;
        selectedSatId   = null;
        followSatellite = false;
        document.getElementById('btn-free-cam').textContent = '🔓 FREE CAM';
        document.getElementById('btn-free-cam').classList.remove('active');
        document.getElementById('btn-deselect').style.display = 'none';
        document.getElementById('sat-info-popup').style.display = 'none';

        viewer.camera.flyTo({
            destination: Cesium.Cartesian3.fromDegrees(119.46, -5.20, 1650000),
            orientation: {
                heading: Cesium.Math.toRadians(0),
                pitch: Cesium.Math.toRadians(-52),
                roll: 0.0
            },
            duration: 1.5
        });
    }

    // ── Deselect satelit ─────────────────────────────────────────
    function deselectSatellite() {
        selectedSatId   = null;
        followSatellite = false;
        document.getElementById('btn-deselect').style.display = 'none';
        document.getElementById('sat-info-popup').style.display = 'none';
    }

    // ── Fokus ke satelit tertentu ─────────────────────────────────
    function focusOnSatellite(satId) {
        selectedSatId   = satId;
        followSatellite = true;
        freeCamMode     = true;

        document.getElementById('btn-free-cam').textContent = '🔒 LOCK CAM';
        document.getElementById('btn-free-cam').classList.add('active');
        document.getElementById('btn-deselect').style.display = 'block';

        // Fly ke satelit
        const entity = viewer.entities.getById(satId + '_sat');
        if (entity && entity.position) {
            const pos = entity.position.getValue(Cesium.JulianDate.now());
            if (pos) {
                viewer.camera.flyTo({
                    destination: Cesium.Cartesian3.fromDegrees(
                        Cesium.Math.toDegrees(Cesium.Cartographic.fromCartesian(pos).longitude),
                        Cesium.Math.toDegrees(Cesium.Cartographic.fromCartesian(pos).latitude),
                        Cesium.Cartographic.fromCartesian(pos).height + 200000
                    ),
                    orientation: {
                        heading: 0,
                        pitch: Cesium.Math.toRadians(-60),
                        roll: 0
                    },
                    duration: 1.0
                });
            }
        }
    }

    // ── Update popup info ────────────────────────────────────────
    function updateSatInfoPopup(satId, sats) {
        if (!satId || !sats[satId]) {
            document.getElementById('sat-info-popup').style.display = 'none';
            return;
        }

        const sat  = sats[satId];
        const traj = sat.trajectory[0];
        const popup = document.getElementById('sat-info-popup');

        // Hitung ISL aktif untuk satelit ini
        const islCount = activeIslEdges.filter(
            ([a, b]) => a === satId || b === satId
        ).length;

        // Tentukan peran
        let role = 'Idle';
        if (satId === ingressId && satId === egressId) role = 'Bent-Pipe';
        else if (satId === ingressId) role = 'Ingress';
        else if (satId === egressId)  role = 'Egress';
        else if (activeRoute.includes(satId)) role = 'Relay';

        document.getElementById('si-slot').textContent      = satId.toUpperCase();
        document.getElementById('si-name').textContent       = sat.name;
        document.getElementById('si-elev').textContent       = traj.elevation_deg.toFixed(2) + '°';
        document.getElementById('si-alt').textContent        = traj.altitude_km.toFixed(1) + ' km';
        document.getElementById('si-dist-user').textContent  = traj.distance_user_km.toFixed(1) + ' km';
        document.getElementById('si-dist-gw').textContent    = traj.distance_gw_km.toFixed(1) + ' km';
        document.getElementById('si-isl-count').textContent  = islCount + ' link';
        document.getElementById('si-role').textContent       = role;

        const roleEl = document.getElementById('si-role');
        roleEl.style.color = role === 'Ingress' ? '#ff4444' :
                             role === 'Egress'  ? '#ff8800' :
                             role === 'Relay'   ? '#ffee00' :
                             role === 'Bent-Pipe' ? '#ffdd00' : '#888';

        popup.style.display = 'block';
    }

    // ── Klik handler pada viewer ──────────────────────────────────
    const handler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas);
    handler.setInputAction(function(click) {
        const picked = viewer.scene.pick(click.position);
        if (Cesium.defined(picked) && picked.id && picked.id.id) {
            const entityId = picked.id.id;
            if (entityId.endsWith('_sat')) {
                const satId = entityId.replace('_sat', '');
                focusOnSatellite(satId);
            }
        }
    }, Cesium.ScreenSpaceEventType.LEFT_CLICK);

    // ── Hover tooltip: deteksi satelit di bawah kursor ───────────
    // MOUSE_MOVE picking. Saat kursor di atas titik satelit, simpan
    // ID-nya (hoveredSatId) lalu render. Render dipisah agar bisa
    // dipanggil ulang tiap tick → tooltip live update walau kursor diam.
    const tooltipEl = document.getElementById('hover-tooltip');
    let hoveredSatId = null;
    let lastMouseX = 0, lastMouseY = 0;

    function renderHoverTooltip() {
        const sats = window._lastSatsData;
        if (!hoveredSatId || !sats || !sats[hoveredSatId]) {
            tooltipEl.style.display = 'none';
            return;
        }
        const sat  = sats[hoveredSatId];
        const traj = sat.trajectory[0];
        const info = satRoleInfo(hoveredSatId);
        const islCount = activeIslEdges.filter(([a, b]) => a === hoveredSatId || b === hoveredSatId).length;

        document.getElementById('ht-id').textContent       = hoveredSatId.toUpperCase();
        document.getElementById('ht-name').textContent     = sat.name;
        document.getElementById('ht-dot').style.color      = info.color;
        document.getElementById('ht-dot').style.background = info.color;
        const roleEl = document.getElementById('ht-role');
        roleEl.textContent      = info.role;
        roleEl.style.background  = info.color + '33';
        roleEl.style.color       = info.color;
        document.getElementById('ht-elev').textContent      = traj.elevation_deg.toFixed(2) + '°';
        document.getElementById('ht-alt').textContent       = traj.altitude_km.toFixed(1) + ' km';
        document.getElementById('ht-dist-user').textContent = traj.distance_user_km.toFixed(1) + ' km';
        document.getElementById('ht-dist-gw').textContent   = traj.distance_gw_km.toFixed(1) + ' km';
        document.getElementById('ht-isl').textContent       = islCount + ' link';
        const pct = Math.max(0, Math.min(100, ((traj.elevation_deg - 25) / 65) * 100));
        document.getElementById('ht-elev-fill').style.width = pct + '%';

        tooltipEl.style.display = 'block';
        const pad = 16;
        const tw = tooltipEl.offsetWidth, th = tooltipEl.offsetHeight;
        let x = lastMouseX + pad, y = lastMouseY + pad;
        if (x + tw > window.innerWidth)  x = lastMouseX - tw - pad;
        if (y + th > window.innerHeight) y = lastMouseY - th - pad;
        tooltipEl.style.left = x + 'px';
        tooltipEl.style.top  = y + 'px';
    }

    handler.setInputAction(function(movement) {
        lastMouseX = movement.endPosition.x;
        lastMouseY = movement.endPosition.y;
        const sats = window._lastSatsData;
        if (!sats) { hoveredSatId = null; tooltipEl.style.display = 'none'; return; }

        const picked = viewer.scene.pick(movement.endPosition);
        let satId = null;
        if (Cesium.defined(picked) && picked.id && picked.id.id &&
                picked.id.id.endsWith('_sat')) {
            satId = picked.id.id.replace('_sat', '');
        }
        hoveredSatId = (satId && sats[satId]) ? satId : null;
        viewer.scene.canvas.style.cursor = hoveredSatId ? 'pointer' : 'default';
        renderHoverTooltip();
    }, Cesium.ScreenSpaceEventType.MOUSE_MOVE);

    // Sembunyikan tooltip + lepas hover saat kamera digerakkan.
    viewer.camera.changed.addEventListener(() => {
        hoveredSatId = null;
        tooltipEl.style.display = 'none';
    });

    viewer.scene.preRender.addEventListener(() => {
        const sats = window._lastSatsData;
        if (sats) {
            updateHtmlLabels(sats);
        }
    });

    // ── QH1 FIX: Mulai dengan satu panggilan langsung ────────────
    // SEBELUM: setInterval(fetchAPI, 1000) + fetchAPI()
    //   → dua panggilan tidak terkoordinasi, bisa overlap
    // SESUDAH: fetchAPI() tunggal, lalu setTimeout rekursif di dalam
    //   → dijamin sequential, tidak pernah overlap

    // ── Collapsible panels ───────────────────────────────────────