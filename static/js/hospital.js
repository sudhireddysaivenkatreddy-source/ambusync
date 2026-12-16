(function () {
  'use strict';
  const { $, esc, api, toast, beep, connectWS, sevBadge, statusChip, setEta, fmtEta, makeMap, ICONS, fitTo, debounce } = Ambu;
  const map = makeMap('map');
  const ambLayer = L.layerGroup().addTo(map); const ambMarkers = {};
  let hospital = null; let rows = []; let selected = null; let known = new Set(); let first = true; let hospMk = null;

  const WHERE = { assigned: 'Ambulance dispatched', to_pickup: 'Ambulance collecting patient', to_hospital: 'Patient on board', completed: 'Arrived' };
  function etaOf(r) { return r.metrics && r.metrics.eta_hospital_s; }

  function renderTable() {
    const inc = rows.filter((r) => r.status !== 'completed');
    $('#incomingCount').textContent = inc.length;
    $('#highCount').textContent = inc.filter((r) => r.severity === 'critical').length;
    $('#hospitalRequests').innerHTML = rows.length ? rows.map((r) => '<tr data-row="' + r.id + '" style="cursor:pointer"' + (selected === r.id ? ' class="table-active"' : '') + '><td class="fw-semibold">' +
      esc(r.patient_name) + ', ' + esc(r.patient_age) + '</td><td>' + esc(r.emergency_type) + '</td><td>' + sevBadge(r.severity) + '</td><td>' +
      (r.ambulance ? esc(r.ambulance.reg_number) : '-') + '</td><td class="tnum" data-row-eta="' + r.id + '">' + (r.status === 'completed' ? '--' : fmtEta(etaOf(r))) + '</td><td>' + statusChip(r.status) + '</td></tr>').join('')
      : '<tr><td colspan="6" class="text-center muted">No ambulances are heading here right now.</td></tr>';
    rows.filter((r) => r.status !== 'completed').forEach((r) => setEta($('[data-row-eta="' + r.id + '"]'), etaOf(r)));
    renderDetails();
  }

  function renderDetails() {
    const r = rows.find((x) => x.id === selected);
    if (!r) { $('#hospitalDetails').className = 'empty-state'; $('#hospitalDetails').textContent = 'Select a patient row to view details.'; return; }
    $('#hospitalDetails').className = '';
    $('#hospitalDetails').innerHTML = '<dl class="kv"><dt>Patient</dt><dd class="fw-semibold">' + esc(r.patient_name) + ', ' + esc(r.patient_age) + ' yrs</dd>' +
      '<dt>Emergency</dt><dd>' + esc(r.emergency_type) + ' ' + sevBadge(r.severity) + '</dd>' +
      '<dt>Situation</dt><dd>' + esc(r.notes || 'Not provided') + '</dd>' +
      '<dt>Ambulance</dt><dd>' + (r.ambulance ? esc(r.ambulance.reg_number) + ' (' + esc(r.ambulance.type) + ')' : '-') + '</dd>' +
      '<dt>Progress</dt><dd>' + esc(WHERE[r.status] || r.status) + '</dd>' +
      '<dt>Arrival in</dt><dd class="tnum fw-semibold" data-detail-eta>' + (r.status === 'completed' ? 'Arrived' : fmtEta(etaOf(r))) + '</dd></dl>';
    if (r.status !== 'completed') setEta($('[data-detail-eta]'), etaOf(r));
  }

  function renderMap() {
    if (hospital && hospital.lat != null) {
      if (!hospMk) { hospMk = L.marker([hospital.lat, hospital.lng], { icon: ICONS.hosp(true) }).addTo(map).bindTooltip(hospital.name); fitTo(map, [[hospital.lat, hospital.lng]], 14); }
    }
    const live = rows.filter((r) => ['assigned', 'to_pickup', 'to_hospital'].includes(r.status) && r.ambulance && r.ambulance.lat != null);
    Object.keys(ambMarkers).forEach((id) => { if (!live.find((r) => String(r.id) === id)) { ambLayer.removeLayer(ambMarkers[id]); delete ambMarkers[id]; } });
    live.forEach((r) => {
      const ll = [r.ambulance.lat, r.ambulance.lng];
      if (ambMarkers[r.id]) ambMarkers[r.id].setLatLng(ll);
      else ambMarkers[r.id] = L.marker(ll, { icon: ICONS.amb(true), zIndexOffset: 1000 }).addTo(ambLayer).bindTooltip(r.ambulance.reg_number);
    });
  }

  function render(data) {
    hospital = data.hospital; rows = data.requests;
    $('#hosp-name').textContent = hospital ? hospital.name : 'Hospital coordination portal';
    const approved = !!(hospital && hospital.approved);
    $('#pending-note').hidden = approved || !hospital;
    $('#hospStatus').textContent = !hospital ? 'Not linked' : approved ? 'Active' : 'Awaiting approval';
    const ids = new Set(rows.filter((r) => r.status !== 'completed').map((r) => r.id));
    if (!first) rows.filter((r) => ids.has(r.id) && !known.has(r.id)).forEach((r) => { toast('Incoming: ' + r.emergency_type + ' (' + (Ambu.SEV_LABEL[r.severity] || r.severity) + ' urgency)', 'warn'); beep(); });
    known = ids; first = false;
    renderTable(); renderMap();
  }

  const load = debounce(async () => { try { render(await api('GET', '/api/hospital/board')); } catch (e) { toast(e.message, 'error'); } }, 150);

  document.addEventListener('click', (e) => {
    const tr = e.target.closest('[data-row]');
    if (tr) { selected = Number(tr.dataset.row); renderTable(); }
  });
  $('#btn-refresh').addEventListener('click', load);

  connectWS({
    onOpen: (f) => { if (!f) load(); },
    onMessage: (m) => {
      if (m.type === 'request_update') load();
      else if (m.type === 'tracking') {
        const r = rows.find((x) => x.id === m.request_id);
        if (r) {
          r.metrics = m.metrics; r.status = m.status;
          if (r.ambulance) { r.ambulance.lat = m.lat; r.ambulance.lng = m.lng; }
          setEta($('[data-row-eta="' + r.id + '"]'), m.metrics.eta_hospital_s);
          if (r.id === selected) setEta($('[data-detail-eta]'), m.metrics.eta_hospital_s);
          if (ambMarkers[r.id] && m.lat != null) ambMarkers[r.id].setLatLng([m.lat, m.lng]); else renderMap();
        }
      }
    },
  });
  load(); setInterval(load, 30000);
})();
