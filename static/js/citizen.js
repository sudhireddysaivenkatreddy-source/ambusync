(function () {
  'use strict';
  const { $, esc, api, toast, connectWS, statusChip, sevBadge, isActive, haversine, getPosition, makeMap, ICONS, fitTo, debounce, fmtEta, setEta } = Ambu;

  const map = makeMap('map');
  let pickup = null; let pickupMarker = null; let hospitals = []; const hospMarkers = {}; let hasActive = false; let lastLoad = 0;

  function nearestHospital() {
    if (!pickup || !hospitals.length) return null;
    let best = null;
    hospitals.forEach((h) => {
      const d = haversine(pickup.lat, pickup.lng, h.lat, h.lng);
      if (!best || d < best.d) best = { h: h, d: d };
    });
    return best;
  }

  function refreshHospitalUI() {
    const sel = $('#hospital_id').value;
    const near = nearestHospital();
    $('#nearest-note').textContent = near ? 'Nearest: ' + near.h.name + ' (' + (near.d / 1000).toFixed(1) + ' km straight-line)' : 'Place the pickup pin to find the nearest hospital.';
    const chosen = sel === 'auto' ? (near && near.h.id) : Number(sel);
    hospitals.forEach((h) => hospMarkers[h.id].setIcon(ICONS.hosp(h.id === chosen)));
  }

  function setPickup(lat, lng, pan) {
    pickup = { lat: lat, lng: lng };
    if (!pickupMarker) {
      pickupMarker = L.marker([lat, lng], { icon: ICONS.pin(), draggable: true }).addTo(map);
      pickupMarker.on('dragend', () => { const p = pickupMarker.getLatLng(); setPickup(p.lat, p.lng, false); });
    } else {
      pickupMarker.setLatLng([lat, lng]);
    }
    $('#pickup-text').textContent = 'Pickup pin set (' + lat.toFixed(5) + ', ' + lng.toFixed(5) + ')';
    if (pan) map.setView([lat, lng], Math.max(map.getZoom(), 15));
    refreshHospitalUI();
  }

  map.on('click', (e) => { if (!hasActive) setPickup(e.latlng.lat, e.latlng.lng, false); });

  $('#btn-gps').addEventListener('click', async (e) => {
    const btn = e.currentTarget; btn.disabled = true; btn.textContent = 'Locating...';
    try { const p = await getPosition(); setPickup(p.lat, p.lng, true); }
    catch (err) { toast(err.message, 'warn'); }
    finally { btn.disabled = false; btn.textContent = '📍 Use my current location'; }
  });
  $('#hospital_id').addEventListener('change', refreshHospitalUI);
  $('#btn-reset').addEventListener('click', () => {
    if (pickupMarker) { map.removeLayer(pickupMarker); pickupMarker = null; }
    pickup = null; $('#pickup-text').textContent = 'Tap the map to place the pickup pin.';
    $('#form-error').hidden = true;
    setTimeout(refreshHospitalUI, 0);
  });

  function showError(msg) {
    const box = $('#form-error');
    box.hidden = !msg; box.textContent = msg || '';
    if (msg) box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }

  $('#request-form').addEventListener('submit', async (e) => {
    e.preventDefault(); showError('');
    if (!pickup) { showError('Tap the map to place the pickup pin first.'); return; }
    const sel = $('#hospital_id').value;
    const near = nearestHospital();
    const hospitalId = sel === 'auto' ? (near && near.h.id) : Number(sel);
    if (!hospitalId) { showError('Choose a destination hospital.'); return; }
    const sev = document.querySelector('input[name=severity]:checked');
    const payload = {
      patient_name: $('#patient_name').value, patient_age: $('#patient_age').value, contact_phone: $('#contact_phone').value,
      emergency_type: $('#emergency_type').value, severity: sev ? sev.value : '', notes: $('#notes').value,
      pickup_lat: pickup.lat, pickup_lng: pickup.lng, pickup_address: $('#pickup_address').value, hospital_id: hospitalId,
    };
    const btn = $('#btn-submit'); btn.disabled = true; btn.textContent = 'Sending request...';
    try {
      const res = await api('POST', '/api/requests', payload);
      window.location.href = '/track/' + res.id;
    } catch (err) {
      showError(err.message); btn.disabled = false; btn.textContent = '＋ Submit ambulance request';
    }
  });

  function etaOf(r) {
    const m = r.metrics || {};
    return r.status === 'to_hospital' ? m.eta_hospital_s : (['assigned', 'to_pickup'].includes(r.status) ? m.eta_pickup_s : null);
  }

  function render(list) {
    const mine = list;
    const latest = mine[0];
    const active = mine.find((r) => isActive(r.status));
    hasActive = !!active;
    $('#requestCount').textContent = mine.length;
    $('#statusStat').textContent = latest ? ((Ambu.STATUS[latest.status] || [latest.status])[0]) : 'No request';
    const eta = active ? etaOf(active) : null;
    setEta($('#etaStat'), eta);
    if (eta == null) $('#etaStat').textContent = '--';

    $('#form-wrap').hidden = hasActive; $('#active-wrap').hidden = !hasActive;
    if (active) {
      $('#active-note').innerHTML = '<b>You have an active request (#' + active.id + ')</b><div class="mt-2">' + statusChip(active.status) + ' ' + sevBadge(active.severity) +
        '</div><p class="small mb-0 mt-2">' + esc(active.emergency_type) + ' for ' + esc(active.patient_name) + '. Only one active request is allowed at a time.</p>';
      $('#active-link').href = '/track/' + active.id;
      $('#map-caption').textContent = 'You can follow the ambulance live on the tracking page.';
    } else {
      $('#map-caption').textContent = 'Tap the map to place the pickup pin; drag the pin to adjust it.';
    }
    $('#latestRequest').className = latest ? '' : 'empty-state';
    $('#latestRequest').innerHTML = latest ? '<div class="notification"><b>Request #' + latest.id + '</b><br>' + statusChip(latest.status) +
      '<p class="mb-1 mt-2 small">' + esc(latest.patient_name) + ' · ' + sevBadge(latest.severity) + '</p>' +
      '<p class="mb-1 small">Driver: ' + esc(latest.driver ? latest.driver.name + ' (' + latest.ambulance.reg_number + ')' : 'Not assigned yet') + '</p>' +
      '<p class="mb-0 small">Hospital: ' + esc(latest.hospital.name) + '</p>' +
      '<a class="btn btn-sm btn-outline-primary mt-3" href="/track/' + latest.id + '">Open live tracking</a></div>'
      : 'Your submitted request and assignment details will appear here.';

    $('#citizenRequests').innerHTML = mine.length ? mine.map((r) => '<tr><td>' + esc(r.patient_name) + '</td><td>' + esc(r.pickup.address || '-') + '</td><td>' + esc(r.hospital.name) +
      '</td><td>' + sevBadge(r.severity) + '</td><td>' + statusChip(r.status) + '</td><td class="tnum">' + (isActive(r.status) && etaOf(r) != null ? fmtEta(etaOf(r)) : '--') +
      '</td><td><a class="btn btn-sm btn-outline-primary" href="/track/' + r.id + '">View</a></td></tr>').join('')
      : '<tr><td colspan="7" class="text-center muted">No requests yet.</td></tr>';
  }

  const load = debounce(async () => {
    try { render(await api('GET', '/api/my/requests')); lastLoad = Date.now(); } catch (err) { toast(err.message, 'error'); }
  }, 150);

  (async function init() {
    try {
      hospitals = await api('GET', '/api/hospitals');
      hospitals.forEach((h) => {
        hospMarkers[h.id] = L.marker([h.lat, h.lng], { icon: ICONS.hosp(false), title: h.name }).addTo(map).bindTooltip(h.name);
        $('#hospital_id').insertAdjacentHTML('beforeend', '<option value="' + h.id + '">' + esc(h.name) + '</option>');
      });
      fitTo(map, hospitals.map((h) => [h.lat, h.lng]), 13);
      refreshHospitalUI();
    } catch (err) { toast(err.message, 'error'); }
    load();
    connectWS({ onMessage: (m) => { if (m.type === 'request_update') load(); else if (m.type === 'tracking' && Date.now() - lastLoad > 10000) load(); }, onOpen: (first) => { if (!first) load(); } });
  })();
})();
