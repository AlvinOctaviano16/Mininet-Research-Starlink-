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