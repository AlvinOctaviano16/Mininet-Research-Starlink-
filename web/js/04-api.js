async function fetchAPI() {
        // ── QH1 FIX: Cegah eksekusi concurrent ───────────────────
        // Jika fetchAPI sebelumnya belum selesai, skip tick ini.
        // Mencegah clearEntities() dipanggil dua kali bersamaan
        // yang menyebabkan entity orphan di CesiumJS.
        if (isFetching) return;
        isFetching = true;
        // ─────────────────────────────────────────────────────────

        try {
            const [satRes, stateRes] = await Promise.all([
                fetch('http://127.0.0.1:8080/api/satellites'),
                fetch('http://127.0.0.1:8080/api/state')
            ]);

            const satData   = await satRes.json();
            const stateData = await stateRes.json();

            if (!satData.satellites) {
                document.getElementById('stat-status').textContent = 'Menunggu data JSON...';
                return;
            }

            tickCount++;
            document.getElementById('tick-num').textContent = tickCount;

            const sats  = satData.satellites;
            window._lastSatsData = sats; 
            const count = Object.keys(sats).length;

            document.getElementById('stat-count').textContent = count;
            document.getElementById('stat-time').textContent  = satData.timestamp_wita || '—';

            if (stateData.status === 'offline' || stateData.status === 'error') {
                ctrlOnline  = false;
                ingressId   = null;
                egressId    = null;
                activeRoute = [];
                deadLinks   = [];
                deadPorts   = [];
                routingMode = 'multi-hop';
                ingressUt2Id   = null;
                egressUt2Id    = null;
                ingressUt3Id   = null;
                egressUt3Id    = null;
                activeRouteUt3 = [];
                ['ut1','ut2','ut3'].forEach(p => {
                    document.getElementById(p+'-ingress').textContent = '—';
                    document.getElementById(p+'-mode').textContent = '—';
                    document.getElementById(p+'-mode').className = 'ut-v';
                    document.getElementById(p+'-path').textContent = '—';
                    document.getElementById(p+'-delay').textContent = '—';
                });
                document.getElementById('hw-egress-shared').textContent = '—';
                ['cs-active','cs-relay','cs-isl','cs-hops'].forEach(id =>
                    document.getElementById(id).textContent = '—');
                activeRouteUt2 = [];
                updateControllerOfflineUI();
                handoverInitialized = false;
                renderHandoverTimeline();
                updateDelayChart(0, 0);
                document.getElementById('stat-dead-links').textContent = '—';
                document.getElementById('hw-dead-row').style.display   = 'none';
            } else {
                ctrlOnline  = true;
                ingressId   = stateData.ingress       || null;
                egressId    = stateData.egress        || null;
                activeRoute = stateData.active_route  || [];
                deadLinks   = stateData.dead_links    || [];
                deadPorts   = stateData.dead_ports    || [];
                routingMode    = stateData.routing_mode     || 'multi-hop';
                activeIslEdges = stateData.active_isl_edges || [];
                ingressUt2Id   = stateData.ingress_ut2      || null;
                egressUt2Id    = stateData.egress_ut2       || null;
                activeRouteUt2 = stateData.active_route_ut2 || [];
                if (stateData.tiga_dish) setupTigaDish(stateData.lokasi);
                ingressUt3Id   = sats[stateData.ingress_ut3] ? stateData.ingress_ut3 : null;
                egressUt3Id    = sats[stateData.egress_ut3]  ? stateData.egress_ut3  : null;
                activeRouteUt3 = (stateData.active_route_ut3 || []).filter(id => sats[id]);

                if (stateData.state_stale) {
                    console.warn('[STALE] Controller state lebih lama dari ephemeris — skip routing data');
                    ingressId   = null;
                    egressId    = null;
                    activeRoute = [];
                }

                if (ingressId && !sats[ingressId]) {
                    console.warn(`[STALE] Ingress ${ingressId} tidak ada di satellites — skip render`);
                    ingressId = null;
                }
                if (egressId && !sats[egressId]) {
                    console.warn(`[STALE] Egress ${egressId} tidak ada di satellites — skip render`);
                    egressId = null;
                }
                activeRoute = activeRoute.filter(id => sats[id]);
                if (ingressUt2Id && !sats[ingressUt2Id]) {
                    console.warn(`[STALE] Ingress UT2 ${ingressUt2Id} tidak ada — skip render`);
                    ingressUt2Id = null;
                }
                activeRouteUt2 = activeRouteUt2.filter(id => sats[id]);

                updateControllerOnlineUI(routingMode);

                const statusEl = document.getElementById('stat-status');
                statusEl.textContent = `Online — ${count} satelit`;
                statusEl.className   = 'stat-value green';

                document.getElementById('stat-dead-links').textContent =
                    deadLinks.length > 0
                        ? `${deadLinks.length / 2} link putus`
                        : 'Semua normal';

                // Judul panel per dish, dengan profil FOV bila aktif
                const tempat = tigaDish
                    ? [['1', 'Gowa'], ['2', 'Pare-Pare'], ['3', 'Penang']]
                    : [['1', 'Bulukumba'], ['2', 'Pare-Pare']];
                for (const [n, place] of tempat) {
                    const profil = (stateData.dish || {})['ut' + n];
                    document.getElementById('ut' + n + '-title').textContent =
                        `▸ Dish${n} · ${place}` +
                        (profil && profil !== 'off' ? ` · FOV ${profil}` : '');
                }

                // ── Routing per-terminal (UT1 & UT2 dipisah) ──────
                fillUT('ut1', ingressId, activeRoute, sats);
                fillUT('ut2', ingressUt2Id, activeRouteUt2, sats,
                       tigaDish ? 'elevation_ut2_deg' : 'elevation_deg');
                if (tigaDish) fillUT('ut3', ingressUt3Id, activeRouteUt3, sats, 'elevation_ut3_deg');
                document.getElementById('hw-egress-shared').innerHTML =
                    egressId && sats[egressId]
                        ? `${egressId} (${sats[egressId].name}) · <span class="hl-white">${sats[egressId].trajectory[0].distance_gw_km.toFixed(0)} km</span>`
                        : '—';
                // Mode tiga dish: egress tidak bersama, satu per ground station.
                if (tigaDish) {
                    const mks = [...new Set([egressId, egressUt2Id].filter(Boolean))].join(', ');
                    document.getElementById('hw-egress-shared').textContent =
                        `Mks: ${mks || '—'} · MY: ${egressUt3Id || '—'}`;
                }

                // ── QH4 FIX: Deduplikasi dead links sebelum render ─
                // MASALAH LAMA: dead_links disimpan dua arah di controller
                // [["s1","s2"], ["s2","s1"]] → makeDeadIslLine dipanggil 2x
                // di posisi yang sama → garis double render.
                // SOLUSI: Filter hanya pasangan unik (a < b secara lexical).
                const uniqueDeadLinks = deadLinks.filter(([a, b]) => a < b);
                // ─────────────────────────────────────────────────

                if (uniqueDeadLinks.length > 0) {
                    document.getElementById('hw-dead-row').style.display = 'flex';
                    document.getElementById('hw-dead').innerHTML =
                        uniqueDeadLinks.map(([a, b]) =>
                            `<span class="hl-red">${a}</span>↔<span class="hl-red">${b}</span>`
                        ).join(', ');
                } else {
                    document.getElementById('hw-dead-row').style.display = 'none';
                }

                // Update deadLinks ke versi deduplikasi untuk render di bawah
                deadLinks = uniqueDeadLinks;
                updateConstellationStats(count);
                if (!stateData.state_stale) detectHandovers();
                renderHandoverTimeline();
                updateDelayChart(
                    calcRouteTotalDelay(sats, activeRoute),
                    calcRouteTotalDelay(sats, activeRouteUt2));
                renderHoverTooltip();
            }

            // ── Remove old dynamic entities ──────────────────────
            clearEntities(satelliteEntities);
            clearEntities(signalEntities);
            clearEntities(islEntities);

            // ── Buat set relay ────────────────────────────────────
            const relaySet = new Set();
            if (ctrlOnline) {
                if (activeRoute.length > 2) {
                    for (let i = 1; i < activeRoute.length - 1; i++) {
                        relaySet.add(activeRoute[i]);
                    }
                }
                if (activeRouteUt2.length > 2) {
                    for (let i = 1; i < activeRouteUt2.length - 1; i++) {
                        relaySet.add(activeRouteUt2[i]);
                    }
                }
                for (let i = 1; i < activeRouteUt3.length - 1; i++) {
                    relaySet.add(activeRouteUt3[i]);
                }
            }

            // ── Build position map ───────────────────────────────
            const posMap = {};

            for (const [s_id, sat] of Object.entries(sats)) {
                const traj       = sat.trajectory[0];
                const lat        = traj.latitude;
                const lon        = traj.longitude;
                const alt_meters = traj.altitude_km * 1000;
                const elev       = elevasiSat(traj).toFixed(1);

                const satPos = Cesium.Cartesian3.fromDegrees(lon, lat, alt_meters);
                posMap[s_id] = satPos;

                const isIngress    = ctrlOnline && s_id === ingressId;
                const isEgress     = ctrlOnline && s_id === egressId;
                const isIngressUt2 = ctrlOnline && s_id === ingressUt2Id && !isIngress && !isEgress;
                const isEgressUt2  = ctrlOnline && s_id === egressUt2Id && !isIngress && !isEgress && !isIngressUt2;
                const isIngressUt3 = ctrlOnline && (s_id === ingressUt3Id || s_id === egressUt3Id);
                const isRelay      = ctrlOnline && relaySet.has(s_id) && !isIngressUt2 && !isEgressUt2;

                let dotColor, dotSize;
                if (isIngress)         { dotColor = COL_INGRESS;  dotSize = 13; }
                else if (isEgress)     { dotColor = COL_EGRESS;   dotSize = 12; }
                else if (isIngressUt2) { dotColor = COL_SIG_UT2;  dotSize = 12; }
                else if (isEgressUt2)  { dotColor = COL_SIG_UT2;  dotSize = 12; }
                else if (isIngressUt3) { dotColor = COL_SIG_UT3;  dotSize = 12; }
                else if (isRelay)      { dotColor = COL_RELAY;    dotSize = 11; }
                else                   { dotColor = COL_IDLE;     dotSize = 7;  }

                let labelText, labelColor, labelBg;

                if (isIngress) {
                    labelText  = `${s_id} (${sat.name})\n${elev}° [INGRESS]`;
                    labelColor = Cesium.Color.fromCssColorString('#ff6666');
                    labelBg    = new Cesium.Color(0.2, 0, 0, 0.82);
                } else if (isEgress) {
                    labelText  = `${s_id} (${sat.name})\n${elev}° [EGRESS]`;
                    labelColor = Cesium.Color.fromCssColorString('#ffbb55');
                    labelBg    = new Cesium.Color(0.15, 0.06, 0, 0.82);
                } else if (isRelay) {
                    labelText  = `${s_id} (${sat.name})\n${elev}° [RELAY]`;
                    labelColor = Cesium.Color.fromCssColorString('#ffee44');
                    labelBg    = LABEL_BG_RELAY;
                } else {
                    labelText  = `${s_id} (${sat.name})\n${elev}°`;
                    labelColor = Cesium.Color.fromCssColorString('#aaaaaa');
                    labelBg    = new Cesium.Color(0, 0.02, 0.06, 0.72);
                }

                const isIdleSat = !isIngress && !isEgress && !isIngressUt2 && !isEgressUt2 &&
                                  !isIngressUt3 && !isRelay;
                const satEntity = viewer.entities.add({
                    id:       s_id + '_sat',
                    position: satPos,
                    show:     !isIdleSat || showIdleSats,
                    point: {
                        pixelSize:    dotSize,
                        color:        dotColor,
                        outlineColor: Cesium.Color.BLACK,
                        outlineWidth: isIngress || isEgress || isRelay ? 2.0 : 1.5
                    }
                });
                satelliteEntities.push(satEntity);
            }

            // ── Garis Sinyal ──────────────────────────────────────
            if (ctrlOnline && showSignals) {
                if (ingressId && posMap[ingressId]) {
                    signalEntities.push(makeSignalLine(userPos, posMap[ingressId], COL_SIG_USER, 5.0));
                }
                if (egressId && posMap[egressId]) {
                    signalEntities.push(makeSignalLine(gatewayPos, posMap[egressId], COL_SIG_GW, 5.0));
                }
                // Sinyal UT2 (Pare-Pare) — biru cyan
                if (ingressUt2Id && posMap[ingressUt2Id]) {
                    signalEntities.push(makeSignalLine(user2Pos, posMap[ingressUt2Id], COL_SIG_UT2, 5.0));
                }
                // Dish3 (Penang) dan downlink ke GS Malaysia
                if (ingressUt3Id && posMap[ingressUt3Id]) {
                    signalEntities.push(makeSignalLine(user3Pos, posMap[ingressUt3Id], COL_SIG_UT3, 5.0));
                }
                if (egressUt3Id && posMap[egressUt3Id]) {
                    signalEntities.push(makeSignalLine(gateway2Pos, posMap[egressUt3Id], COL_SIG_GW, 5.0));
                }
            }

            // ── ISL aktif dari controller (max 3 per satelit) ─────
            // MASALAH LAMA: Loop full mesh menggambar semua link fisik
            // dalam range 2500km (~30 garis) → terlihat seperti jaring kacau.
            // Banyak link tidak digunakan controller karena setiap satelit
            // hanya pakai 3 laser ISL.
            //
            // SOLUSI: Render hanya edge dari active_isl_edges yang dikirim
            // controller via controller_state.json. Ini adalah link yang
            // BENAR-BENAR dipilih controller untuk routing.
            const deadSet = new Set(deadLinks.map(([a, b]) => `${a}:${b}`));

            for (const [a, b] of (showIslIdle ? activeIslEdges : [])) {
                if (!posMap[a] || !posMap[b]) continue;
                const isDead = deadSet.has(`${a}:${b}`) || deadSet.has(`${b}:${a}`);
                if (isDead) continue;
                islEntities.push(makeIslLine(posMap[a], posMap[b]));
            }

            // ── Rute ISL aktif ────────────────────────────────────
             if (ctrlOnline && showRoutes && activeRoute.length >= 2) {
                for (let i = 0; i < activeRoute.length - 1; i++) {
                    const a = activeRoute[i], b = activeRoute[i + 1];
                    if (posMap[a] && posMap[b]) {
                        signalEntities.push(makeActiveIslLine(posMap[a], posMap[b]));
                    }
                }
            }

            // ── Rute ISL aktif UT2 (Pare-Pare → GW) — CYAN ────────
            if (ctrlOnline && showRoutes && activeRouteUt2.length >= 2) {
                for (let i = 0; i < activeRouteUt2.length - 1; i++) {
                    const a = activeRouteUt2[i], b = activeRouteUt2[i + 1];
                    if (posMap[a] && posMap[b]) {
                        signalEntities.push(makeActiveIslLineUT2(posMap[a], posMap[b]));
                    }
                }
            }

            if (ctrlOnline && showRoutes) {
                for (let i = 0; i < activeRouteUt3.length - 1; i++) {
                    const a = activeRouteUt3[i], b = activeRouteUt3[i + 1];
                    if (posMap[a] && posMap[b]) {
                        signalEntities.push(makeActiveIslLineUT2(posMap[a], posMap[b], '#ff66cc'));
                    }
                }
                if (egressUt3Id && posMap[egressUt3Id]) {
                    signalEntities.push(makeEgressDownlink(posMap[egressUt3Id], COL_SIG_UT3, 5.0, gateway2Pos));
                }
            }

            // ── Downlink egress → Gateway (lengkapi rantai rute) ──
            // UT1: egress satellite → Gateway (kuning, samakan rute UT1)
            if (ctrlOnline && showRoutes && egressId && posMap[egressId]) {
                signalEntities.push(makeEgressDownlink(
                    posMap[egressId], COL_ISL_ACTIVE.withAlpha(0.9), 6.0));
            }
            // UT2: egress satellite → Gateway (cyan, samakan rute UT2)
            if (ctrlOnline && showRoutes && egressUt2Id && posMap[egressUt2Id]) {
                signalEntities.push(makeEgressDownlink(
                    posMap[egressUt2Id],
                    Cesium.Color.fromCssColorString('#44ddff').withAlpha(0.9), 5.0));
            }

            // ── Dead links (sudah deduplikasi di atas) ────────────
            if (ctrlOnline && deadLinks.length > 0) {
                for (const [a, b] of deadLinks) {
                    if (posMap[a] && posMap[b]) {
                        islEntities.push(makeDeadIslLine(posMap[a], posMap[b]));
                    }
                }
            }

            // ── Update satellite info popup jika ada yang dipilih ──
            if (selectedSatId) {
                updateSatInfoPopup(selectedSatId, sats);
            }

            // ── Update HTML overlay labels (glass effect) ──────────
            updateHtmlLabels(sats);

        } catch (error) {
            document.getElementById('stat-status').textContent = 'Radar Offline / Error API';
            document.getElementById('stat-status').className   = 'stat-value red';
            console.error('API Error:', error);
        } finally {
            // ── QH1 FIX: Lepas guard, jadwalkan tick berikutnya ──
            // finally memastikan isFetching selalu di-reset meski ada error,
            // sehingga sistem tidak stuck dan berhenti polling.
            // setTimeout rekursif menjamin tidak ada overlap — tick berikutnya
            // baru dimulai 1000ms SETELAH tick ini selesai sepenuhnya.
            isFetching = false;
            setTimeout(fetchAPI, 1000);
            // ─────────────────────────────────────────────────────
        }
    }

    // ── Camera State ─────────────────────────────────────────────