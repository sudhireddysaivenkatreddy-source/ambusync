(function () {
  'use strict';
  const { $, $$, esc, api, toast, unlockAudio, audioReady, alarmStart, alarmStop, alarmTest, connectWS, fmtDist, fmtEta, sevBadge, setEta, askNotify, pushNotify, makeMap, ICONS, fitTo, debounce } = Ambu;

  const map = makeMap('map');
  const markers = {}; let alerts = []; let myJunctions = []; let seenApproaching = new Set(); let firstLoad = true; let fitted = false; let active = false;
  let unassigned = []; const freeMarkers = {}; let silenced = new Set(); let editor = null; let draft = null; let titleTimer = null;
  const baseTitle = document.title;

  function rowHtml(a) {
    const cls = a.status === 'approaching' ? (a.acknowledged ? 'go' : 'approaching') : a.status === 'cleared' ? 'cleared' : '';
    let right = '';
    if (a.status === 'cleared') right = '<span class="chip chip-done"><i></i>Crossed</span>';
    else {
      right = '<div><div class="alert-eta" data-eta-id="' + a.id + '">--:--</div><div class="small text-muted text-end">' + fmtDist(a.remaining_m) + '</div></div>';
    }
    let action = '';
    if (a.status !== 'cleared') {
      action = a.acknowledged ? '<span class="chip chip-go mt-2"><i></i>Signal priority active</span>'
        : '<button class="btn btn-sm btn-go mt-2" data-ack="' + a.id + '" type="button">Acknowledge and activate signal priority</button>';
    }
    return '<div class="alert-row ' + cls + '" data-alert="' + a.id + '"><div><div class="fw-bold">' + esc(a.junction_name) +
      (a.congested ? ' <span class="chip chip-bad">Congested</span>' : '') + '</div>' +
      '<div class="small">Ambulance <b>' + esc(a.ambulance || '-') + '</b> ' + sevBadge(a.severity) + ' &middot; ' + esc(a.emergency_type) + '</div>' +
      '<div class="small text-muted">' + esc(a.direction) + ' &middot; to ' + esc(a.hospital) + '</div>' + action + '</div>' + right + '</div>';
  }

  function render() {
    const by = (s) => alerts.filter((a) => a.status === s);
    const fill = (id, list, empty) => { $(id).innerHTML = list.length ? list.map(rowHtml).join('') : '<div class="empty">' + empty + '</div>'; };
    fill('#list-approaching', by('approaching'), 'Nothing approaching. You will be alerted here.');
    fill('#list-scheduled', by('scheduled'), 'No ambulances are routed through your junctions.');
    fill('#list-cleared', by('cleared'), 'Nothing yet.');
    alerts.forEach((a) => { if (a.status !== 'cleared') setEta($('[data-eta-id="' + a.id + '"]'), a.eta_s); });
    const n = by('approaching').length;
    $('#summary').innerHTML = n ? '<span class="chip chip-pending"><i></i>' + n + ' approaching</span>' : '<span class="chip chip-go"><i></i>All clear</span>';
    $('#stat-approaching').textContent = n;
    $('#stat-scheduled').textContent = by('scheduled').length;
    $('#stat-junctions').textContent = myJunctions.length;
    $('#stat-congested').textContent = myJunctions.filter((j) => j.congested).length;
    $('#no-junctions').hidden = myJunctions.length > 0;
    renderJunctions(); renderUnassigned(); renderMap(); updateSignalFocus(); syncAlarm();
  }

  function junctionState(j) {
    const mine = alerts.filter((a) => a.junction_id === j.id && a.status !== 'cleared');
    if (mine.some((a) => a.status === 'approaching' && a.acknowledged)) return 'go';
    if (mine.some((a) => a.status === 'approaching')) return 'approaching';
    return j.congested ? 'congested' : '';
  }

  function renderJunctions() {
    $('#my-junctions').innerHTML = myJunctions.length ? myJunctions.map((j) => '<div class="row-item d-flex justify-content-between align-items-center flex-wrap gap-2"><div><div class="fw-semibold">' + esc(j.name) +
      '</div><div class="small ' + (j.congested ? 'text-danger' : 'text-muted') + '">' + (j.congested ? 'Congested' + (j.congestion_note ? ': ' + esc(j.congestion_note) : '') : 'Traffic flowing') + '</div></div>' +
      '<div class="d-flex flex-wrap gap-1">' +
      (j.congested ? '<button class="btn btn-sm btn-outline-secondary" data-clear="' + j.id + '" type="button">Clear congestion</button>'
        : '<button class="btn btn-sm btn-outline-danger" data-jam="' + j.id + '" type="button">Report congestion</button>') +
      '<button class="btn btn-sm btn-outline-primary" data-edit="' + j.id + '" type="button">Edit</button>' +
      '<button class="btn btn-sm btn-outline-secondary" data-release="' + j.id + '" type="button">Release</button></div></div>').join('')
      : '<div class="empty">No junctions yet. Use <b>+ Add junction</b> or pick one up below.</div>';
  }

  function renderUnassigned() {
    $('#list-unassigned').innerHTML = unassigned.length ? unassigned.map((j) => '<div class="row-item d-flex justify-content-between align-items-center flex-wrap gap-2"><div><div class="fw-semibold">' + esc(j.name) +
      '</div><div class="small text-muted">' + j.lat.toFixed(4) + ', ' + j.lng.toFixed(4) + '</div></div><div class="d-flex gap-1">' +
      '<button class="btn btn-sm btn-outline-secondary" data-focus="' + j.id + '" type="button">Show</button>' +
      '<button class="btn btn-sm btn-primary" data-claim="' + j.id + '" type="button">Pick up</button></div></div>').join('')
      : '<div class="empty">No free junctions right now.</div>';
  }

  function renderMap() {
    Object.keys(markers).forEach((k) => { map.removeLayer(markers[k]); delete markers[k]; });
    Object.keys(freeMarkers).forEach((k) => { map.removeLayer(freeMarkers[k]); delete freeMarkers[k]; });
    unassigned.forEach((j) => {
      freeMarkers[j.id] = L.marker([j.lat, j.lng], { icon: ICONS.junc('cleared') }).addTo(map).bindTooltip(j.name + ' (free to pick up)');
    });
    myJunctions.forEach((j) => {
      markers[j.id] = L.marker([j.lat, j.lng], { icon: ICONS.junc(junctionState(j)) }).addTo(map).bindTooltip(j.name);
    });
    const pts = myJunctions.concat(unassigned).map((j) => [j.lat, j.lng]);
    if (!fitted && pts.length) { fitTo(map, pts, 14); fitted = true; }
  }

  /* ---- loud alarm + banner ---- */
  function syncAlarm() {
    const urgent = active ? alerts.filter((a) => a.status === 'approaching' && !a.acknowledged) : [];
    urgent.sort((a, b) => (a.eta_s == null ? 1e9 : a.eta_s) - (b.eta_s == null ? 1e9 : b.eta_s));
    const banner = $('#alarm-banner');
    banner.hidden = urgent.length === 0;
    if (urgent.length) {
      const a = urgent[0];
      $('#alarm-text').innerHTML = '<b>' + esc(a.junction_name) + '</b> &middot; ambulance ' + esc(a.ambulance || '') + ' ' + esc(a.direction) + ' &middot; ETA <b class="tnum" data-alarm-eta></b>' +
        (urgent.length > 1 ? ' &middot; +' + (urgent.length - 1) + ' more' : '');
      setEta($('[data-alarm-eta]'), a.eta_s);
      $('#alarm-ack').dataset.id = a.id;
    }
    if (urgent.some((a) => !silenced.has(a.id))) alarmStart(); else alarmStop();
    if (urgent.length && !titleTimer) {
      let flip = false;
      titleTimer = setInterval(() => { flip = !flip; document.title = flip ? '🚨 AMBULANCE APPROACHING' : baseTitle; }, 800);
    } else if (!urgent.length && titleTimer) { clearInterval(titleTimer); titleTimer = null; document.title = baseTitle; }
    syncSoundWarn();
  }
  function syncSoundWarn() { $('#sound-warn').hidden = !(active && !audioReady()); }
  setInterval(syncSoundWarn, 1500);

  /* ---- signal simulation ---- */
  let tickN = 0; let focus = null;
  function updateSignalFocus() {
    const appr = alerts.filter((a) => a.status === 'approaching');
    focus = appr.find((a) => a.acknowledged) || appr[0] || null;
    drawSignal();
  }
  function setLight(el, color) { el.className = 'light ' + color; }
  function drawSignal() {
    const amb = $('#light-amb'); const cross = $('#light-cross');
    if (focus && focus.acknowledged) {
      setLight(amb, 'green'); setLight(cross, 'red');
      $('#sig-title').textContent = 'Green corridor at ' + focus.junction_name;
      $('#sig-text').innerHTML = 'Ambulance ' + esc(focus.ambulance) + ' ' + esc(focus.direction) + '. Signal held green, cross traffic stopped. ETA <b class="tnum" data-sig-eta></b>.';
      setEta($('[data-sig-eta]'), focus.eta_s);
      return;
    }
    const p = tickN % 16;
    setLight(amb, p < 6 ? 'green' : p < 8 ? 'amber' : 'red');
    setLight(cross, p < 8 ? 'red' : p < 14 ? 'green' : 'amber');
    if (focus) {
      $('#sig-title').textContent = 'Waiting for your acknowledgement';
      $('#sig-text').textContent = 'Ambulance ' + focus.ambulance + ' is approaching ' + focus.junction_name + '. Activate signal priority to hold the green.';
    } else {
      $('#sig-title').textContent = 'Normal signal cycle';
      $('#sig-text').textContent = 'No ambulance is approaching your junctions right now.';
    }
  }
  setInterval(() => { tickN += 1; drawSignal(); }, 1000);

  /* ---- data ---- */
  function renderDuty() {
    $('#btn-duty').textContent = active ? 'Go off duty' : 'Go active';
    $('#btn-duty').className = 'btn ' + (active ? 'btn-outline-secondary' : 'btn-primary');
    $('#duty-chip').innerHTML = active ? '<span class="chip chip-go"><i></i>On duty</span>' : '<span class="chip"><i></i>Off duty</span>';
    $('#off-duty').hidden = active;
  }

  const load = debounce(async () => {
    try {
      const d = await api('GET', '/api/police/alerts');
      alerts = d.alerts; myJunctions = d.junctions; unassigned = d.unassigned || []; active = !!d.active;
      const nowApproaching = new Set(alerts.filter((a) => a.status === 'approaching').map((a) => a.id));
      if (active) {
        // notify for every approaching ambulance we have not announced yet (also right after going active)
        alerts.filter((a) => a.status === 'approaching' && !seenApproaching.has(a.id)).forEach((a) => {
          const msg = 'Ambulance ' + a.ambulance + ' approaching ' + a.junction_name + ' (' + a.direction + ')';
          toast(msg, 'warn'); pushNotify('AmbuSync: ambulance approaching', msg);
        });
        seenApproaching = nowApproaching;
      } else { seenApproaching = new Set(); silenced = new Set(); }
      firstLoad = false;
      renderDuty(); render();
    } catch (err) { toast(err.message, 'error'); }
  }, 150);

  $('#btn-duty').addEventListener('click', async (e) => {
    const btn = e.currentTarget; btn.disabled = true;
    unlockAudio();                      // allowed because this is a click
    try {
      const res = await api('POST', '/api/police/duty', { active: !active });
      toast(res.active ? 'You are on duty. You will be notified when an ambulance approaches.' : 'You are off duty. Live notifications are paused.', 'ok');
      if (res.active) askNotify();
      seenApproaching = new Set();
      await load();
    } catch (err) { toast(err.message, 'error'); }
    btn.disabled = false;
  });

  /* ---- junction editor (add / edit) ---- */
  function fillPos(ll) { $('#j-lat').value = ll.lat.toFixed(6); $('#j-lng').value = ll.lng.toFixed(6); }
  function setDraft(ll) {
    if (!ll) { if (draft) { map.removeLayer(draft); draft = null; } return; }
    if (!draft) {
      draft = L.marker(ll, { icon: ICONS.pin(), draggable: true, zIndexOffset: 1000 }).addTo(map);
      draft.on('dragend', () => fillPos(draft.getLatLng()));
    } else draft.setLatLng(ll);
  }
  function openEditor(mode, j) {
    editor = { mode: mode, id: j ? j.id : null };
    $('#junction-editor').hidden = false;
    $('#editor-title').textContent = mode === 'add' ? 'Add a new junction' : 'Edit junction';
    $('#j-name').value = j ? j.name : '';
    $('#j-lat').value = j ? j.lat.toFixed(6) : ''; $('#j-lng').value = j ? j.lng.toFixed(6) : '';
    setDraft(j ? [j.lat, j.lng] : null);
    if (j) map.setView([j.lat, j.lng], Math.max(map.getZoom(), 15));
    $('#junction-editor').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    $('#j-name').focus();
  }
  function closeEditor() { editor = null; $('#junction-editor').hidden = true; setDraft(null); }
  map.on('click', (e) => { if (!editor) return; fillPos(e.latlng); setDraft(e.latlng); });
  ['#j-lat', '#j-lng'].forEach((id) => $(id).addEventListener('change', () => {
    const la = parseFloat($('#j-lat').value); const ln = parseFloat($('#j-lng').value);
    if (!isNaN(la) && !isNaN(ln)) setDraft([la, ln]);
  }));
  $('#btn-add-junction').addEventListener('click', () => openEditor('add'));
  $('#btn-cancel-junction').addEventListener('click', closeEditor);
  $('#form-junction').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!editor) return;
    const btn = $('#btn-save-junction'); btn.disabled = true;
    const payload = { name: $('#j-name').value, lat: $('#j-lat').value, lng: $('#j-lng').value };
    try {
      if (editor.mode === 'add') { await api('POST', '/api/police/junctions', payload); toast('Junction added. You will be alerted when an ambulance is routed through it.', 'ok'); }
      else { await api('PATCH', '/api/police/junctions/' + editor.id, payload); toast('Junction updated.', 'ok'); }
      closeEditor(); load();
    } catch (err) { toast(err.message, 'error'); }
    btn.disabled = false;
  });

  /* ---- alarm buttons ---- */
  $('#btn-test-alarm').addEventListener('click', async () => {
    await alarmTest();
    toast(audioReady() ? 'Playing the alarm. If you could not hear it, turn up your device volume.' : 'Your browser blocked the sound. Check the site sound permission.', audioReady() ? 'info' : 'warn');
    syncSoundWarn();
  });
  $('#btn-enable-sound').addEventListener('click', async () => { await unlockAudio(); syncSoundWarn(); syncAlarm(); });
  $('#alarm-silence').addEventListener('click', () => {
    alerts.filter((a) => a.status === 'approaching' && !a.acknowledged).forEach((a) => silenced.add(a.id));
    syncAlarm();
  });
  $('#alarm-ack').addEventListener('click', async (e) => {
    const id = e.currentTarget.dataset.id; if (!id) return;
    try { await api('POST', '/api/alerts/' + id + '/ack'); toast('Signal priority activated.', 'ok'); } catch (err) { toast(err.message, 'error'); }
    load();
  });

  document.addEventListener('click', async (e) => {
    const ack = e.target.closest('[data-ack]'); const jam = e.target.closest('[data-jam]'); const clr = e.target.closest('[data-clear]');
    const edit = e.target.closest('[data-edit]'); const rel = e.target.closest('[data-release]');
    const claim = e.target.closest('[data-claim]'); const focusBtn = e.target.closest('[data-focus]');
    try {
      if (ack) { ack.disabled = true; await api('POST', '/api/alerts/' + ack.dataset.ack + '/ack'); toast('Signal priority activated.', 'ok'); load(); }
      if (jam) {
        const note = window.prompt('Briefly describe the congestion (optional):', '');
        if (note === null) return;
        await api('POST', '/api/junctions/' + jam.dataset.jam + '/congestion', { congested: true, note: note });
        toast('Congestion reported. Drivers on routes through here are advised.', 'ok'); load();
      }
      if (clr) { await api('POST', '/api/junctions/' + clr.dataset.clear + '/congestion', { congested: false }); toast('Congestion cleared.', 'ok'); load(); }
      if (edit) { const j = myJunctions.find((x) => x.id === Number(edit.dataset.edit)); if (j) openEditor('edit', j); }
      if (rel) {
        const j = myJunctions.find((x) => x.id === Number(rel.dataset.release));
        if (!window.confirm('Release "' + (j ? j.name : 'this junction') + '"? You will stop receiving its alerts and another officer can pick it up.')) return;
        await api('POST', '/api/police/junctions/' + rel.dataset.release + '/release'); toast('Junction released.', 'ok'); load();
      }
      if (claim) { claim.disabled = true; await api('POST', '/api/police/junctions/' + claim.dataset.claim + '/claim'); toast('Junction picked up. It is now yours.', 'ok'); load(); }
      if (focusBtn) {
        const j = unassigned.find((x) => x.id === Number(focusBtn.dataset.focus));
        if (j) { map.setView([j.lat, j.lng], 16); if (freeMarkers[j.id]) freeMarkers[j.id].openTooltip(); $('#map').scrollIntoView({ block: 'nearest', behavior: 'smooth' }); }
      }
    } catch (err) { toast(err.message, 'error'); load(); }
  });

  connectWS({
    onOpen: (first) => { if (!first) load(); },
    onMessage: (m) => {
      if (m.type === 'alerts_changed' || m.type === 'junction_update') load();
      else if (m.type === 'alert_eta') {
        m.items.forEach((it) => {
          const a = alerts.find((x) => x.id === it.id);
          if (a) { a.eta_s = it.eta_s; a.remaining_m = it.remaining_m; setEta($('[data-eta-id="' + it.id + '"]'), it.eta_s); }
          if (focus && focus.id === it.id) setEta($('[data-sig-eta]'), it.eta_s);
        });
      }
    },
  });
  load();
})();
