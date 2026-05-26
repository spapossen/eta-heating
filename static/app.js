'use strict';

// ── WebSocket ──────────────────────────────────────────────────────────────
let ws = null;
let wsReconnectTimer = null;

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws`);

  ws.onopen = () => {
    setEl('conn-ws', 'WS ●', 'badge badge-green');
    clearInterval(wsReconnectTimer);
    startPing();
  };
  ws.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.type === 'state') updateUI(msg.data);
    } catch (e) { /* pong etc. */ }
  };
  ws.onclose = () => {
    setEl('conn-ws', 'WS ●', 'badge badge-red');
    wsReconnectTimer = setTimeout(connectWS, 5000);
  };
  ws.onerror = () => ws.close();
}

let pingTimer = null;
function startPing() {
  clearInterval(pingTimer);
  pingTimer = setInterval(() => {
    if (ws && ws.readyState === WebSocket.OPEN) ws.send('ping');
  }, 30000);
}

// ── UI Update ──────────────────────────────────────────────────────────────
function updateUI(s) {
  // Verbindungsstatus
  setEl('conn-eta',  s.eta_online  ? 'ETA ●'  : 'ETA ●',  s.eta_online  ? 'badge badge-green' : 'badge badge-red');
  setEl('conn-mqtt', s.mqtt_online ? 'MQTT ●' : 'MQTT ●', s.mqtt_online ? 'badge badge-green' : 'badge badge-red');
  setEl('last-update', fmtTime(s.timestamp), 'muted');

  // Puffer
  const puf = s.puffer_percent;
  setEl('puffer-val', puf !== null ? puf.toFixed(0) + ' %' : '–');
  if (puf !== null) {
    const bar   = document.getElementById('puffer-bar');
    const color = puf >= 60 ? 'var(--green)' : puf >= 35 ? 'var(--yellow)' : 'var(--red)';
    bar.style.width      = Math.max(0, Math.min(100, puf)) + '%';
    bar.style.background = color;
    cardClass('card-puffer', puf >= 60 ? 'ok' : puf >= 35 ? 'warn' : 'crit');
  }
  setEl('puffer-status', s.puffer_status || '–');

  // Kessel
  setEl('kessel-status', s.kessel_status || '–');
  const lkw = s.kessel_leistung_kw;
  setEl('kessel-leistung', lkw !== null ? `${lkw.toFixed(1)} kW` : '');

  const holzEl = document.getElementById('holz-badge');
  if (s.holz_aktiv) {
    holzEl.textContent  = '🪵 Holz aktiv';
    holzEl.className    = 'badge badge-green';
    cardClass('card-kessel', 'ok');
  } else {
    holzEl.textContent = 'Holz inaktiv';
    holzEl.className   = 'badge';
    cardClass('card-kessel', '');
  }

  // Gas
  setEl('gas-status', s.gas_status || '–');
  const gasTemp = s.bosch_brenner_temp;
  setEl('gas-temp', gasTemp !== null ? `Brenner: ${gasTemp.toFixed(0)} °C` : '');

  const gasEl = document.getElementById('gas-badge');
  const gasCard = document.getElementById('card-gas');
  if (s.gas_is_running) {
    gasEl.textContent = '🔥 Gas läuft';
    gasEl.className   = 'badge badge-red';
    gasCard.className = 'card gas-on';
  } else {
    gasEl.textContent = 'Gas Aus';
    gasEl.className   = 'badge';
    gasCard.className = 'card ok';
  }

  // Außentemperatur
  const at = s.outdoor_temp;
  setEl('aussen-temp', at !== null ? at.toFixed(1) + ' °C' : '–');
  const ww = s.warmwasser_temp;
  setEl('warmwasser-temp', ww !== null ? `WW: ${ww.toFixed(0)} °C` : 'WW: –');

  // Entscheidung
  const dec = s.last_decision || {};
  setEl('decision-reason', dec.reason || '–');
  setEl('rule-badge', dec.active_rule || '–', 'badge badge-blue');

  const autoEl = document.getElementById('auto-badge');
  autoEl.textContent = `Automatik: ${s.automation_enabled ? 'EIN' : 'AUS'}`;
  autoEl.className   = s.automation_enabled ? 'badge badge-green' : 'badge badge-red';

  const testEl = document.getElementById('test-badge');
  testEl.style.display = s.test_mode ? 'inline-block' : 'none';

  const safeEl = document.getElementById('safety-badge');
  safeEl.style.display = dec.safety_blocked ? 'inline-block' : 'none';

  const cmd = s.last_command;
  const cmdTime = s.last_command_time ? ` @ ${fmtTime(s.last_command_time)}` : '';
  setEl('last-command', cmd ? `Letzter Befehl: ${cmd}${cmdTime}` : '');

  // Fehler-Card
  const errCard = document.getElementById('card-error');
  if (s.error) {
    errCard.style.display = 'block';
    setEl('error-text', s.error);
  } else {
    errCard.style.display = 'none';
  }

  // Charts aktualisieren
  appendChartPoint(s);
}

// ── Charts ─────────────────────────────────────────────────────────────────
const CHART_MAX_POINTS = 200;
let charts = {};

function initCharts() {
  const defs = {
    'chart-puffer': {
      datasets: [{
        label: 'Puffer %',
        borderColor: '#3b82f6',
        backgroundColor: 'rgba(59,130,246,0.1)',
        fill: true,
        tension: 0.3,
        data: [],
      }],
      yMin: 0, yMax: 100,
      yLabel: '%',
    },
    'chart-temps': {
      datasets: [
        { label: 'Brenner °C', borderColor: '#ef4444', fill: false, tension: 0.3, data: [] },
        { label: 'Speicher °C', borderColor: '#f97316', fill: false, tension: 0.3, data: [] },
        { label: 'WW °C',      borderColor: '#22c55e', fill: false, tension: 0.3, data: [] },
      ],
      yMin: 0, yMax: 100,
      yLabel: '°C',
    },
    'chart-status': {
      datasets: [
        { label: 'Gas läuft', borderColor: '#ef4444', backgroundColor: 'rgba(239,68,68,0.3)', fill: true, stepped: 'before', data: [] },
        { label: 'Holz aktiv', borderColor: '#22c55e', backgroundColor: 'rgba(34,197,94,0.2)', fill: true, stepped: 'before', data: [] },
      ],
      yMin: 0, yMax: 1,
      yLabel: '',
    },
    'chart-aussen': {
      datasets: [{
        label: 'Außentemp °C',
        borderColor: '#a78bfa',
        backgroundColor: 'rgba(167,139,250,0.1)',
        fill: true,
        tension: 0.4,
        data: [],
      }],
      yMin: -20, yMax: 45,
      yLabel: '°C',
    },
  };

  for (const [id, def] of Object.entries(defs)) {
    const ctx = document.getElementById(id);
    if (!ctx) continue;
    charts[id] = new Chart(ctx, {
      type: 'line',
      data: { datasets: def.datasets },
      options: {
        responsive: true,
        animation: { duration: 200 },
        plugins: { legend: { labels: { color: '#6b7280', boxWidth: 12 } } },
        scales: {
          x: {
            type: 'time',
            time: { unit: 'minute', displayFormats: { minute: 'HH:mm' } },
            ticks: { color: '#6b7280', maxRotation: 0, maxTicksLimit: 8 },
            grid: { color: '#252836' },
          },
          y: {
            min: def.yMin,
            ticks: { color: '#6b7280' },
            grid: { color: '#252836' },
            title: { display: !!def.yLabel, text: def.yLabel, color: '#6b7280' },
          },
        },
      },
    });
  }
}

function appendChartPoint(s) {
  const t = new Date(s.timestamp);

  function push(chartId, dsIdx, value) {
    const ch = charts[chartId];
    if (!ch || value === null || value === undefined) return;
    const ds = ch.data.datasets[dsIdx];
    ds.data.push({ x: t, y: value });
    if (ds.data.length > CHART_MAX_POINTS) ds.data.shift();
    ch.update('none');
  }

  push('chart-puffer', 0, s.puffer_percent);
  push('chart-temps',  0, s.bosch_brenner_temp);
  push('chart-temps',  1, s.bosch_speicher_temp);
  push('chart-temps',  2, s.warmwasser_temp);
  push('chart-status', 0, s.gas_is_running ? 1 : 0);
  push('chart-status', 1, s.holz_aktiv    ? 1 : 0);
  push('chart-aussen', 0, s.outdoor_temp);
}

function loadHistoryIntoCharts(data) {
  const cids = ['chart-puffer', 'chart-temps', 'chart-status', 'chart-aussen'];
  cids.forEach(id => {
    if (charts[id]) charts[id].data.datasets.forEach(ds => ds.data = []);
  });

  data.forEach(r => {
    const t = new Date(r.ts);
    function pushH(chartId, dsIdx, value) {
      const ch = charts[chartId];
      if (!ch || value === null || value === undefined) return;
      ch.data.datasets[dsIdx].data.push({ x: t, y: value });
    }
    pushH('chart-puffer', 0, r.puffer_percent);
    pushH('chart-temps',  0, r.bosch_brenner_temp);
    pushH('chart-temps',  1, r.bosch_speicher_temp);
    pushH('chart-temps',  2, r.warmwasser_temp);
    pushH('chart-status', 0, r.gas_running);
    pushH('chart-status', 1, r.holz_aktiv);
    pushH('chart-aussen', 0, r.outdoor_temp);
  });

  cids.forEach(id => { if (charts[id]) charts[id].update(); });
}

// ── API Calls ──────────────────────────────────────────────────────────────
async function ctrl(action, extra = {}) {
  try {
    const res = await fetch('/api/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, ...extra }),
    });
    const json = await res.json();
    if (!res.ok) alert(`Fehler: ${json.detail || JSON.stringify(json)}`);
  } catch (e) {
    alert(`Netzwerkfehler: ${e.message}`);
  }
}

function ctrlOverride(mode) {
  ctrl('override_' + mode, { duration_minutes: 60 });
}

async function setThresholds() {
  const on  = parseFloat(document.getElementById('thr-on').value);
  const off = parseFloat(document.getElementById('thr-off').value);
  if (isNaN(on) || isNaN(off) || on >= off) {
    alert('Einschaltschwelle muss kleiner als Ausschaltschwelle sein');
    return;
  }
  try {
    const res = await fetch('/api/thresholds', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ gas_on_below_percent: on, gas_off_above_percent: off }),
    });
    const json = await res.json();
    if (!res.ok) alert(`Fehler: ${json.detail}`);
  } catch (e) {
    alert(`Netzwerkfehler: ${e.message}`);
  }
}

async function loadEvents() {
  const res  = await fetch('/api/events?limit=100');
  const data = await res.json();
  const tbody = document.getElementById('event-tbody');
  tbody.innerHTML = data.map(r => `
    <tr class="${r.success ? 'ok-row' : 'fail-row'}">
      <td>${r.ts}</td>
      <td>${r.event_type}</td>
      <td>${r.description || ''}</td>
      <td>${r.rule || ''}</td>
      <td>${r.success ? '✓' : '✗'}</td>
    </tr>`).join('');
}

async function loadEtaErrors() {
  const res  = await fetch('/api/errors');
  const data = await res.json();
  const tbody = document.getElementById('error-tbody');
  tbody.innerHTML = data.length === 0
    ? '<tr><td colspan="4" style="color:var(--muted);text-align:center">Keine Fehler</td></tr>'
    : data.map(r => `
    <tr>
      <td>${r.ts}</td>
      <td>${r.fub_name || r.fub_uri || ''}</td>
      <td>${r.msg || ''} ${r.description || ''}</td>
      <td>${r.priority || ''}</td>
    </tr>`).join('');
}

async function loadConfig() {
  const res = await fetch('/api/config');
  const cfg = await res.json();
  const thr = cfg.thresholds || {};
  if (thr.gas_on_below_percent  !== undefined) document.getElementById('thr-on').value  = thr.gas_on_below_percent;
  if (thr.gas_off_above_percent !== undefined) document.getElementById('thr-off').value = thr.gas_off_above_percent;
}

// ── Helpers ────────────────────────────────────────────────────────────────
function setEl(id, text, cls) {
  const el = document.getElementById(id);
  if (!el) return;
  el.textContent = text;
  if (cls !== undefined) el.className = cls;
}

function cardClass(id, cls) {
  const el = document.getElementById(id);
  if (!el) return;
  el.className = 'card' + (el.classList.contains('card-wide') ? ' card-wide' : '') + (cls ? ' ' + cls : '');
}

function fmtTime(iso) {
  if (!iso) return '–';
  try {
    return new Date(iso).toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  } catch { return iso; }
}

// ── Init ───────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', async () => {
  initCharts();
  connectWS();

  // History für Charts laden
  try {
    const res = await fetch('/api/history?hours=24');
    loadHistoryIntoCharts(await res.json());
  } catch (e) { console.warn('History nicht ladbar:', e); }

  loadEvents();
  loadEtaErrors();
  loadConfig();

  // Events alle 60s aktualisieren
  setInterval(() => { loadEvents(); loadEtaErrors(); }, 60000);
});
