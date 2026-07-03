function updateControllerOfflineUI() {
        document.getElementById('connection-dot').className             = 'offline';
        document.getElementById('panel-title').textContent              = 'Controller Offline';
        document.getElementById('ctrl-offline-banner').style.display    = 'block';
        document.getElementById('bent-pipe-banner').style.display       = 'none';
        document.getElementById('source-badge').className               = 'offline';
        document.getElementById('source-badge').textContent             = 'CTRL OFFLINE';
        document.getElementById('stat-status').textContent              = '⚠ Controller tidak aktif';
        document.getElementById('stat-status').className                = 'stat-value red';
        document.getElementById('stat-routing-mode').textContent        = '—';
        document.getElementById('stat-routing-mode').className          = 'stat-value dim';
    }

    function updateControllerOnlineUI(mode) {
        document.getElementById('connection-dot').className          = '';
        document.getElementById('panel-title').textContent           = 'Radar Aktif';
        document.getElementById('ctrl-offline-banner').style.display = 'none';
        document.getElementById('source-badge').className            = 'live';
        document.getElementById('source-badge').textContent          = 'CTRL LIVE';

        // ── QCS1: Tampilkan bent-pipe banner dan routing mode ─────
        const routingModeEl = document.getElementById('stat-routing-mode');
        const bentPipeBanner = document.getElementById('bent-pipe-banner');

        if (mode === 'bent-pipe') {
            bentPipeBanner.style.display    = 'block';
            routingModeEl.textContent       = 'BENT-PIPE';
            routingModeEl.className         = 'stat-value yellow';
        } else if (mode === 'no-satellite') {
            bentPipeBanner.style.display    = 'none';
            routingModeEl.textContent       = 'NO SATELLITE';
            routingModeEl.className         = 'stat-value red';
        } else {
            bentPipeBanner.style.display    = 'none';
            routingModeEl.textContent       = 'MULTI-HOP';
            routingModeEl.className         = 'stat-value green';
        }
        // ─────────────────────────────────────────────────────────
    }

    // ── Hitung total ISL delay dari rute aktif ────────────────────
    function calcRouteTotalDelay(sats, route) {
        if (!route || route.length < 2) return 0;
        let total = 0;
        for (let i = 0; i < route.length - 1; i++) {
            const a = route[i], b = route[i + 1];
            if (sats[a] && sats[a].trajectory[0].isl_distance_km[b]) {
                const dist = sats[a].trajectory[0].isl_distance_km[b];
                total += (dist / 299792.458) * 1000;
            }
        }
        return total;
    }

    // ── Update mini-chart delay ──────────────────────────────────
    // Mendorong delay terbaru ke buffer, lalu menggambar sparkline.
    // Skala Y auto (max dari kedua seri, minimal 20ms agar tidak flat).
    function updateDelayChart(d1, d2) {
        delayHistUt1.push(d1); delayHistUt2.push(d2);
        if (delayHistUt1.length > DELAY_HISTORY_MAX) delayHistUt1.shift();
        if (delayHistUt2.length > DELAY_HISTORY_MAX) delayHistUt2.shift();

        document.getElementById('dc-ut1').textContent =
            d1 > 0 ? d1.toFixed(2) + ' ms' : (ctrlOnline ? 'bent-pipe' : '— ms');
        document.getElementById('dc-ut2').textContent =
            d2 > 0 ? d2.toFixed(2) + ' ms' : (ctrlOnline ? 'bent-pipe' : '— ms');

        const W = 280, H = 70, pad = 4;
        const all = [...delayHistUt1, ...delayHistUt2].filter(v => v > 0);
        const yMax = Math.max(20, ...all) * 1.15;
        document.getElementById('dc-ymax').textContent = yMax.toFixed(0) + ' ms';

        const toPoints = hist => hist.map((v, i) => {
            const x = pad + (i / (DELAY_HISTORY_MAX - 1)) * (W - 2 * pad);
            const y = H - pad - (v / yMax) * (H - 2 * pad);
            return `${x.toFixed(1)},${y.toFixed(1)}`;
        }).join(' ');

        document.getElementById('dc-line-ut1').setAttribute('points', toPoints(delayHistUt1));
        document.getElementById('dc-line-ut2').setAttribute('points', toPoints(delayHistUt2));
    }

    // ── Main update function ───────────────────────────────────────