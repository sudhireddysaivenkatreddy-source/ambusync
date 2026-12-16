(function () {
  'use strict';
  const { $, esc, api, toast, beep, connectWS, fmtDist, fmtEta, statusChip, sevBadge, setEta, askNotify, pushNotify, makeMap, ICONS, fitTo, debounce, Route } = Ambu;

  const BASE_SPEED = 14;     // metres per second at 1x (about 50 km/h)
  const TICK_MS = 1000;
  const map = makeMap('map');
  const layers = { routes: L.layerGroup().addTo(map), alts: L.layerGroup().addTo(map), junctions: L.layerGroup().addTo(map), places: L.layerGroup().addTo(map) };
  let S = { ambulance: null, request: null }; let junctions = []; let ambMk = null; let lastRouteKey = ''; let fitted = false; let lastDetail = 0;
  let alt = null; let altSel = -1;
  const sim = { timer: null, along: 0, key: '', resume: false }; let routeCache = { key: '', route: null };
  let gpsWatch = null; let lastGps = 0;

  const ws = connectWS({ onOpen: (first) => { if (!first) load(); }, onMessage: onMessage });

  /* ---------------- position sending ---------------- */
  function sendLocation(lat, lng) {
    if (!ws.send({ type: 'location', lat: lat, lng: lng })) { toast('Connection lost. Reconnecting...', 'warn'); return; }
    if (S.ambulance) { S.ambulance.lat = lat; S.ambulance.lng = lng; }
    drawAmbulance();
    $('#pos-text').textContent = 'Position: ' + lat.toFixed(5) + ', ' + lng.toFixed(5);
  }

  function drawAmbulance() {
    const a = S.ambulance;
    if (!a || a.lat == null) return;
    if (!ambMk) ambMk = L.marker([a.lat, a.lng], { icon: ICONS.amb(!!S.request), zIndexOffset: 1000 }).addTo(map);
    else ambMk.setLatLng([a.lat, a.lng]);
  }

  map.on('click', (e) => {
    if (!S.ambulance) return;
    if (S.request) { toast('During a trip your position comes from GPS or the simulator.', 'info'); return; }
    if (S.ambulance.status === 'available') { toast('Go offline first if you want to move your parked position.', 'info'); return; }
    sendLocation(e.latlng.lat, e.latlng.lng);
  });

  /* ---------------- simulator ---------------- */
  function currentRoute() {
    const r = S.request; const a = S.ambulance;
    if (!r || !a) return null;
    const leg = r.status === 'to_hospital' ? 'hospital' : 'pickup';
    const raw = r.routes && r.routes[leg];
    let key;
    if (raw) key = leg + ':' + r.id + ':' + raw.distance + ':' + raw.duration;
    else key = 'fallback:' + leg + ':' + r.id;
    if (routeCache.key !== key) {
      if (raw) routeCache = { key: key, route: new Route(raw.coords) };
      else {
        if (a.lat == null) return null;
        const t = leg === 'hospital' ? [r.hospital.lat, r.hospital.lng] : [r.pickup.lat, r.pickup.lng];
        routeCache = { key: key, route: new Route([[a.lat, a.lng], t]) };
      }
    }
    return routeCache;
  }

  function simTick() {
    const cur = currentRoute();
    if (!cur) { stopSim(); return; }
    if (cur.key !== sim.key) { sim.key = cur.key; sim.along = cur.key.startsWith('fallback') ? 0 : (S.request.progress_m || 0); }
    const mult = Number($('#sim-speed').value) || 1;
    sim.along = Math.min(cur.route.length, sim.along + BASE_SPEED * mult * (TICK_MS / 1000));
    const p = cur.route.pointAt(sim.along);
    sendLocation(p[0], p[1]);
    if (sim.along >= cur.route.length) {
      stopSim();
      toast('Reached the end of this leg. Confirm the next step.', 'info');
    }
  }

  function startSim() {
    if (!S.ambulance) return;
    if (!S.request) { toast('The simulator needs an active trip. Go online and wait for a request.', 'info'); return; }
    stopGps();
    sim.key = ''; sim.resume = true;
    simTick();
    sim.timer = setInterval(simTick, TICK_MS);
    $('#btn-sim').textContent = 'Pause simulation';
  }
  function stopSim(keepResume) {
    if (sim.timer) { clearInterval(sim.timer); sim.timer = null; }
    if (!keepResume) sim.resume = false;
    $('#btn-sim').textContent = 'Simulate drive';
  }
  $('#btn-sim').addEventListener('click', () => { if (sim.timer) stopSim(); else startSim(); });

  /* ---------------- device GPS ---------------- */
  function startGps() {
    if (!navigator.geolocation) { toast('This device cannot share GPS location.', 'warn'); return; }
    stopSim();
    gpsWatch = navigator.geolocation.watchPosition((pos) => {
      const now = Date.now();
      if (now - lastGps < 1000) return;
      lastGps = now; sendLocation(pos.coords.latitude, pos.coords.longitude);
    }, (err) => { toast(err.code === 1 ? 'Location permission was denied.' : 'Could not read GPS.', 'warn'); stopGps(); },
    { enableHighAccuracy: true, maximumAge: 1000, timeout: 15000 });
    $('#btn-gps').textContent = 'Stop device GPS';
  }
  function stopGps() {
    if (gpsWatch != null) { navigator.geolocation.clearWatch(gpsWatch); gpsWatch = null; }
    $('#btn-gps').textContent = 'Use device GPS';
  }
  $('#btn-gps').addEventListener('click', () => { if (gpsWatch != null) stopGps(); else startGps(); });

  /* ---------------- rendering ---------------- */
  function renderTop() {
    const a = S.ambulance;
    $('#no-amb').hidden = !!a;
    $('#not-approved').hidden = !a || !!a.approved;
    if (!a) { $('#amb-line').textContent = 'No ambulance linked'; $('#amb-status').innerHTML = ''; $('#stat-status').textContent = 'No ambulance'; $('#btn-online').disabled = true; return; }
    $('#amb-line').textContent = a.reg_number + ' (' + a.type + ')';
    const label = { available: ['Online and available', 'chip-go'], busy: ['On a trip', 'chip-active'], offline: ['Offline', ''] }[a.status];
    $('#amb-status').innerHTML = '<span class="chip ' + label[1] + '"><i></i>' + label[0] + '</span>';
    $('#stat-status').textContent = a.status === 'available' ? 'Available' : a.status === 'busy' ? 'On a trip' : 'Offline';
    const btn = $('#btn-online');
    btn.disabled = a.status === 'busy' || !a.approved;
    btn.className = 'btn w-100 mb-2 ' + (a.status === 'available' ? 'btn-outline-secondary' : 'btn-primary');
    btn.textContent = a.status === 'busy' ? 'On a trip' : a.status === 'available' ? 'Go offline' : 'Go online';
    $('#pos-text').textContent = a.lat != null ? 'Position: ' + a.lat.toFixed(5) + ', ' + a.lng.toFixed(5) : 'Position unknown. Tap the map or use device GPS.';
    $('#map-hint').hidden = !!S.request || a.status === 'available';
  }

  function renderTrip() {
    const r = S.request;
    $('#trip-box').hidden = !r; $('#idle-box').hidden = !!r; $('#junc-box').hidden = !r;
    if (!r) { $('#alt-box').hidden = true; setEta($('#eta'), null); $('#dist').textContent = '--'; $('#eta-label').textContent = 'ETA'; return; }
    const m = r.metrics || {};
    $('#trip-chip').innerHTML = statusChip(r.status) + ' ' + sevBadge(r.severity);
    const toHosp = r.status === 'to_hospital';
    $('#eta-label').textContent = toHosp ? 'To hospital' : 'To patient';
    setEta($('#eta'), toHosp ? m.eta_hospital_s : m.eta_pickup_s);
    $('#dist').textContent = fmtDist(m.remaining_m);
    $('#trip-details').innerHTML =
      '<dt>Patient</dt><dd class="fw-semibold">' + esc(r.patient_name) + ', ' + esc(r.patient_age) + ' yrs</dd>' +
      '<dt>Emergency</dt><dd>' + esc(r.emergency_type) + '</dd>' +
      (r.notes ? '<dt>Notes</dt><dd>' + esc(r.notes) + '</dd>' : '') +
      '<dt>Contact</dt><dd><a href="tel:' + esc(r.contact_phone) + '">' + esc(r.contact_phone) + '</a></dd>' +
      '<dt>Pickup</dt><dd>' + esc(r.pickup.address || (r.pickup.lat.toFixed(4) + ', ' + r.pickup.lng.toFixed(4))) + '</dd>' +
      '<dt>Hospital</dt><dd>' + esc(r.hospital.name) + '</dd>';
    const btn = $('#btn-action'); const hint = $('#action-hint');
    if (r.status === 'assigned') { btn.textContent = 'Start trip to patient'; btn.className = 'btn btn-primary'; hint.textContent = 'Traffic police are alerted as you approach each junction.'; }
    else if (r.status === 'to_pickup') { btn.textContent = 'Patient picked up'; btn.className = 'btn btn-go'; hint.textContent = 'Available once you are within 500 m of the patient.'; }
    else { btn.textContent = 'Arrived at hospital'; btn.className = 'btn btn-go'; hint.textContent = 'Available once you are within 500 m of the hospital.'; }
    const leg = toHosp ? 'hospital' : 'pickup';
    const missing = !(r.routes && r.routes[leg]);
    $('#btn-retry').hidden = !missing;
    if (missing) hint.textContent = 'No route yet (the routing service may be offline). Retry route planning; the simulator can still move you in a straight line.';
  }

  function renderJunctions() {
    const r = S.request;
    if (!r) return;
    const leg = r.status === 'to_hospital' ? 'hospital' : 'pickup';
    const list = junctions.filter((j) => j.status !== 'cleared' && j.leg === leg);
    $('#junc-list').innerHTML = list.length ? list.map((j) => {
      const chip = j.acknowledged ? '<span class="chip chip-go"><i></i>Green corridor</span>' : j.status === 'approaching' ? '<span class="chip chip-pending"><i></i>Police alerted</span>' : '<span class="chip"><i></i>Ahead</span>';
      return '<div class="row-item d-flex justify-content-between align-items-center gap-2"><div><div class="fw-semibold">' + esc(j.junction_name) +
        (j.congested ? ' <span class="chip chip-bad">Congested</span>' : '') + '</div><div class="small text-muted">' + esc(j.direction) + ' &middot; ' + fmtDist(j.remaining_m) + '</div></div>' + chip + '</div>';
    }).join('') : '<div class="empty">No more monitored junctions on this leg.</div>';
  }

  function renderMap() {
    drawAmbulance();
    const r = S.request;
    layers.places.clearLayers();
    if (!r) { layers.routes.clearLayers(); layers.junctions.clearLayers(); lastRouteKey = ''; if (!fitted && S.ambulance && S.ambulance.lat != null) { map.setView([S.ambulance.lat, S.ambulance.lng], 14); fitted = true; } return; }
    L.marker([r.pickup.lat, r.pickup.lng], { icon: ICONS.pin() }).addTo(layers.places).bindTooltip('Patient pickup');
    L.marker([r.hospital.lat, r.hospital.lng], { icon: ICONS.hosp(true) }).addTo(layers.places).bindTooltip(r.hospital.name);
    const leg = r.status === 'to_hospital' ? 'hospital' : 'pickup';
    const raw = r.routes && r.routes[leg];
    const key = r.id + ':' + leg + ':' + (raw ? raw.distance + ':' + raw.duration : 'none');
    if (key !== lastRouteKey) {
      lastRouteKey = key; layers.routes.clearLayers();
      if (raw) L.polyline(raw.coords, { color: leg === 'hospital' ? '#e34d5b' : '#1677d2', weight: 6, opacity: 0.9 }).addTo(layers.routes);
      const pts = (raw ? raw.coords : []).concat([[r.pickup.lat, r.pickup.lng], [r.hospital.lat, r.hospital.lng]]);
      if (S.ambulance && S.ambulance.lat != null) pts.push([S.ambulance.lat, S.ambulance.lng]);
      fitTo(map, pts, 16); fitted = true;
    }
    layers.junctions.clearLayers();
    junctions.forEach((j) => {
      const cls = j.status === 'cleared' ? 'cleared' : j.acknowledged ? 'go' : j.status === 'approaching' ? 'approaching' : (j.congested ? 'congested' : '');
      L.marker([j.lat, j.lng], { icon: ICONS.junc(cls) }).addTo(layers.junctions).bindTooltip(j.junction_name);
    });
  }

  /* ---------------- incoming requests (accept) ---------------- */
  let offers = []; let accepting = false;
  function renderOffers() {
    const body = $('#offers-body'); const a = S.ambulance;
    $('#offers-panel').hidden = !!S.request;
    $('#stat-offers').textContent = offers.length;
    const row = (msg) => { body.innerHTML = '<tr><td colspan="7" class="empty-state">' + msg + '</td></tr>'; };
    if (!a) { row('No ambulance is linked to your account yet.'); return; }
    if (!a.approved) { row('Your ambulance is waiting for administrator approval.'); return; }
    if (a.status !== 'available') { row('You are offline. Press <b>Go online</b> to see and accept requests.'); return; }
    if (!offers.length) { row('No open requests right now. New requests from citizens appear here instantly.'); return; }
    body.innerHTML = offers.map((o) => '<tr><td><b>' + esc(o.patient_name) + '</b>, ' + esc(o.patient_age) + '</td><td>' + esc(o.emergency_type) +
      (o.notes ? '<div class="small muted">' + esc(o.notes) + '</div>' : '') + '</td><td>' +
      esc(o.pickup.address || (o.pickup.lat.toFixed(4) + ', ' + o.pickup.lng.toFixed(4))) + '</td><td>' + esc(o.hospital.name) + '</td><td>' + sevBadge(o.severity) +
      '</td><td class="tnum">' + fmtDist(o.distance_m) + '</td><td><button class="btn btn-sm btn-primary" data-accept="' + o.id + '" type="button">Accept</button></td></tr>').join('');
  }
  const loadOffers = debounce(async () => {
    if (!S.ambulance || S.request || S.ambulance.status !== 'available') { offers = []; renderOffers(); return; }
    try { offers = await api('GET', '/api/driver/offers'); } catch (e) { offers = []; }
    renderOffers();
  }, 150);
  $('#offers-body').addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-accept]'); if (!btn) return;
    btn.disabled = true; accepting = true;
    try {
      S = await api('POST', '/api/driver/accept', { request_id: Number(btn.dataset.accept) });
      toast('Request accepted. Press "Start trip to patient" when you are ready.', 'ok');
      load();
    } catch (err) { toast(err.message, 'error'); loadOffers(); }
    setTimeout(() => { accepting = false; }, 1500);
  });
  $('#btn-refresh-offers').addEventListener('click', loadOffers);

  function renderAll() { renderTop(); renderTrip(); renderJunctions(); renderMap(); renderOffers(); loadOffers(); }

  /* ---------------- loading ---------------- */
  const load = debounce(async () => {
    try {
      S = await api('GET', '/api/driver/state');
      junctions = [];
      if (S.request) {
        const d = await api('GET', '/api/requests/' + S.request.id);
        junctions = d.junctions; lastDetail = Date.now();
      } else { closeAlt(); }
      renderAll();
      if (!S.request && sim.timer) stopSim();
    } catch (err) { toast(err.message, 'error'); }
  }, 120);

  async function refreshJunctions() {
    if (!S.request) return;
    try { const d = await api('GET', '/api/requests/' + S.request.id); junctions = d.junctions; lastDetail = Date.now(); renderJunctions(); renderMap(); } catch (e) { /* next tick */ }
  }

  /* ---------------- actions ---------------- */
  $('#btn-online').addEventListener('click', async (e) => {
    const online = S.ambulance && S.ambulance.status !== 'available';
    e.currentTarget.disabled = true;
    try { S = await api('POST', '/api/driver/availability', { online: online }); toast(online ? 'You are online. Requests from citizens will appear below.' : 'You are offline.', 'ok'); if (online) askNotify(); }
    catch (err) { toast(err.message, 'error'); }
    load();
  });

  $('#btn-action').addEventListener('click', async (e) => {
    const r = S.request; if (!r) return;
    const action = r.status === 'assigned' ? 'start' : r.status === 'to_pickup' ? 'pickup' : 'complete';
    const resume = !!sim.timer || sim.resume;
    const btn = e.currentTarget; btn.disabled = true;
    try {
      S = await api('POST', '/api/driver/action', { action: action });
      toast(action === 'start' ? 'Trip started. Drive safely.' : action === 'pickup' ? 'Patient on board. Heading to the hospital.' : 'Trip completed. Thank you!', 'ok');
      stopSim(true);
      load();
      if (resume && S.request && action !== 'complete') setTimeout(() => { if (S.request) startSim(); }, 600);
    } catch (err) { toast(err.message, 'error'); }
    btn.disabled = false;
  });

  $('#btn-retry').addEventListener('click', async () => {
    try { S = await api('POST', '/api/driver/routes/refresh'); toast('Routes planned.', 'ok'); }
    catch (err) { toast(err.message, 'error'); }
    load();
  });

  /* alternatives */
  function closeAlt() { alt = null; altSel = -1; layers.alts.clearLayers(); $('#alt-box').hidden = true; }
  $('#btn-alt-close').addEventListener('click', closeAlt);
  $('#btn-alt').addEventListener('click', openAlternatives);
  async function openAlternatives() {
    const btn = $('#btn-alt'); btn.disabled = true; btn.textContent = 'Checking routes...';
    try { alt = await api('GET', '/api/driver/alternatives'); renderAlternatives(); }
    catch (err) { toast(err.message, 'error'); }
    btn.disabled = false; btn.textContent = 'Check alternative routes';
  }
  function renderAlternatives() {
    if (!alt) return;
    $('#alt-box').hidden = false;
    const cur = alt.current || {};
    $('#alt-list').innerHTML = alt.routes.map((rt) => {
      const delta = cur.remaining_s != null ? Math.round((rt.duration - cur.remaining_s) / 60) : null;
      const names = rt.junctions.map((j) => esc(j.name) + (j.congested ? ' (congested)' : '')).join(', ') || 'No monitored junctions';
      return '<div class="row-item"><div class="d-flex justify-content-between gap-2"><div><span class="fw-bold tnum">' + fmtEta(rt.duration) + '</span> min &middot; ' + fmtDist(rt.distance) +
        (rt.recommended ? ' <span class="chip chip-go">Recommended</span>' : '') + '</div>' +
        (rt.congested ? '<span class="chip chip-bad">' + rt.congested + ' congested</span>' : '') + '</div>' +
        '<div class="small text-muted my-1">' + names + '</div>' +
        (delta != null ? '<div class="small">' + (delta === 0 ? 'About the same as your current route' : (Math.abs(delta) + ' min ' + (delta < 0 ? 'faster' : 'slower') + ' than your current route')) + '</div>' : '') +
        '<div class="d-flex gap-2 mt-2"><button class="btn btn-sm btn-outline-secondary" data-prev="' + rt.index + '">Preview</button>' +
        '<button class="btn btn-sm btn-primary" data-use="' + rt.index + '">Use this route</button></div></div>';
    }).join('');
    previewAlt(alt.routes.findIndex((x) => x.recommended));
  }
  function previewAlt(i) {
    layers.alts.clearLayers(); altSel = i;
    if (!alt || i < 0) return;
    alt.routes.forEach((rt, k) => {
      if (k === i) return;
      L.polyline(rt.coords, { color: '#7d8da3', weight: 5, opacity: 0.7, dashArray: '8 8' }).addTo(layers.alts);
    });
    const sel = alt.routes[i];
    L.polyline(sel.coords, { color: '#16a477', weight: 7, opacity: 0.95 }).addTo(layers.alts);
    fitTo(map, sel.coords, 16);
  }
  $('#alt-list').addEventListener('click', async (e) => {
    const prev = e.target.closest('[data-prev]'); const use = e.target.closest('[data-use]');
    if (prev) previewAlt(Number(prev.dataset.prev));
    if (use) {
      use.disabled = true;
      try {
        const resume = !!sim.timer;
        S = await api('POST', '/api/driver/route', { index: Number(use.dataset.use) });
        toast('New route applied. Traffic police have been updated.', 'ok');
        closeAlt(); sim.key = ''; $('#advisory').hidden = true; $('#offroute').hidden = true;
        load();
        if (resume && !sim.timer) startSim();
      } catch (err) { toast(err.message, 'error'); use.disabled = false; }
    }
  });

  /* ---------------- live messages ---------------- */
  function onMessage(m) {
    if (m.type === 'tracking' && S.request && m.request_id === S.request.id) {
      S.request.status = m.status; S.request.metrics = m.metrics; S.request.progress_m = m.progress_m;
      const toHosp = m.status === 'to_hospital';
      setEta($('#eta'), toHosp ? m.metrics.eta_hospital_s : m.metrics.eta_pickup_s);
      $('#dist').textContent = fmtDist(m.metrics.remaining_m);
      $('#offroute').hidden = !m.off_route;
      if (Date.now() - lastDetail > 4000) refreshJunctions();
    } else if (m.type === 'offers_changed') {
      loadOffers();
      if (m.new_request_id && S.ambulance && S.ambulance.status === 'available' && !S.request) {
        beep(); toast('New emergency request nearby. Check the incoming requests list.', 'warn');
        pushNotify('AmbuSync: new emergency request', 'Open the driver dashboard to accept it.');
      }
    } else if (m.type === 'new_assignment') {
      if (!accepting) { beep(); toast('A request has been assigned to you. Start the trip when ready.', 'warn'); }
      load();
    } else if (m.type === 'assignment_cancelled') {
      stopSim(); toast('The request was cancelled.', 'info'); load();
    } else if (m.type === 'request_update' && S.request && m.request.id === S.request.id) {
      load();
    } else if (m.type === 'signal_ack') {
      toast('Signal priority active at ' + m.junction + '.', 'ok'); refreshJunctions();
    } else if (m.type === 'route_advisory') {
      const box = $('#advisory'); box.hidden = false;
      box.innerHTML = esc(m.message) + ' <button class="btn btn-sm btn-ink ms-2" id="adv-btn" type="button">Check routes</button>';
      $('#adv-btn').addEventListener('click', () => { box.hidden = true; openAlternatives(); });
      beep();
    } else if (m.type === 'route_changed') { load(); }
  }

  load();
})();
