// ── Cesium Init ──────────────────────────────────────────────
    Cesium.Ion.defaultAccessToken = '';

    const osmProvider = new Cesium.UrlTemplateImageryProvider({
        url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
        credit: '© OpenStreetMap contributors',
        maximumLevel: 19
    });

    const viewer = new Cesium.Viewer('cesiumContainer', {
        baseLayer:              new Cesium.ImageryLayer(osmProvider),
        terrainProvider:        new Cesium.EllipsoidTerrainProvider(),
        baseLayerPicker:        false,
        geocoder:               false,
        animation:              false,
        timeline:               false,
        navigationHelpButton:   false,
        infoBox:                false,
        sceneModePicker:        false,
        homeButton:             false,
        fullscreenButton:       false,
    });

    viewer.cesiumWidget.creditContainer.style.display = 'none';

    // ── Ground Positions ─────────────────────────────────────────
    const userLat    = -5.548,     userLon    = 120.196;      // UT1 Bulukumba (relokasi dari Makassar)
    const gatewayLat = -5.172707,  gatewayLon = 119.433159;   // Ground station Makassar
    const popLat     = -7.2575,    popLon     = 112.7521;     // PoP Surabaya (titik kota)
    // UT2 Pare-Pare (~130km utara Makassar)
    const user2Lat   = -4.013778,  user2Lon   = 119.622667;

    let userPos      = Cesium.Cartesian3.fromDegrees(userLon,    userLat,    0);   // Gowa di mode tiga dish
    const gatewayPos = Cesium.Cartesian3.fromDegrees(gatewayLon, gatewayLat, 0);
    const user2Pos   = Cesium.Cartesian3.fromDegrees(user2Lon,   user2Lat,   0);
    const popPos     = Cesium.Cartesian3.fromDegrees(popLon,     popLat,     0);

    // ── Camera ───────────────────────────────────────────────────
    const SULAWESI_CENTER = Cesium.Cartesian3.fromDegrees(119.46, -5.20, 0);
    viewer.camera.lookAt(
        SULAWESI_CENTER,
        new Cesium.HeadingPitchRange(
            Cesium.Math.toRadians(0),
            Cesium.Math.toRadians(-52),
            1650000
        )
    );

    // ── Shared Label Style ───────────────────────────────────────
    const LABEL_BG       = new Cesium.Color(0, 0.04, 0.1, 0.82);
    const LABEL_BG_RELAY = new Cesium.Color(0.08, 0.07, 0, 0.88);
    const LABEL_PAD      = new Cesium.Cartesian2(12, 7);

    // ── Static Markers ───────────────────────────────────────────
    viewer.entities.add({
        id: 'user_terminal',
        position: userPos,
        point: { pixelSize: 10, color: Cesium.Color.LIME, outlineColor: Cesium.Color.BLACK, outlineWidth: 2 }
    });

    viewer.entities.add({
        id: 'gateway',
        position: gatewayPos,
        point: { pixelSize: 10, color: Cesium.Color.ORANGE, outlineColor: Cesium.Color.BLACK, outlineWidth: 2 }
    });

    viewer.entities.add({
        id: 'user_terminal_2',
        position: user2Pos,
        point: { pixelSize: 10, color: Cesium.Color.fromCssColorString('#44ddff'),outlineColor: Cesium.Color.BLACK, outlineWidth: 2 }
    });
    // ── PoP + fiber darat GS → PoP ───────────────────────────────
    viewer.entities.add({
        id: 'pop',
        position: popPos,
        point: { pixelSize: 10, color: Cesium.Color.WHITE, outlineColor: Cesium.Color.BLACK, outlineWidth: 2 }
    });
    viewer.entities.add({
        id: 'fiber_gs_pop',
        polyline: {
            positions: [gatewayPos, popPos],
            width: 2.0,
            material: new Cesium.PolylineDashMaterialProperty({
                color: Cesium.Color.WHITE.withAlpha(0.6), dashLength: 14.0
            }),
            clampToGround: true
        }
    });
    // ── State ────────────────────────────────────────────────────
    let satelliteEntities = [];
    let signalEntities    = [];
    let islEntities       = [];
    let tickCount         = 0;

    let ingressId    = null;
    let egressId     = null;
    let activeRoute  = [];
    let deadLinks    = [];
    let deadPorts    = [];
    let ctrlOnline   = false;
    let routingMode  = 'multi-hop';
    let activeIslEdges = [];
    let ingressUt2Id   = null;
    let activeRouteUt2 = [];
    let egressUt2Id    = null;
    // Mode tiga dish (diisi dari controller_state.json)
    let tigaDish       = false;
    let ingressUt3Id   = null;
    let egressUt3Id    = null;
    let activeRouteUt3 = [];
    let prevIngressUt3Id = null;
    // Elevasi untuk label: satelit wilayah Penang dilihat dari Dish3.
    const elevasiSat = t => Math.max(t.elevation_deg, t.elevation_ut3_deg ?? -90);
    let prevIngressId = null, prevEgressId = null, prevIngressUt2Id = null;
    let handoverInitialized = false;
    let handoverLog = [];   // {ts, label, from, to}

    // ── Mini-chart delay state ───────────────────────────────────
    const DELAY_HISTORY_MAX = 40;   // ~40 detik jejak
    let delayHistUt1 = [], delayHistUt2 = [];