/* AmbuSync shared helpers: API calls, toasts, WebSocket, map + formatting utilities. */
(function () {
  'use strict';
  const A = window.AMBU || {};

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (c) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  /* ---------- API ---------- */
  async function api(method, url, body) {
    const opts = { method, credentials: 'same-origin', headers: { 'X-CSRF-Token': A.csrf, Accept: 'application/json' } };
    if (A.role) opts.headers['X-Portal'] = A.role;   // lets one browser hold several portal logins
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    let res;
    try { res = await fetch(url, opts); } catch (e) { throw new Error('Network problem. Please check your connection.'); }
    let data = null;
    try { data = await res.json(); } catch (e) { /* no body */ }
    if (res.status === 401) { window.location.href = '/login'; throw new Error('Please sign in again.'); }
    if (!res.ok) throw new Error((data && data.error) || 'Something went wrong. Please try again.');
    return data;
  }

  /* ---------- toasts ---------- */
  function toast(message, kind) {
    const host = document.getElementById('toasts');
    if (!host || !window.bootstrap) { return; }
    const colors = { ok: 'text-bg-success', error: 'text-bg-danger', warn: 'text-bg-warning', info: 'text-bg-dark' };
    const el = document.createElement('div');
    el.className = 'toast align-items-center border-0 ' + (colors[kind] || colors.info);
    el.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    el.innerHTML = '<div class="d-flex"><div class="toast-body">' + esc(message) +
      '</div><button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast" aria-label="Close"></button></div>';
    host.appendChild(el);
    const t = new bootstrap.Toast(el, { delay: kind === 'error' ? 6000 : 4000 });
    el.addEventListener('hidden.bs.toast', () => el.remove());
    t.show();
  }

  function beep() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = beep.ctx || (beep.ctx = new Ctx());
      if (ctx.state === 'suspended') ctx.resume();
      const o = ctx.createOscillator(); const g = ctx.createGain();
      o.type = 'sine'; o.frequency.value = 880; g.gain.value = 0.08;
      o.connect(g); g.connect(ctx.destination); o.start(); o.stop(ctx.currentTime + 0.25);
    } catch (e) { /* sound is optional */ }
  }

  /* ---------- loud emergency alarm (used by the traffic police console) ---------- */
  const alarm = { ctx: null, timer: null, running: false };
  function audioContext() {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return null;
    if (!alarm.ctx) alarm.ctx = new Ctx();
    return alarm.ctx;
  }
  /* Browsers only allow sound after a click or tap, so call this from a button press. */
  function unlockAudio() {
    const ctx = audioContext();
    if (!ctx) return Promise.resolve('unsupported');
    return ctx.state === 'running' ? Promise.resolve('running') : ctx.resume().then(() => ctx.state, () => ctx.state);
  }
  function audioReady() { return !!alarm.ctx && alarm.ctx.state === 'running'; }
  /* Two-tone "hi-lo" siren at full volume through a compressor, so it stays loud and clear. */
  function playSiren(seconds) {
    const ctx = audioContext();
    if (!ctx || ctx.state !== 'running') return false;
    const t0 = ctx.currentTime; const len = seconds || 2.4;
    const comp = ctx.createDynamicsCompressor();
    comp.threshold.value = -14; comp.knee.value = 4; comp.ratio.value = 14; comp.attack.value = 0.003; comp.release.value = 0.1;
    const master = ctx.createGain();
    master.gain.setValueAtTime(0.0001, t0);
    master.gain.exponentialRampToValueAtTime(1, t0 + 0.04);
    master.gain.setValueAtTime(1, t0 + len - 0.1);
    master.gain.exponentialRampToValueAtTime(0.0001, t0 + len);
    master.connect(comp); comp.connect(ctx.destination);
    [['square', 0.6, 1], ['sawtooth', 0.35, 0.5]].forEach((v) => {
      const osc = ctx.createOscillator(); const g = ctx.createGain();
      osc.type = v[0]; g.gain.value = v[1];
      for (let t = 0, i = 0; t < len; t += 0.4, i++) osc.frequency.setValueAtTime((i % 2 === 0 ? 960 : 720) * v[2], t0 + t);
      osc.connect(g); g.connect(master); osc.start(t0); osc.stop(t0 + len + 0.05);
    });
    return true;
  }
  function alarmStart() {
    if (alarm.running) return;
    alarm.running = true;
    const go = () => { playSiren(2.4); try { if (navigator.vibrate) navigator.vibrate([500, 200, 500, 200, 500]); } catch (e) { /* optional */ } };
    go(); alarm.timer = setInterval(go, 3200);
  }
  function alarmStop() {
    alarm.running = false;
    if (alarm.timer) { clearInterval(alarm.timer); alarm.timer = null; }
    try { if (navigator.vibrate) navigator.vibrate(0); } catch (e) { /* optional */ }
  }
  function alarmTest() { return unlockAudio().then(() => playSiren(2.0)); }

  /* ---------- WebSocket with auto reconnect ---------- */
  function connectWS(opts) {
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const url = proto + '://' + window.location.host + '/ws' +
      (opts.hospitalToken ? '?hospital=' + encodeURIComponent(opts.hospitalToken) : (A.role ? '?portal=' + encodeURIComponent(A.role) : ''));
    let ws = null; let tries = 0; let stopped = false; let first = true;
    function setStatus(state) {
      const el = document.getElementById('ws-status');
      if (!el) return;
      el.className = 'ws-pill ' + (state === 'on' ? 'on' : state === 'off' ? 'off' : '');
      el.textContent = state === 'on' ? 'Live' : state === 'off' ? 'Reconnecting' : 'Connecting';
    }
    function open() {
      setStatus('wait');
      ws = new WebSocket(url);
      ws.onopen = () => { tries = 0; setStatus('on'); if (opts.onOpen) opts.onOpen(first); first = false; };
      ws.onmessage = (e) => {
        let m; try { m = JSON.parse(e.data); } catch (err) { return; }
        if (m.type === 'ping' || m.type === 'hello') return;
        opts.onMessage(m);
      };
      ws.onclose = () => {
        if (stopped) return;
        setStatus('off');
        setTimeout(open, Math.min(10000, 800 * Math.pow(2, tries++)));
      };
      ws.onerror = () => { try { ws.close(); } catch (e) { /* ignore */ } };
    }
    open();
    return {
      send(obj) { if (ws && ws.readyState === 1) { ws.send(JSON.stringify(obj)); return true; } return false; },
      get isOpen() { return !!ws && ws.readyState === 1; },
      close() { stopped = true; if (ws) ws.close(); },
    };
  }

  /* ---------- formatting ---------- */
  function fmtEta(seconds) {
    if (seconds == null || isNaN(seconds)) return '--:--';
    const s = Math.max(0, Math.round(seconds));
    if (s >= 3600) return Math.floor(s / 3600) + ':' + String(Math.floor((s % 3600) / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
    return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
  }
  function fmtDist(m) {
    if (m == null || isNaN(m)) return '--';
    return m < 1000 ? Math.round(m) + ' m' : (m / 1000).toFixed(1) + ' km';
  }
  function fmtTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    return isNaN(d) ? '' : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }
  const STATUS = {
    pending: ['Waiting for a driver to accept', 'chip-pending'], assigned: ['Ambulance assigned', 'chip-active'],
    to_pickup: ['On the way to patient', 'chip-active'], to_hospital: ['Heading to hospital', 'chip-active'],
    completed: ['Arrived at hospital', 'chip-done'], cancelled: ['Cancelled', 'chip-bad'],
  };
  function statusChip(status) {
    const s = STATUS[status] || [status, ''];
    return '<span class="chip ' + s[1] + '"><i></i>' + esc(s[0]) + '</span>';
  }
  const SEV_LABEL = { critical: 'High', serious: 'Medium', moderate: 'Low' };
  function sevBadge(sev) { return '<span class="sev sev-' + esc(sev) + '">' + esc(SEV_LABEL[sev] || sev) + '</span>'; }
  function isActive(status) { return ['pending', 'assigned', 'to_pickup', 'to_hospital'].indexOf(status) >= 0; }

  /* Countdown: elements with data-eta-s / data-eta-at tick down locally between server updates. */
  function setEta(el, seconds) {
    if (!el) return;
    if (seconds == null) { delete el.dataset.etaS; el.textContent = '--:--'; return; }
    el.dataset.etaS = String(seconds); el.dataset.etaAt = String(Date.now());
    el.textContent = fmtEta(seconds);
  }
  setInterval(() => {
    document.querySelectorAll('[data-eta-s]').forEach((el) => {
      const left = parseFloat(el.dataset.etaS) - (Date.now() - parseFloat(el.dataset.etaAt)) / 1000;
      el.textContent = fmtEta(left);
    });
  }, 1000);

  /* Browser notifications (shown when the tab is in the background). */
  function askNotify() {
    try { if ('Notification' in window && Notification.permission === 'default') Notification.requestPermission(); } catch (e) { /* optional */ }
  }
  function pushNotify(title, body) {
    try { if ('Notification' in window && Notification.permission === 'granted' && document.hidden) new Notification(title, { body: body }); } catch (e) { /* optional */ }
  }

  function debounce(fn, ms) { let t; return function () { clearTimeout(t); const a = arguments; t = setTimeout(() => fn.apply(null, a), ms); }; }

  function haversine(lat1, lng1, lat2, lng2) {
    const R = 6371000; const rad = Math.PI / 180;
    const dp = (lat2 - lat1) * rad; const dl = (lng2 - lng1) * rad;
    const a = Math.sin(dp / 2) ** 2 + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dl / 2) ** 2;
    return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
  }

  function getPosition() {
    return new Promise((resolve, reject) => {
      if (!navigator.geolocation) { reject(new Error('This browser cannot share GPS location.')); return; }
      navigator.geolocation.getCurrentPosition(
        (p) => resolve({ lat: p.coords.latitude, lng: p.coords.longitude, accuracy: p.coords.accuracy }),
        (err) => reject(new Error(err.code === 1 ? 'Location permission was denied. You can tap the map instead.' : 'Could not read your GPS location.')),
        { enableHighAccuracy: true, timeout: 12000, maximumAge: 5000 });
    });
  }

  /* ---------- maps (Leaflet + OpenStreetMap) ---------- */
  function makeMap(id) {
    const map = L.map(id, { zoomControl: true }).setView(A.map.center, A.map.zoom);
    // OpenStreetMap's tile servers require a Referer, so the browser must be allowed to send one.
    const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      referrerPolicy: 'strict-origin-when-cross-origin',
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }).addTo(map);
    let loaded = 0; let failed = 0; let note = null;
    tiles.on('tileload', () => { loaded += 1; if (note) { note.remove(); note = null; } });
    tiles.on('tileerror', () => {
      failed += 1;
      if (failed >= 4 && loaded === 0 && !note) {
        note = document.createElement('div');
        note.className = 'map-error';
        note.textContent = 'Map tiles could not load. Check your internet connection (and any ad-blocker or firewall) and refresh.';
        map.getContainer().appendChild(note);
      }
    });
    return map;
  }
  function divIcon(html, size, anchor) {
    return L.divIcon({ html: html, className: 'mk-wrap', iconSize: size, iconAnchor: anchor });
  }
  const ICONS = {
    amb: (pulse) => divIcon('<div class="mk mk-amb' + (pulse ? ' pulse' : '') + '"><svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#fff" d="M10 4h4v6h6v4h-6v6h-4v-6H4v-4h6z"/></svg></div>', [34, 34], [17, 17]),
    pin: () => divIcon('<div class="mk mk-pin"></div>', [22, 22], [3, 22]),
    hosp: (target) => divIcon('<div class="mk mk-hosp' + (target ? ' target' : '') + '">H</div>', [26, 26], [13, 13]),
    junc: (cls) => divIcon('<div class="mk mk-junc ' + (cls || '') + '"></div>', [16, 16], [8, 8]),
  };
  function fitTo(map, points, maxZoom) {
    const pts = points.filter((p) => p && p[0] != null && p[1] != null);
    if (!pts.length) return;
    if (pts.length === 1) { map.setView(pts[0], maxZoom || 15); return; }
    map.fitBounds(L.latLngBounds(pts), { padding: [40, 40], maxZoom: maxZoom || 16 });
  }

  /* A route polyline helper used by the driver simulator (mirrors the server's geometry). */
  class Route {
    constructor(coords) {
      this.coords = coords; this.cum = [0];
      for (let i = 1; i < coords.length; i++) {
        this.cum.push(this.cum[i - 1] + haversine(coords[i - 1][0], coords[i - 1][1], coords[i][0], coords[i][1]));
      }
      this.length = this.cum[this.cum.length - 1];
    }
    pointAt(m) {
      m = Math.min(Math.max(m, 0), this.length);
      let lo = 0; let hi = this.cum.length - 1;
      while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (this.cum[mid] <= m) lo = mid; else hi = mid; }
      const seg = this.cum[hi] - this.cum[lo];
      const t = seg <= 0 ? 0 : (m - this.cum[lo]) / seg;
      return [this.coords[lo][0] + (this.coords[hi][0] - this.coords[lo][0]) * t,
        this.coords[lo][1] + (this.coords[hi][1] - this.coords[lo][1]) * t];
    }
  }

  window.Ambu = { $, $$, esc, api, toast, beep, connectWS, fmtEta, fmtDist, fmtTime, statusChip, sevBadge, isActive,
    setEta, askNotify, pushNotify, unlockAudio, audioReady, alarmStart, alarmStop, alarmTest, debounce, haversine, getPosition, makeMap, ICONS, fitTo, Route, STATUS, SEV_LABEL };
})();
