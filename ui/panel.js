// Board panel: read /api/state every 400 ms, write one key per POST /api/patch.
// No sliders, no full-state writes: the board owns the truth.

const POLL_MS = 400;
const $ = (id) => document.getElementById(id);

let state = {};
let syncing = false;      // ignore clicks while a render is in flight
let stopArmed = false;
let stopTimer = null;

async function getState() {
  try {
    const res = await fetch('/api/state', { cache: 'no-store' });
    if (!res.ok) throw new Error(res.status);
    state = await res.json();
  } catch (err) {
    $('msg').textContent = '主板不可达: ' + err.message;
    return;
  }
  render();
}

async function patch(key, value) {
  try {
    const res = await fetch('/api/patch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ [key]: value }),
    });
    const body = await res.json();
    if (body.state) {
      state = body.state;
      render();
    }
    $('msg').textContent = key + ' = ' + JSON.stringify(body.applied ? body.applied[key] : value);
  } catch (err) {
    $('msg').textContent = 'PATCH 失败: ' + err.message;
  }
}

function fmt(n, digits = 2) {
  return (typeof n === 'number' && isFinite(n)) ? n.toFixed(digits) : '--';
}

function render() {
  syncing = true;

  $('profile').textContent = state.profile_name || '';
  $('fps').textContent = fmt(state.fps, 1) + ' fps';
  $('lat').textContent = fmt(state.lat_ms, 1) + ' ms';
  $('det').textContent = (state.n_det || 0) + ' det';

  const veto = !!state.friendly_veto_active;
  const on = !!state.enabled;
  const pill = $('state');
  pill.textContent = veto ? 'VETO' : (on ? 'LOCK' : 'IDLE');
  pill.className = 'pill' + (veto ? ' veto' : (on ? ' on' : ''));

  $('btn-track').className = 'big' + (on ? ' on' : '');
  $('btn-track').innerHTML = '追踪 <b>' + (on ? 'ON' : 'OFF') + '</b>';
  $('btn-fire').className = 'big' + (state.auto_fire ? ' on' : '');
  $('btn-fire').innerHTML = '点射 <b>' + (state.auto_fire ? 'ON' : 'OFF') + '</b>';

  document.querySelectorAll('[data-part]').forEach((b) => {
    b.classList.toggle('sel', b.dataset.part === state.aim_part);
  });
  document.querySelectorAll('[data-fb]').forEach((b) => {
    b.classList.toggle('sel', b.dataset.fb === state.head_fallback);
  });

  $('v-fov').textContent = fmt(state.fov_radius, 0) + ' px';
  $('v-hum').textContent = fmt(state.humanize, 2);
  $('v-rc').textContent = fmt(state.recoil_px, 1) + ' px';
  $('v-px2cnt').textContent = fmt(state.px2cnt, 3) + ' cnt/px';
  $('vtx').textContent = (state.anchors ? '' : '') + 'anchor: ' + (state.anchor_kind || '-');

  $('msg').textContent = state.calib_msg || '就绪';
  syncing = false;
}

function bind(id, fn) {
  $(id).addEventListener('click', () => {
    if (syncing) return;
    fn();
  });
}

bind('btn-track', () => patch('enabled', !state.enabled));
bind('btn-fire', () => patch('auto_fire', !state.auto_fire));

document.querySelectorAll('[data-part]').forEach((b) =>
  b.addEventListener('click', () => patch('aim_part', b.dataset.part)));
document.querySelectorAll('[data-fb]').forEach((b) =>
  b.addEventListener('click', () => patch('head_fallback', b.dataset.fb)));

document.querySelectorAll('[data-fov]').forEach((b) =>
  b.addEventListener('click', () => {
    const next = Math.max(40, Math.min(320, (state.fov_radius || 128) + Number(b.dataset.fov)));
    patch('fov_radius', Math.round(next));
  }));

document.querySelectorAll('[data-hum]').forEach((b) =>
  b.addEventListener('click', () => {
    const next = Math.max(0, Math.min(1, (state.humanize || 0) + Number(b.dataset.hum)));
    patch('humanize', Math.round(next * 100) / 100);
  }));

document.querySelectorAll('[data-rc]').forEach((b) =>
  b.addEventListener('click', () => {
    const next = Math.max(0, Math.min(120, (state.recoil_px || 0) + Number(b.dataset.rc)));
    patch('recoil_px', Math.round(next));
  }));

$('btn-cal').addEventListener('click', async () => {
  try {
    await fetch('/api/calibrate', { method: 'POST', body: '{}' });
    $('msg').textContent = '标定已触发，对准静止目标';
  } catch (err) {
    $('msg').textContent = '标定失败: ' + err.message;
  }
});

// Two-step stop: the first tap arms, the second one acts. No accidental shutdowns.
$('btn-stop').addEventListener('click', async () => {
  if (!stopArmed) {
    stopArmed = true;
    $('btn-stop').classList.add('armed');
    $('btn-stop').innerHTML = '再按一次停止 <b>确认</b>';
    stopTimer = setTimeout(() => {
      stopArmed = false;
      $('btn-stop').classList.remove('armed');
      $('btn-stop').innerHTML = '停止引擎 <b>2 次</b>';
    }, 4000);
    return;
  }
  clearTimeout(stopTimer);
  try {
    await fetch('/api/shutdown_cool', { method: 'POST', body: '{}' });
    $('msg').textContent = '已请求停机，频率将恢复 ondemand';
  } catch (err) {
    $('msg').textContent = '停机失败: ' + err.message;
  }
});

getState();
setInterval(getState, POLL_MS);
