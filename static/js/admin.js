(function () {
  'use strict';
  const { $, $$, esc, api, toast, connectWS, fmtEta, fmtTime, statusChip, sevBadge, makeMap, ICONS, fitTo, debounce } = Ambu;
  let D = null;
  const liveMap = makeMap('map-live'); const fleetLayer = L.layerGroup().addTo(liveMap); const ambMarkers = {};
  const maps = {};   // lazily created: junc, hosp  (Leaflet needs a visible container)
  let juncPin = null; let coordGroup = 'new'; let hospPin = null;

  /* ---------- panes (sidebar) ---------- */
  function showPane(name) {
    $$('.pane').forEach((p) => { p.hidden = p.id !== 'pane-' + name; });
    $$('[data-pane]').forEach((b) => b.classList.toggle('active', b.dataset.pane === name));
    if (name === 'overview') liveMap.invalidateSize();
    if (name === 'junctions') ensureJuncMap();
    if (name === 'hospitals') ensureHospMap();
    window.scrollTo({ top: 0 });
  }
  document.addEventListener('click', (e) => { const b = e.target.closest('[data-pane]'); if (b) showPane(b.dataset.pane); });

  /* ---------- rendering ---------- */
  function renderStats() {
    const r = D.stats.requests; const a = D.stats.ambulances;
    const active = (r.assigned || 0) + (r.to_pickup || 0) + (r.to_hospital || 0);
    const items = [['⏳', 'Waiting for ambulance', r.pending || 0], ['🚑', 'Active trips', active], ['✅', 'Completed', r.completed || 0],
      ['🟢', 'Ambulances available', a.available || 0], ['🔴', 'Ambulances on trips', a.busy || 0], ['⚪', 'Offline', a.offline || 0]];
    $('#stats').innerHTML = items.map((i) => '<div class="col-6 col-md-4 col-xl-2"><div class="stat-card"><span class="stat-icon">' + i[0] + '</span><div class="stat-label">' + i[1] + '</div><div class="stat-value">' + i[2] + '</div></div></div>').join('');
    const pendingAmb = D.ambulances.filter((x) => !x.approved).length;
    const pendingHosp = D.hospitals.filter((h) => h.lat == null).length;
    $('#pending-chip').innerHTML = (pendingAmb || pendingHosp) ? '<span class="chip chip-pending"><i></i>' + (pendingAmb + pendingHosp) + ' waiting for approval</span>' : '';
  }

  function renderRequests() {
    const avail = D.ambulances.filter((a) => a.status === 'available' && a.driver_id && a.approved);
    $('#req-body').innerHTML = D.requests.length ? D.requests.map((r) => {
      const eta = r.metrics && (r.status === 'to_hospital' ? r.metrics.eta_hospital_s : r.metrics.eta_pickup_s);
      let act = '<a class="btn btn-sm btn-outline-primary" href="/track/' + r.id + '?as=admin">View</a>';
      if (r.status === 'pending') {
        act = '<div class="d-flex gap-1"><select class="form-select form-select-sm" data-assign-sel="' + r.id + '" aria-label="Ambulance for request ' + r.id + '"><option value="">Assign...</option>' +
          avail.map((a) => '<option value="' + a.id + '">' + esc(a.reg_number) + '</option>').join('') + '</select><button class="btn btn-sm btn-primary" data-assign="' + r.id + '" type="button">Go</button></div>';
      }
      if (['pending', 'assigned', 'to_pickup', 'to_hospital'].includes(r.status)) act += ' <button class="btn btn-sm btn-outline-danger mt-1 mt-xl-0" data-cancel="' + r.id + '" type="button">Cancel</button>';
      return '<tr><td>' + r.id + '</td><td><div class="fw-semibold">' + esc(r.patient_name) + '</div><div class="small muted">' + esc(r.emergency_type) + ' ' + sevBadge(r.severity) + '</div></td>' +
        '<td>' + statusChip(r.status) + '<div class="small muted mt-1">' + esc(r.hospital.name) + '</div></td><td>' + esc(r.ambulance ? r.ambulance.reg_number : '-') + '</td>' +
        '<td class="tnum">' + (['assigned', 'to_pickup', 'to_hospital'].includes(r.status) ? fmtEta(eta) : '-') + '</td><td>' + act + '</td></tr>';
    }).join('') : '<tr><td colspan="6" class="empty">No requests yet.</td></tr>';
  }

  function drivers() { return D.users.filter((u) => u.role === 'driver'); }
  function renderFleet() {
    const used = new Set(D.ambulances.map((a) => a.driver_id).filter(Boolean));
    $('#amb-body').innerHTML = D.ambulances.length ? D.ambulances.map((a) => {
      const opts = '<option value="">No driver</option>' + drivers().filter((d) => !used.has(d.id) || d.id === a.driver_id)
        .map((d) => '<option value="' + d.id + '"' + (d.id === a.driver_id ? ' selected' : '') + '>' + esc(d.name) + '</option>').join('');
      const chip = !a.approved ? 'chip-pending' : a.status === 'available' ? 'chip-go' : a.status === 'busy' ? 'chip-active' : '';
      const label = !a.approved ? 'Awaiting approval' : a.status;
      const approveBtn = a.approved ? '' : '<button class="btn btn-sm btn-primary me-1" data-approve="' + a.id + '" type="button">Approve</button>';
      return '<tr><td class="fw-semibold">' + esc(a.reg_number) + (a.licence_no ? '<div class="small muted">Licence ' + esc(a.licence_no) + '</div>' : '') + '</td><td>' + esc(a.type) + '</td><td><span class="chip ' + chip + '"><i></i>' + label + '</span></td>' +
        '<td><select class="form-select form-select-sm" data-amb-driver="' + a.id + '" ' + (a.status === 'busy' ? 'disabled' : '') + ' aria-label="Driver for ' + esc(a.reg_number) + '">' + opts + '</select></td>' +
        '<td class="text-end text-nowrap">' + approveBtn + '<button class="btn btn-sm btn-outline-danger" data-amb-del="' + a.id + '" ' + (a.status === 'busy' ? 'disabled' : '') + ' type="button">Remove</button></td></tr>';
    }).join('') : '<tr><td colspan="5" class="empty">No ambulances yet.</td></tr>';
    const free = drivers().filter((d) => !used.has(d.id));
    $('#amb-driver').innerHTML = '<option value="">No driver yet</option>' + free.map((d) => '<option value="' + d.id + '">' + esc(d.name) + '</option>').join('');
  }

  function renderPeople() {
    const label = { patient: 'Citizen', driver: 'Driver', police: 'Traffic police', hospital: 'Hospital', admin: 'Administrator' };
    $('#user-body').innerHTML = D.users.map((u) => '<tr><td class="fw-semibold">' + esc(u.name) + '</td><td>' + esc(u.email) + '</td><td>' + esc(u.phone) + '</td><td><span class="chip chip-active">' + esc(label[u.role] || u.role) + '</span></td></tr>').join('');
  }

  function renderJunctions() {
    const police = D.users.filter((u) => u.role === 'police');
    $('#j-police').innerHTML = '<option value="">Unassigned</option>' + police.map((p) => '<option value="' + p.id + '">' + esc(p.name) + '</option>').join('');
    $('#junc-body').innerHTML = D.junctions.length ? D.junctions.map((j) => '<div class="row-item"><div class="d-flex justify-content-between gap-2"><div class="fw-semibold">' + esc(j.name) +
      (j.police_id ? (j.police_active ? ' <span class="chip chip-go">Officer on duty</span>' : ' <span class="chip chip-pending">Officer off duty</span>') : ' <span class="chip chip-bad">No officer</span>') +
      (j.congested ? ' <span class="chip chip-bad">Congested</span>' : '') + '</div><button class="btn btn-sm btn-outline-danger" data-junc-del="' + j.id + '" type="button">Delete</button></div>' +
      '<select class="form-select form-select-sm mt-2" data-junc-police="' + j.id + '" aria-label="Police for ' + esc(j.name) + '"><option value="">Unassigned</option>' +
      police.map((p) => '<option value="' + p.id + '"' + (p.id === j.police_id ? ' selected' : '') + '>' + esc(p.name) + '</option>').join('') + '</select></div>').join('')
      : '<div class="empty">No junctions yet.</div>';
    drawJuncMap();
  }

  function hospUserOptions(current) {
    const linked = new Set(D.hospitals.map((h) => h.user_id).filter(Boolean));
    return '<option value="">No portal account</option>' + D.users.filter((u) => u.role === 'hospital' && (!linked.has(u.id) || u.id === current))
      .map((u) => '<option value="' + u.id + '"' + (u.id === current ? ' selected' : '') + '>' + esc(u.name) + ' (' + esc(u.email) + ')</option>').join('');
  }
  function renderHospitals() {
    $('#h-user').innerHTML = hospUserOptions(null);
    $('#hosp-body').innerHTML = D.hospitals.length ? D.hospitals.map((h) => {
      const pending = h.lat == null;
      return '<div class="row-item"><div class="d-flex justify-content-between align-items-start gap-2"><div><div class="fw-semibold">' + esc(h.name) + '</div><div class="small muted">' + esc(h.address || '') +
        (h.contact_person ? ' · Contact: ' + esc(h.contact_person) : '') + (h.phone ? ' · ' + esc(h.phone) : '') + '</div></div>' +
        (pending ? '<span class="chip chip-pending"><i></i>Needs map location</span>' : '<span class="chip chip-go"><i></i>Active</span>') + '</div>' +
        '<div class="row g-2 mt-1"><div class="col-sm-6"><input class="form-control form-control-sm" placeholder="Latitude" aria-label="Latitude for ' + esc(h.name) + '" data-coord-group="h' + h.id + '" data-coord="lat" value="' + (h.lat != null ? h.lat : '') + '"></div>' +
        '<div class="col-sm-6"><input class="form-control form-control-sm" placeholder="Longitude" aria-label="Longitude for ' + esc(h.name) + '" data-coord-group="h' + h.id + '" data-coord="lng" value="' + (h.lng != null ? h.lng : '') + '"></div>' +
        '<div class="col-sm-8"><select class="form-select form-select-sm" data-hosp-user="' + h.id + '" aria-label="Portal account for ' + esc(h.name) + '">' + hospUserOptions(h.user_id) + '</select></div>' +
        '<div class="col-sm-4 d-grid"><button class="btn btn-sm ' + (pending ? 'btn-primary' : 'btn-outline-primary') + '" data-hosp-save="' + h.id + '" type="button">' + (pending ? 'Activate' : 'Save location') + '</button></div></div></div>';
    }).join('') : '<div class="empty">No hospitals yet.</div>';
    drawHospMap();
  }

  function renderEvents() {
    $('#events').innerHTML = D.events.length ? D.events.map((e) => '<div class="ev"><span class="muted tnum">' + fmtTime(e.created_at) + '</span> · ' + esc(e.message) + '</div>').join('') : '<div class="empty">No activity yet.</div>';
  }

  function renderFleetMap() {
    fleetLayer.clearLayers(); Object.keys(ambMarkers).forEach((k) => delete ambMarkers[k]);
    const pts = [];
    D.ambulances.filter((a) => a.lat != null).forEach((a) => {
      const color = a.status === 'busy' ? '#e34d5b' : a.status === 'available' ? '#16a477' : '#8a9bab';
      const icon = L.divIcon({ className: 'mk-wrap', iconSize: [28, 28], iconAnchor: [14, 14],
        html: '<div class="mk" style="width:28px;height:28px;border-radius:9px;border:2px solid #fff;background:' + color + ';box-shadow:0 3px 8px #12304a55;font-size:.65rem">' + esc(a.type || 'A') + '</div>' });
      ambMarkers[a.id] = L.marker([a.lat, a.lng], { icon: icon }).addTo(fleetLayer).bindTooltip(a.reg_number + ' (' + a.status + ')');
      pts.push([a.lat, a.lng]);
    });
    const hs = D.hospitals.filter((h) => h.lat != null);
    hs.forEach((h) => L.marker([h.lat, h.lng], { icon: ICONS.hosp(false) }).addTo(fleetLayer).bindTooltip(h.name));
    D.junctions.forEach((j) => L.marker([j.lat, j.lng], { icon: ICONS.junc(j.congested ? 'congested' : '') }).addTo(fleetLayer).bindTooltip(j.name));
    if (!renderFleetMap.done && (pts.length || hs.length)) { fitTo(liveMap, pts.concat(hs.map((h) => [h.lat, h.lng])), 13); renderFleetMap.done = true; }
  }

  function renderAll() { renderStats(); renderRequests(); renderFleet(); renderPeople(); renderJunctions(); renderHospitals(); renderEvents(); renderFleetMap(); }

  const load = debounce(async () => {
    try { D = await api('GET', '/api/admin/overview'); renderAll(); } catch (err) { toast(err.message, 'error'); }
  }, 200);

  /* ---------- lazy maps for junction and hospital positions ---------- */
  let juncLayer = null; let hospLayer = null;
  function ensureJuncMap() {
    if (!maps.junc) {
      maps.junc = makeMap('map-junc'); juncLayer = L.layerGroup().addTo(maps.junc);
      maps.junc.on('click', (e) => {
        $('#j-lat').value = e.latlng.lat.toFixed(6); $('#j-lng').value = e.latlng.lng.toFixed(6);
        if (juncPin) juncPin.setLatLng(e.latlng); else juncPin = L.marker(e.latlng, { icon: ICONS.pin() }).addTo(maps.junc);
      });
      if (D) { drawJuncMap(); fitTo(maps.junc, D.junctions.map((j) => [j.lat, j.lng]), 13); }
    }
    setTimeout(() => maps.junc.invalidateSize(), 50);
  }
  function drawJuncMap() {
    if (!maps.junc || !D) return;
    juncLayer.clearLayers();
    D.junctions.forEach((j) => L.marker([j.lat, j.lng], { icon: ICONS.junc(j.congested ? 'congested' : '') }).addTo(juncLayer).bindTooltip(j.name));
  }
  function ensureHospMap() {
    if (!maps.hosp) {
      maps.hosp = makeMap('map-hosp'); hospLayer = L.layerGroup().addTo(maps.hosp);
      maps.hosp.on('click', (e) => {
        $$('[data-coord-group="' + coordGroup + '"]').forEach((i) => { i.value = e.latlng[i.dataset.coord === 'lat' ? 'lat' : 'lng'].toFixed(6); });
        if (hospPin) hospPin.setLatLng(e.latlng); else hospPin = L.marker(e.latlng, { icon: ICONS.pin() }).addTo(maps.hosp);
      });
      if (D) { drawHospMap(); fitTo(maps.hosp, D.hospitals.filter((h) => h.lat != null).map((h) => [h.lat, h.lng]), 13); }
    }
    setTimeout(() => maps.hosp.invalidateSize(), 50);
  }
  function drawHospMap() {
    if (!maps.hosp || !D) return;
    hospLayer.clearLayers();
    D.hospitals.filter((h) => h.lat != null).forEach((h) => L.marker([h.lat, h.lng], { icon: ICONS.hosp(false) }).addTo(hospLayer).bindTooltip(h.name));
  }
  document.addEventListener('focusin', (e) => { const g = e.target.dataset && e.target.dataset.coordGroup; if (g) coordGroup = g; });

  /* ---------- actions ---------- */
  async function act(fn, okMsg) {
    try { await fn(); if (okMsg) toast(okMsg, 'ok'); } catch (err) { toast(err.message, 'error'); }
    load();
  }

  document.addEventListener('click', (e) => {
    const t = e.target.closest('button'); if (!t) return;
    if (t.dataset.assign) {
      const sel = $('[data-assign-sel="' + t.dataset.assign + '"]');
      if (!sel.value) { toast('Choose an ambulance first.', 'warn'); return; }
      act(() => api('POST', '/api/admin/requests/' + t.dataset.assign + '/assign', { ambulance_id: Number(sel.value) }), 'Ambulance assigned.');
    } else if (t.dataset.cancel) {
      if (window.confirm('Cancel request #' + t.dataset.cancel + '?')) act(() => api('POST', '/api/requests/' + t.dataset.cancel + '/cancel'), 'Request cancelled.');
    } else if (t.dataset.approve) {
      act(() => api('PATCH', '/api/admin/ambulances/' + t.dataset.approve, { approved: true }), 'Ambulance approved.');
    } else if (t.dataset.ambDel) {
      if (window.confirm('Remove this ambulance?')) act(() => api('DELETE', '/api/admin/ambulances/' + t.dataset.ambDel), 'Ambulance removed.');
    } else if (t.dataset.juncDel) {
      if (window.confirm('Delete this junction?')) act(() => api('DELETE', '/api/admin/junctions/' + t.dataset.juncDel), 'Junction deleted.');
    } else if (t.dataset.hospSave) {
      const id = t.dataset.hospSave;
      const lat = $('[data-coord-group="h' + id + '"][data-coord="lat"]').value; const lng = $('[data-coord-group="h' + id + '"][data-coord="lng"]').value;
      act(() => api('PATCH', '/api/admin/hospitals/' + id, { lat: lat, lng: lng }), 'Hospital location saved.');
    }
  });
  document.addEventListener('change', (e) => {
    const s = e.target;
    if (s.dataset.ambDriver) act(() => api('PATCH', '/api/admin/ambulances/' + s.dataset.ambDriver, { driver_id: s.value || null }), 'Driver updated.');
    if (s.dataset.juncPolice) act(() => api('PATCH', '/api/admin/junctions/' + s.dataset.juncPolice, { police_id: s.value || null }), 'Junction updated.');
    if (s.dataset.hospUser) act(() => api('PATCH', '/api/admin/hospitals/' + s.dataset.hospUser, { user_id: s.value || null }), 'Hospital account updated.');
  });

  function bindForm(id, build, ok, after) {
    $(id).addEventListener('submit', (e) => {
      e.preventDefault();
      const form = e.currentTarget;
      act(async () => { const [method, url, body] = build(); await api(method, url, body); form.reset(); if (after) after(); }, ok);
    });
  }
  bindForm('#form-amb', () => ['POST', '/api/admin/ambulances', { reg_number: $('#amb-reg').value, type: $('#amb-type').value, driver_id: $('#amb-driver').value || null }], 'Ambulance added.');
  bindForm('#form-user', () => ['POST', '/api/admin/users', { name: $('#u-name').value, email: $('#u-email').value, phone: $('#u-phone').value, role: $('#u-role').value, password: $('#u-pass').value }], 'Account created.');
  bindForm('#form-junc', () => ['POST', '/api/admin/junctions', { name: $('#j-name').value, lat: $('#j-lat').value, lng: $('#j-lng').value, police_id: $('#j-police').value || null }], 'Junction added.',
    () => { if (juncPin && maps.junc) { maps.junc.removeLayer(juncPin); juncPin = null; } });
  bindForm('#form-hosp', () => ['POST', '/api/admin/hospitals', { name: $('#h-name').value, address: $('#h-addr').value, phone: $('#h-phone').value, lat: $('#h-lat').value, lng: $('#h-lng').value, user_id: $('#h-user').value || null }], 'Hospital added.',
    () => { if (hospPin && maps.hosp) { maps.hosp.removeLayer(hospPin); hospPin = null; } });

  /* ---------- live updates ---------- */
  connectWS({
    onOpen: (first) => { if (!first) load(); },
    onMessage: (m) => {
      if (m.type === 'request_update' || m.type === 'fleet_changed' || m.type === 'alerts_changed' || m.type === 'junction_update') load();
      else if (m.type === 'event' && D) { D.events.unshift(m.event); D.events = D.events.slice(0, 50); renderEvents(); }
      else if (m.type === 'ambulance_position' && D) {
        const a = D.ambulances.find((x) => x.id === m.ambulance_id);
        if (a) { a.lat = m.lat; a.lng = m.lng; }
        if (ambMarkers[m.ambulance_id]) ambMarkers[m.ambulance_id].setLatLng([m.lat, m.lng]); else renderFleetMap();
      }
    },
  });
  load();
})();
