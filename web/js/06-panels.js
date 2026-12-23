function togglePanel(id) {
        document.getElementById(id).classList.toggle('collapsed');
    }

    // ── Layer visibility flags + wiring ──────────────────────────
    let showRoutes = true, showIslIdle = true, showSignals = true,
        showLabels = true, showIdleSats = true;
    function wireToggle(id, fn) {
        const el = document.getElementById(id);
        if (el) el.addEventListener('change', () => fn(el.checked));
    }
    wireToggle('tg-routes',    v => showRoutes = v);
    wireToggle('tg-isl-idle',  v => showIslIdle = v);
    wireToggle('tg-signals',   v => showSignals = v);
    wireToggle('tg-labels',    v => document.getElementById('label-overlay')
                                    .classList.toggle('labels-hidden', !v));
    wireToggle('tg-idle-sats', v => showIdleSats = v);

    // ── Statistik konstelasi ─────────────────────────────────────
    function updateConstellationStats(satCount) {
        document.getElementById('cs-active').textContent = satCount;
        document.getElementById('cs-isl').textContent = activeIslEdges.length;
        const relays = new Set();
        if (activeRoute.length > 2)
            for (let i = 1; i < activeRoute.length - 1; i++) relays.add(activeRoute[i]);
        if (activeRouteUt2.length > 2)
            for (let i = 1; i < activeRouteUt2.length - 1; i++) relays.add(activeRouteUt2[i]);
        for (let i = 1; i < activeRouteUt3.length - 1; i++) relays.add(activeRouteUt3[i]);
        document.getElementById('cs-relay').textContent = relays.size;
        const h = r => r.length >= 2 ? (r.length - 1) : (r.length === 1 ? 0 : '—');
        document.getElementById('cs-hops').textContent = `${h(activeRoute)} / ${h(activeRouteUt2)}` +
            (tigaDish ? ` / ${h(activeRouteUt3)}` : '');
    }

    // ── Isi panel routing per-UT ─────────────────────────────────
    function fillUT(prefix, ingressSatId, route, sats, kolomElev = 'elevation_deg') {
        const ing = document.getElementById(prefix + '-ingress');
        const mode = document.getElementById(prefix + '-mode');
        const path = document.getElementById(prefix + '-path');
        const delay = document.getElementById(prefix + '-delay');
        if (!ingressSatId || !sats[ingressSatId]) {
            ing.textContent = '—';
            mode.textContent = 'NO ROUTE'; mode.className = 'ut-v mode-none';
            path.textContent = '—'; delay.textContent = '—';
            return;
        }
        const t = sats[ingressSatId].trajectory[0];
        ing.innerHTML = `${ingressSatId} <span style="opacity:.55">${t[kolomElev].toFixed(1)}°</span>`;
        const m = route.length <= 1 ? 'BENT-PIPE' : 'MULTI-HOP';
        mode.textContent = m;
        mode.className = 'ut-v ' + (m === 'MULTI-HOP' ? 'mode-multi' : 'mode-bent');
        path.textContent = route.length >= 1 ? route.join(' → ') : '—';
        const d = calcRouteTotalDelay(sats, route);
        delay.textContent = d > 0 ? `${d.toFixed(2)} ms`
                          : (route.length === 1 ? 'direct (bent-pipe)' : '—');
    }

    // ── Deteksi & catat handover ─────────────────────────────────
    // Membandingkan ingress/egress antar-tick. Saat berubah → catat
    // sebagai event handover. Inisialisasi pertama TIDAK dicatat
    // (itu akuisisi awal, bukan handover).
    function pushHandover(label, from, to) {
        handoverLog.unshift({ ts: Date.now(), label, from, to });
        if (handoverLog.length > 100) handoverLog.pop();
    }
    function detectHandovers() {
        if (!handoverInitialized) {
            prevIngressId    = ingressId;
            prevEgressId     = egressId;
            prevIngressUt2Id = ingressUt2Id;
            prevIngressUt3Id = ingressUt3Id;
            handoverInitialized = true;
            return;
        }
        if (ingressId     !== prevIngressId)    pushHandover('UT1', prevIngressId, ingressId);
        if (ingressUt2Id  !== prevIngressUt2Id) pushHandover('UT2', prevIngressUt2Id, ingressUt2Id);
        if (ingressUt3Id  !== prevIngressUt3Id) pushHandover('UT3', prevIngressUt3Id, ingressUt3Id);
        if (egressId      !== prevEgressId)     pushHandover('EGRESS', prevEgressId, egressId);
        prevIngressId    = ingressId;
        prevEgressId     = egressId;
        prevIngressUt2Id = ingressUt2Id;
        prevIngressUt3Id = ingressUt3Id;
    }

    function clearHandoverLog() {
        handoverLog = [];
        renderHandoverTimeline();
    }
    function renderHandoverTimeline() {
        const now = Date.now();
        const recent = handoverLog.filter(e => now - e.ts < 60000).length;
        document.getElementById('ho-count').textContent = handoverLog.length;
        document.getElementById('ho-rate').textContent  = recent + '/min';
        const list = document.getElementById('ho-list');
        if (handoverLog.length === 0) {
            list.innerHTML = '<div class="ho-empty">Belum ada handover terekam…</div>';
            return;
        }
        list.innerHTML = handoverLog.map((e, i) => {
            const time = new Date(e.ts).toLocaleTimeString('en-GB');
            const cls  = e.label === 'UT1' ? 'ho-ut1' : e.label === 'UT2' ? 'ho-ut2'
                       : e.label === 'UT3' ? 'ho-ut3' : 'ho-egress';
            const fresh = (i === 0 && now - e.ts < 1800) ? ' ho-fresh' : '';
            return `<div class="ho-entry${fresh}">
                <span class="ho-time">${time}</span>
                <span class="ho-badge ${cls}">${e.label.replace('UT', 'DISH')}</span>
                <span class="ho-transition">${e.from || '∅'}<span class="ho-arrow">→</span>${e.to || '∅'}</span>
            </div>`;
        }).join('');
    }

    // ── Tentukan peran + warna satelit (dipakai tooltip) ─────────
    function satRoleInfo(satId) {
        if (satId === ingressId)        return { role: 'INGRESS DISH1', color: '#ff3333' };
        if (satId === egressId)         return { role: 'EGRESS',      color: '#ff8800' };
        if (satId === ingressUt2Id)     return { role: 'INGRESS DISH2', color: '#44ddff' };
        if (satId === egressUt2Id)      return { role: 'EGRESS DISH2', color: '#44ddff' };
        if (satId === ingressUt3Id)     return { role: 'INGRESS DISH3', color: '#ff66cc' };
        if (satId === egressUt3Id)      return { role: 'EGRESS DISH3', color: '#ff66cc' };
        if (activeRoute.includes(satId) ||
            activeRouteUt2.includes(satId) ||
            activeRouteUt3.includes(satId)) return { role: 'RELAY',   color: '#ffee00' };
        return { role: 'IDLE', color: '#888888' };
    }