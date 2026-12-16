(function () {
  'use strict';
  const { $, esc, api, toast, connectWS, fmtDist, fmtTime, statusChip, sevBadge, setEta, makeMap, ICONS, fitTo, debounce } = Ambu;
  const ID = window.TRACK_ID;
  const map = makeMap('map');
  const layers = { routes: L.layerGroup().addTo(map), junctions: L.layerGroup().addTo(map) };
  let pickupMk = null; let hospMk = null; let ambMk = null; let state = null; let fitted = false; let routeKey = ''; let lastLoad = 0;

  const STEP_NAMES = ['Requested', 'Assigned', 'On the way', 'Picked up', 'Arrived'];
  const STEP_INDEX = { pending: 0, assigned: 1, to_pickup: 2, to_hospital: 3, completed: 4 };

  function renderSteps(status) {
    const now = STEP_INDEX[status];
    $('#steps').innerHTML = STEP_NAMES.map((n, i) => {
      const cls = status === 'completed' || (now != null && i < now) ? 'done' : (i === now ? 'now' : '');
      return '<li class="' + cls + '"' + (i === now ? ' aria-current="step"' : '') + '>' + n + '</li>';
    }).join('');
  }

  function junctionChip(j) {
    if (j.status === 'cleared') return '<span class="chip chip-done"><i></i>Crossed</span>';
    if (j.acknowledged) return '<span class="chip chip-go"><i></i>Signal priority on</span>';
    if (j.status === 'approaching') return '<span class="chip chip-pending"><i></i>Police alerted</span>';
    return '<span class="chip"><i></i>Ahead</span>';
  }

  function renderSide(r, junctions) {
    const m = r.metrics || {};
    const amb = r.ambulance;
    let label = 'Estimated arrival'; let eta = null; let sub = '';
    if (r.status === 'pending') { label = 'Searching'; sub = 'Looking for the nearest available ambulance. You will see it here as soon as one is assigned.'; }
    else if (r.status === 'completed') { label = 'Trip finished'; sub = 'The patient has reached ' + r.hospital.name + '.'; }
    else if (r.status === 'cancelled') { label = 'Request cancelled'; }
    else if (r.status === 'to_hospital') { label = 'Hospital in'; eta = m.eta_hospital_s; sub = fmtDist(m.remaining_m) + ' to go'; }
    else { label = 'Ambulance arrives in'; eta = m.eta_pickup_s; sub = fmtDist(m.remaining_m) + ' away'; }
    $('#eta-label').textContent = label;
    setEta($('#eta'), eta);
    if (eta == null) $('#eta').textContent = r.status === 'pending' ? '...' : '--:--';
    $('#eta-sub').textContent = sub;

    const crew = $('#crew');
    if (amb && r.driver) {
      crew.innerHTML = '<dl class="kv"><dt>Ambulance</dt><dd class="fw-semibold">' + esc(amb.reg_number) + ' (' + esc(amb.type) + ')</dd>' +
        '<dt>Driver</dt><dd>' + esc(r.driver.name) + '</dd><dt>Phone</dt><dd><a href="tel:' + esc(r.driver.phone) + '">' + esc(r.driver.phone) + '</a></dd></dl>';
    } else {
      crew.innerHTML = '<p class="text-muted mb-0">Not assigned yet.</p>';
    }
    $('#hospital').innerHTML = '<div class="fw-semibold">' + esc(r.hospital.name) + '</div>' +
      '<div class="mt-1">' + (r.hospital_status === 'arrived' ? '<span class="chip chip-done"><i></i>Patient arrived</span>'
        : r.hospital_status === 'notified' ? '<span class="chip chip-go"><i></i>Hospital notified</span>' : '<span class="chip"><i></i>Not notified yet</span>') + '</div>' +
      (r.hospital.phone ? '<div class="small mt-2">Phone: <a href="tel:' + esc(r.hospital.phone) + '">' + esc(r.hospital.phone) + '</a></div>' : '');

    const jl = $('#junctions');
    jl.innerHTML = junctions.length ? junctions.map((j) => '<div class="row-item d-flex justify-content-between align-items-center gap-2"><div><div class="fw-semibold">' +
      esc(j.junction_name) + '</div><div class="small text-muted">' + (j.leg === 'pickup' ? 'To patient' : 'To hospital') + ' &middot; ' + esc(j.direction) + '</div></div>' +
      junctionChip(j) + '</div>').join('') : '<div class="empty">No monitored junctions on this route.</div>';

    $('#head-status').innerHTML = statusChip(r.status) + ' ' + sevBadge(r.severity);
    $('#cancelled-note').hidden = r.status !== 'cancelled';
    const canCancel = (window.AMBU.role === 'admin' && ['pending', 'assigned', 'to_pickup', 'to_hospital'].includes(r.status)) ||
      (window.AMBU.role === 'patient' && ['pending', 'assigned', 'to_pickup'].includes(r.status));
    $('#btn-cancel').hidden = !canCancel;
    renderSteps(r.status);
  }

  function renderMap(r, junctions) {
    const p = [r.pickup.lat, r.pickup.lng]; const h = [r.hospital.lat, r.hospital.lng];
    if (!pickupMk) pickupMk = L.marker(p, { icon: ICONS.pin() }).addTo(map).bindTooltip('Pickup'); else pickupMk.setLatLng(p);
    if (!hospMk) hospMk = L.marker(h, { icon: ICONS.hosp(true) }).addTo(map).bindTooltip(r.hospital.name); else hospMk.setLatLng(h);

    const active = ['assigned', 'to_pickup', 'to_hospital'].includes(r.status);
    if (active && r.ambulance && r.ambulance.lat != null) {
      const a = [r.ambulance.lat, r.ambulance.lng];
      if (!ambMk) ambMk = L.marker(a, { icon: ICONS.amb(true), zIndexOffset: 1000 }).addTo(map).bindTooltip(r.ambulance.reg_number); else ambMk.setLatLng(a);
    } else if (ambMk) { map.removeLayer(ambMk); ambMk = null; }

    const rt = r.routes || {};
    const key = [r.status, rt.pickup && rt.pickup.distance, rt.hospital && rt.hospital.distance].join('|');
    if (key !== routeKey) {
      routeKey = key; layers.routes.clearLayers();
      if (rt.hospital && ['pending', 'assigned', 'to_pickup', 'to_hospital'].includes(r.status)) {
        L.polyline(rt.hospital.coords, { color: '#e34d5b', weight: 5, opacity: r.status === 'to_hospital' ? 0.9 : 0.45 }).addTo(layers.routes);
      }
      if (rt.pickup && ['assigned', 'to_pickup'].includes(r.status)) {
        L.polyline(rt.pickup.coords, { color: '#1677d2', weight: 5, opacity: 0.9, dashArray: '2 9', lineCap: 'round' }).addTo(layers.routes);
      }
    }
    layers.junctions.clearLayers();
    junctions.forEach((j) => {
      const cls = j.status === 'cleared' ? 'cleared' : j.acknowledged ? 'go' : j.status === 'approaching' ? 'approaching' : (j.congested ? 'congested' : '');
      L.marker([j.lat, j.lng], { icon: ICONS.junc(cls) }).addTo(layers.junctions).bindTooltip(j.junction_name);
    });
    if (!fitted) {
      fitTo(map, [p, h].concat(r.ambulance && r.ambulance.lat != null ? [[r.ambulance.lat, r.ambulance.lng]] : []), 15);
      fitted = true;
    }
  }

  function render() {
    if (!state) return;
    renderSide(state.request, state.junctions);
    renderMap(state.request, state.junctions);
  }

  const load = debounce(async () => {
    try { state = await api('GET', '/api/requests/' + ID); lastLoad = Date.now(); render(); }
    catch (err) { toast(err.message, 'error'); }
  }, 120);

  $('#btn-cancel').addEventListener('click', async () => {
    if (!window.confirm('Cancel this ambulance request?')) return;
    try { await api('POST', '/api/requests/' + ID + '/cancel'); toast('Request cancelled.', 'ok'); load(); }
    catch (err) { toast(err.message, 'error'); }
  });

  connectWS({
    onOpen: (first) => { if (!first) load(); },
    onMessage: (m) => {
      if (m.type === 'tracking' && m.request_id === ID && state) {
        state.request.status = m.status; state.request.metrics = m.metrics; state.request.progress_m = m.progress_m;
        if (state.request.ambulance) { state.request.ambulance.lat = m.lat; state.request.ambulance.lng = m.lng; }
        renderSide(state.request, state.junctions);
        if (ambMk) ambMk.setLatLng([m.lat, m.lng]);
        else renderMap(state.request, state.junctions);
        if (Date.now() - lastLoad > 5000) load();
      } else if (m.type === 'request_update' && m.request.id === ID) {
        const prev = state && state.request.status;
        load();
        if (prev && prev !== m.request.status) {
          const msgs = { assigned: 'An ambulance has been assigned.', to_pickup: 'The ambulance is on its way to you.', to_hospital: 'Patient picked up. Heading to the hospital.', completed: 'Arrived at the hospital.' };
          if (msgs[m.request.status]) toast(msgs[m.request.status], 'info');
        }
      } else if (m.type === 'route_changed' && m.request_id === ID) { load(); }
      else if (m.type === 'alerts_changed') { load(); }
    },
  });
  load();
  setInterval(load, 20000);
})();
