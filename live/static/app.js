// Looked up once, because the pitch and its controls move to another document when popped out.
const nodes = Object.fromEntries([...document.querySelectorAll('[id]')].map(e => [e.id, e]));
const radios = Object.fromEntries(['mode', 'attacks'].map(n => [n, [...document.querySelectorAll(`[name=${n}]`)]]));
const chosen = name => radios[name].find(e => e.checked).value;
const $ = id => nodes[id];
const SVG = 'http://www.w3.org/2000/svg';
const ROLES = ['', 'GK', 'RB', 'RWB', 'RCB', 'MCB', 'LCB', 'LB', 'LWB', 'DM', 'CM', 'RM', 'LM', 'AM', 'RW', 'LW', 'CF'];
const SHAPES = {
  '4-3-3': 'GK RB RCB LCB LB DM CM CM RW LW CF',
  '4-2-3-1': 'GK RB RCB LCB LB DM DM AM RW LW CF',
  '4-4-2': 'GK RB RCB LCB LB RM CM CM LM CF CF',
  '3-5-2': 'GK RCB MCB LCB RWB CM DM CM LWB CF CF',
  '3-4-3': 'GK RCB MCB LCB RWB CM CM LWB RW LW CF',
};
const SIDES = ['home', 'away'];
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
const shape = (tag, attrs = {}) => { const e = document.createElementNS(SVG, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); return e; };

// Lineups, kept in this browser.
// Everything here is optional. An empty kit means: use the colour seen in the picture.
const KITS = { home: '#e8483f', away: '#4aa3f0' };
const fresh = () => ({ name: '', kit: '', players: Array.from({ length: 11 }, () => ({ jersey: '', name: '', role: '', off: false })) });
let teams;
try { teams = JSON.parse(localStorage.teams); if (!SIDES.every(s => teams[s].players.length === 11)) throw 0; }
catch { teams = { home: fresh(), away: fresh() }; }
for (const side of SIDES) if (teams[side].kit === KITS[side]) teams[side].kit = '';
let kitsSeen = {}, found = {};
const kit = side => teams[side].kit || kitsSeen[side] || KITS[side];

// Read-only sheets beside the pitch. Editing happens in the lineups dialog.
const SHIRT = 'M8.2 3 3 5.8l1.9 5L7 10v11h10V10l2.1.8 1.9-5L15.8 3c-1.2 1.9-6.4 1.9-7.6 0z';
let sheetsShown = '', pinned = null;
function drawSheets() {
  const text = JSON.stringify([teams, found]);
  if (text === sheetsShown) return;
  sheetsShown = text;
  for (const side of SIDES) {
    const team = teams[side], label = side === 'home' ? 'Home' : 'Away', icon = shape('svg', { viewBox: '0 0 24 24', class: 'shirt', 'aria-hidden': 'true' });
    icon.append(shape('path', { d: SHIRT }));
    const rows = team.players.map((p, i) => {
      const slot = (side === 'home' ? 0 : 11) + i, n = number(p) ?? found[slot], name = p.name.trim();
      if (!n && !name) return null;
      const button = el('button', { onclick: () => { pinned = pinned === slot ? null : slot; pointAt(pinned); } },
        el('b', { textContent: n ?? '' }), el('span', { textContent: name || 'Read from shirt' }), el('small', { textContent: p.role }));
      button.onpointerenter = button.onfocus = () => pointAt(slot);
      button.onpointerleave = button.onblur = () => pointAt(pinned);
      const row = el('li', { className: p.off ? 'off' : '' }, button);
      row.dataset.slot = slot;
      return row;
    }).filter(Boolean);
    const edit = el('button', { className: 'quiet', textContent: rows.length ? 'Edit lineup' : 'Add lineup', onclick: () => openLineups() });
    edit.setAttribute('aria-label', `${edit.textContent}, ${label.toLowerCase()} team`);
    $('sheet-' + side).replaceChildren(el('header', {}, icon, el('h2', { textContent: team.name.trim() || label })),
      rows.length ? el('ol', {}, ...rows) : el('p', { className: 'hint', textContent: 'Shirt numbers appear here as they are read. Add a lineup for names.' }), edit);
  }
  markSeen();
}
// A name is bright while that player is in view.
function markSeen() {
  for (const row of document.querySelectorAll('.sheet li')) row.classList.toggle('seen', !!dots.get(+row.dataset.slot)?.matches('.read, .track, .near') && !$('players').matches('.stale'));
}
function pointAt(slot) {
  for (const id of ['players', 'labels']) $(id).classList.toggle('picking', dots.has(slot));
  for (const [i, g] of dots) { g.classList.toggle('picked', i === slot); g.label.classList.toggle('picked', i === slot); }
  for (const b of document.querySelectorAll('.sheet li button')) b.setAttribute('aria-pressed', +b.parentNode.dataset.slot === pinned);
  nameDots();
}
// The team defending the left goal has its sheet on the left.
function drawEnds() {
  const side = chosen('attacks') === 'auto' ? latest?.home_attacks : chosen('attacks');
  if (side) document.querySelector('main').classList.toggle('flipped', side === 'L');
}

function drawTeams() {
  $('teams').replaceChildren(...SIDES.map(side => {
    const team = teams[side], label = side === 'home' ? 'Home' : 'Away';
    const field = (object, key, props) => {
      const e = el('input', { value: object[key], ...props });
      e.addEventListener('input', () => { object[key] = e.value; changed(); });
      return e;
    };
    const colour = field(team, 'kit', { type: 'color', value: kit(side), ariaLabel: label + ' colour' });
    colour.dataset.kit = side;
    const formation = el('select', { ariaLabel: label + ' formation' }, new Option('Formation', ''), ...Object.keys(SHAPES).map(k => new Option(k)));
    formation.onchange = () => { SHAPES[formation.value]?.split(' ').forEach((r, i) => team.players[i].role = r); drawTeams(); changed(); };
    const rows = team.players.map((p, i) => {
      const number = field(p, 'jersey', { inputMode: 'numeric', maxLength: 2, ariaLabel: `${label} ${i + 1} shirt number` });
      number.dataset.side = side;
      const role = el('select', { ariaLabel: `${label} ${i + 1} role` }, ...ROLES.map(r => new Option(r || 'Any', r, false, r === p.role)));
      role.onchange = () => { p.role = role.value; changed(); };
      const off = el('input', { type: 'checkbox', checked: p.off, ariaLabel: `${label} ${i + 1} sent off` });
      off.onchange = () => { p.off = off.checked; changed(); };
      return el('tr', {}, el('td', {}, number), el('td', {}, field(p, 'name', { ariaLabel: `${label} ${i + 1} name` })), el('td', {}, role), el('td', {}, off));
    });
    return el('div', { className: 'team' },
      el('header', {}, colour, field(team, 'name', { placeholder: label + ' team', ariaLabel: label + ' team name' }), formation),
      el('table', {}, el('thead', {}, el('tr', {}, ...['Shirt', 'Name', 'Role', 'Off'].map(t => el('th', { textContent: t })))), el('tbody', {}, ...rows)));
  }));
}

let sentLineup = '', timer;
function changed() {
  localStorage.teams = JSON.stringify(teams);
  drawKits();
  clearTimeout(timer);
  timer = setTimeout(sendLineup, 300);      // the pitch already shows it, this tells the model
  check();
}
function number(p) { return /^\d{1,2}$/.test(p.jersey) && +p.jersey > 0 ? +p.jersey : null; }
function check() {
  let twice = false;
  for (const side of SIDES) {
    const all = teams[side].players.map(number);
    document.querySelectorAll(`#teams input[data-side=${side}]`).forEach((e, i) => {
      const n = all[i], same = n && all.indexOf(n) !== all.lastIndexOf(n);
      if (same) twice = true;
      e.classList.toggle('bad', same || (!n && e.value !== ''));
      e.placeholder = found[(side === 'home' ? 0 : 11) + i] ?? '';
    });
  }
  $('problem').textContent = twice ? 'Two players on the same side share a number.' : '';
  return !twice;
}
function sendLineup() {
  if (!check()) return;
  const players = SIDES.flatMap(team => teams[team].players.map(p => ({ team, jersey: number(p), name: p.name.trim(), role: p.role })));
  const info = Object.fromEntries(SIDES.filter(s => teams[s].name.trim()).map(s => [s, { name: teams[s].name.trim() }]));
  // Two known colours settle which side is which. One alone cannot.
  const kits = SIDES.every(s => teams[s].kit) ? Object.fromEntries(SIDES.map(s => [s, teams[s].kit])) : null;
  const text = JSON.stringify({ type: 'lineup', players, teams: info, kits });
  if (text !== sentLineup && send(text)) sentLineup = text;
}

// Control connection.
let ws, status = {}, step = 3, lastArrival = 0, everSeen = false, connected = false;
function send(message) {
  if (ws?.readyState !== 1) return false;
  ws.send(typeof message === 'string' ? message : JSON.stringify(message));
  return true;
}
function connect() {
  ws = new WebSocket(`ws://${location.host}/control`);
  ws.onopen = () => { connected = true; sentLineup = ''; sendLineup();
    send({ type: 'configure', enabled: $('enabled').checked, mode: chosen('mode'),
      attacks: chosen('attacks') }); };
  ws.onclose = () => { connected = false; notice(); setTimeout(connect, 1500); };
  ws.onmessage = ({ data }) => {
    const m = JSON.parse(data);
    if (m.type === 'positions') show(m);
    else if (m.type === 'status') { status = m; found = m.found || {}; check(); drawKits(); radios.mode.find(e => e.value === m.mode).checked = true; notice(); }
    else if (m.type === 'error') $('problem').textContent = m.detail;
  };
}

let source = null, latest = null;
function notice() {
  $('start').hidden = !!source;
  let text = '';
  if (!connected) text = 'The local server is not running. Start it with live/run.';
  else if (status.state === 'loading') text = 'Loading the model…';
  else if (status.state === 'failed') text = 'The model could not load. ' + status.detail;
  else if (status.detail) text = status.detail;
  else if (!source) text = '';               // the start screen says what to do
  else if (!status.enabled) text = 'Inference is off.';
  else if (status.paused) text = source.owner ? 'The video is paused.' : 'The picture has stopped. If the video popped out of its tab, go back to that tab.';
  else if (!everSeen) text = searching ? 'Looking for the match in the shared page…' : latest ? 'No players found on the pitch yet. A wide shot is needed.' : 'Working on the first positions…';
  else if (latest?.visual_evidence === 'no_pitch_detections') text = 'No wide shot right now. Holding the last positions.';
  else if (latest?.trouble) text = `Hybrid reply failed (${latest.trouble}). Using the CNN and trying again.`;
  $('notice').textContent = text;
}

// Pitch. Elements persist so CSS can glide each player between updates.
const dots = new Map();
const ink = hex => { const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16)); return r * .3 + g * .59 + b * .11 > 150 ? '#111' : '#fff'; };
function drawKits() {
  for (const [slot, g] of dots) {
    const side = slot < 11 ? 'home' : 'away', p = teams[side].players[slot % 11];
    g.style.setProperty('--kit', kit(side));
    g.style.setProperty('--ink', ink(kit(side)));
    g.style.display = g.label.style.display = p.off ? 'none' : '';
    // What the viewer typed shows at once, without waiting for the next prediction.
    const n = number(p) ?? found[slot] ?? '';
    g.querySelector('.number').textContent = n;
    g.firstChild.setAttribute('r', n ? 2 : 1.3);
  }
  nameDots();
  drawSheets();
  for (const side of SIDES) $('sheet-' + side).style.setProperty('--kit', kit(side));
  document.querySelectorAll('[data-kit]').forEach(e => { if (document.activeElement !== e) e.value = kit(e.dataset.kit); });
}
function nameDots() {
  for (const [slot, g] of dots) {
    const { name } = teams[slot < 11 ? 'home' : 'away'].players[slot % 11];
    // Surnames only, initials would just crowd the pitch.
    g.label.textContent = $('names').checked || g.matches('.picked') ? name.trim().replace(/^\S{1,2}\.\s+/, '') : '';
  }
}
function show(m) {
  if (!source) return;
  latest = m;
  kitsSeen = m.kits;
  const seen = m.visual_evidence !== 'no_pitch_detections', now = performance.now();
  if (lastArrival) step = Math.min(4, Math.max(.4, (now - lastArrival) / 1000));
  lastArrival = now;
  for (const id of ['players', 'labels']) {
    $(id).style.setProperty('--step', step + 's');
    $(id).classList.toggle('stale', !seen);
  }
  const lag = Math.max(0, (Date.now() - m.stamp) / 1000);
  const linked = m.people.filter(p => p.shirt).length;
  $('stats').textContent = `${lag.toFixed(1)} s behind` + (m.mode === 'cnn' ? '' : m.reply_age == null ? ', waiting for a hybrid reply' : `, hybrid reply ${m.reply_age.toFixed(0)} s old`);
  $('details').textContent = `${m.people.length} people detected, ${linked} matched to players. Home attacks ${m.home_attacks === 'R' ? 'right' : 'left'}.`;
  draw(m, seen);
  notice();
}
function draw(m, seen) {
  // Light what the camera sees. In a close-up the light goes out.
  const lit = $('cone').checked ? m.area : [[-80, -60], [80, -60], [80, 60], [-80, 60]];
  $('light').classList.toggle('dark', !lit.length);
  if (lit.length) $('area').setAttribute('points', lit.map(([x, y]) => `${x},${-y}`).join(' '));
  const matched = $('match').checked;
  $('people').replaceChildren(...m.people.filter(p => !matched || !p.shirt).map(p =>
    shape('circle', { cx: p.xy[0], cy: -p.xy[1], r: 1, style: `--kit:${p.home >= .75 ? kit('home') : p.home <= .25 ? kit('away') : '#a9c2b2'}` })));
  // A close-up says nothing about the pitch, so keep the last supported picture.
  if (seen) {
    everSeen = true;
    // One dot per lineup slot, so a player keeps theirs when a number is learned.
    for (const p of Object.values(m.players)) {
      let g = dots.get(p.slot);
      if (!g) {
        g = shape('g');
        g.append(shape('circle'), shape('circle', { class: 'ring', r: 2.6 }), shape('text', { class: 'number' }));
        // Names lie under every dot, so they never hide a neighbour's number.
        g.label = shape('text', { y: 4 });
        $('labels').append(g.label);
        dots.set(p.slot, g);
        $('players').append(g);
      }
      const [x, y] = matched ? p.xy : p.model;
      g.setAttribute('class', 'player ' + (matched ? p.seen : 'guess') + (g.matches('.picked') ? ' picked' : ''));
      // After a cut the players are simply elsewhere. Only glide what someone could run.
      const [ox, oy] = g.at || [x, y];
      g.style.transition = g.shot !== m.shot || g.side !== m.home_attacks || Math.hypot(x - ox, y - oy) > 4 + 8 * step ? 'none' : '';
      g.shot = m.shot;
      g.side = m.home_attacks;
      g.at = [x, y];
      g.style.transform = `translate(${x}px,${-y}px)`;
      g.label.style.transition = g.style.transition;
      g.label.style.transform = g.style.transform;
      g.label.setAttribute('class', g.getAttribute('class'));
    }
    drawKits();
  }
  drawEnds();
  markSeen();
}
function clearPitch() {
  dots.clear();
  pinned = null;
  pointAt(null);
  for (const id of ['players', 'people', 'labels']) $(id).replaceChildren();
  $('light').classList.add('dark');
  $('stats').textContent = $('details').textContent = '';
  markSeen();
  latest = null; everSeen = false; lastArrival = 0;
}

// Capture.
const worker = new Worker('/static/capture.js');
const whole = { x: 0, y: 0, w: 1, h: 1 };
let crop = whole, searching = false, fileUrl;
const captureRate = $('capture-rate');
if ([...captureRate.options].some(o => o.value === localStorage.captureFps)) captureRate.value = localStorage.captureFps;
captureRate.onchange = () => {
  localStorage.captureFps = captureRate.value;
  $('capture-stats').textContent = '';
  worker.postMessage({ type: 'rate', fps: Number(captureRate.value) });
};
worker.onmessage = ({ data }) => {
  if (data.type === 'grab') grab();
  else if (data.type === 'found') { searching = false; frameCrop(data.crop); notice(); }
  else if (data.type === 'rate') {
    $('capture-stats').textContent = `${data.fps.toFixed(1)} fps sent, ${data.jpegMs.toFixed(1)} ms and ${Math.round(data.bytes / 1000)} kB per frame`;
  }
  else if (data.type === 'error' || data.type === 'closed') { stop(); if (data.detail) $('notice').textContent = data.detail; }
};
// Portable capture: copy whatever the preview is showing.
const copy = document.createElement('canvas'), copier = copy.getContext('2d', { alpha: false });
async function grab() {
  const v = $('video');
  let bitmap = null;
  try {
    if (v.readyState >= 2 && v.videoWidth) {
      // By way of a canvas, because Safari's engine returns blank bitmaps from a video.
      const scale = Math.min(1, 1920 / v.videoWidth), w = Math.round(v.videoWidth * scale), h = Math.round(v.videoHeight * scale);
      if (copy.width !== w || copy.height !== h) { copy.width = w; copy.height = h; }
      copier.drawImage(v, 0, 0, w, h);
      bitmap = await createImageBitmap(copy);
    }
  } catch { /* next tick */ }
  worker.postMessage({ type: 'bitmap', bitmap, ts: performance.now() / 1000 }, bitmap ? [bitmap] : []);
}
function begin(stream, owner) {
  const track = stream?.getVideoTracks()[0];
  source = { track, owner };
  track?.addEventListener('ended', () => { if (source?.track === track) stop(); });
  const direct = track && 'MediaStreamTrackProcessor' in window && !new URLSearchParams(location.search).has('portable');
  const readable = direct ? new MediaStreamTrackProcessor({ track, maxBufferSize: 2 }).readable : null;
  searching = !owner;
  setTimeout(() => { if (searching) { searching = false; notice(); } }, 6500);
  frameCrop(whole);
  $('capture-stats').textContent = '';
  worker.postMessage({ type: 'start', readable, crop, auto: !owner, fps: Number(captureRate.value),
    url: `ws://${location.host}/frames` }, readable ? [readable] : []);
  $('source').hidden = $('stop').hidden = false;
  $('share').textContent = 'Share another tab';
  $('share').classList.remove('primary');
  if (owner) openPanel(true);               // a file plays there
  clearPitch();
  setEnabled(true);
}
function stop() {
  worker.postMessage({ type: 'stop' });
  source?.track?.stop();
  source = null;
  const v = $('video');
  v.pause(); v.srcObject = null; v.removeAttribute('src'); v.controls = false; v.load();
  $('source').hidden = $('stop').hidden = true;
  $('share').textContent = 'Share the match';
  $('share').classList.add('primary');
  clearPitch();
  notice();
}
function failed(e) { if (e.name !== 'NotAllowedError' && e.name !== 'AbortError') $('notice').textContent = e.message; }
$('share').onclick = $('start-share').onclick = async event => {
  let popped;
  try {
    if (!navigator.mediaDevices?.getDisplayMedia) throw new Error('This browser cannot share the screen. Open a video file instead.');
    const options = {
      video: { displaySurface: 'browser', frameRate: { ideal: 30, max: 60 }, width: { max: 1920 }, height: { max: 1080 } },
      audio: false, selfBrowserSurface: 'exclude', surfaceSwitching: 'exclude' };
    if ('CaptureController' in window) {
      // Land on the match tab. Leaving it makes some browsers pop the video out of the page.
      options.controller = new CaptureController();
      try { options.controller.setFocusBehavior('focus-captured-surface'); } catch { /* the default is the same */ }
    }
    // The click may have been in the floating pitch, whose window then holds the permission to ask.
    const asking = (event.view || window).navigator.mediaDevices.getDisplayMedia(options);
    // One click allows both, so open the pitch while the browser shows its list.
    if (!floating && $('float').checked && 'documentPictureInPicture' in window) popped = popOut();
    const stream = await asking;
    if (source) stop();
    $('video').srcObject = stream;
    $('video').play();
    begin(stream);
  } catch (e) { popped?.then(w => w?.close()); failed(e); }
};
$('open').onclick = $('open-video').onclick = () => $('file').click();
$('file').onchange = async () => {
  const file = $('file').files[0];
  $('file').value = '';
  if (!file) return;
  if (source) stop();
  const v = $('video');
  URL.revokeObjectURL(fileUrl);
  v.src = fileUrl = URL.createObjectURL(file);
  v.controls = true;
  try { await v.play(); begin(v.captureStream?.(), v); } catch (e) { failed(e); }
};
$('video').addEventListener('seeked', () => { if (source?.owner) reset(); });
$('stop').onclick = stop;

// Crop, locked to 16:9 because the model was trained on whole broadcast frames.
function frameCrop(c) {
  crop = c;
  Object.assign($('crop').style, { left: c.x * 100 + '%', top: c.y * 100 + '%', width: c.w * 100 + '%', height: c.h * 100 + '%' });
  $('crop').hidden = c.w === 1;
}
function setCrop(c, auto = false) { searching = auto; frameCrop(c); worker.postMessage({ type: 'crop', crop, auto }); }
let from = null;
const point = e => { const r = $('frame').getBoundingClientRect(); return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)), r.width / r.height]; };
$('frame').onpointerdown = e => { if (source?.owner) return; from = point(e); $('frame').setPointerCapture(e.pointerId); };
let draft = null;
$('frame').onpointermove = e => {
  if (!from) return;
  const [x, y, aspect] = point(e), right = x >= from[0], down = y >= from[1];
  const k = aspect / (16 / 9);              // height share per width share at 16:9
  let w = Math.max(Math.abs(x - from[0]), Math.abs(y - from[1]) / k);
  w = Math.min(w, right ? 1 - from[0] : from[0], (down ? 1 - from[1] : from[1]) / k);
  draft = { x: right ? from[0] : from[0] - w, y: down ? from[1] : from[1] - w * k, w, h: w * k };
  if (w > .02) Object.assign($('crop').style, { left: draft.x * 100 + '%', top: draft.y * 100 + '%', width: w * 100 + '%', height: draft.h * 100 + '%' }), $('crop').hidden = false;
};
$('frame').onpointerup = $('frame').onpointercancel = () => {
  if (from && draft && draft.w > .1) { setCrop(draft); reset(); } else if (from) frameCrop(crop);
  from = draft = null;
};
$('auto').onclick = () => { setCrop(whole, true); reset(); };
$('whole').onclick = () => { setCrop(whole); reset(); };

// Controls.
function reset() { send({ type: 'reset' }); clearPitch(); notice(); }
function setEnabled(on) { $('enabled').checked = on; send({ type: 'configure', enabled: on }); }
$('reset').onclick = reset;
$('enabled').onchange = () => setEnabled($('enabled').checked);
$('mode').onchange = e => send({ type: 'configure', mode: e.target.value });
$('attacks').onchange = e => { send({ type: 'configure', attacks: e.target.value }); clearPitch(); drawEnds(); notice(); };
function openPanel(on) {
  document.querySelector('main').classList.toggle('open', on);
  $('panel').inert = !on;
  $('settings').setAttribute('aria-expanded', on);
}
$('settings').onclick = () => openPanel($('panel').inert);
$('key').addEventListener('beforetoggle', () => { $('key').style.bottom = Math.max(16, innerHeight - $('key-button').getBoundingClientRect().top + 8) + 'px'; });
$('panel-close').onclick = () => { openPanel(false); $('settings').focus(); };
function openLineups() { if (!$('lineups').open) $('lineups').showModal(); }
$('lineups-close').onclick = () => $('lineups').close();
$('lineups').onclick = e => { if (e.target === $('lineups')) $('lineups').close(); };
$('choose').onclick = $('start-pick').onclick = () => { if (!pick.on) $('live').click(); openLineups(); };
$('names').checked = localStorage.names !== 'off';
$('names').onchange = () => { localStorage.names = $('names').checked ? 'on' : 'off'; nameDots(); };
for (const id of ['match', 'cone']) $(id).onchange = () => { if (latest) draw(latest, latest.visual_evidence !== 'no_pitch_detections'); };

// Floating pitch. It stays above other windows where the browser allows that.
let floating = null, opening = null, styles = '';
fetch('/static/style.css').then(r => r.text()).then(t => { styles = t.replaceAll('url(/', `url(${location.origin}/`); });
const popOut = () => opening ||= openPitch().finally(() => { opening = null; });
async function openPitch() {
  let size = { width: 640, height: 470 }, w;
  try { size = { ...size, ...JSON.parse(localStorage.floating) }; } catch { /* first time */ }
  try { w = await window.documentPictureInPicture?.requestWindow(size); } catch { /* use a window */ }
  w ||= window.open('', 'pitch', `popup,width=${size.width},height=${size.height}`);
  if (!w) { $('notice').textContent = 'Allow pop-ups for this page to move the pitch out.'; return null; }
  floating = w;
  const d = w.document;
  d.title = 'Pitch';
  d.documentElement.lang = 'en';
  d.head.replaceChildren(Object.assign(d.createElement('style'), { textContent: styles }));
  d.body.className = 'popped';
  const dock = Object.assign(d.createElement('div'), { id: 'dock' });
  dock.append($('sharing'), $('tools'));
  d.body.replaceChildren(dock, $('board'));
  $('away-note').hidden = false;
  $('pop').hidden = true;
  w.addEventListener('resize', () => { localStorage.floating = JSON.stringify({ width: w.innerWidth, height: w.innerHeight }); });
  w.addEventListener('pagehide', () => {
    if (floating !== w) return;
    floating = null;
    $('actions').prepend($('sharing'));
    $('bar').prepend($('tools'));
    $('stage').prepend($('board'));
    $('away-note').hidden = true;
    $('pop').hidden = false;
  });
  return w;
}
$('pop').onclick = popOut;
$('back').onclick = () => floating?.close();
addEventListener('pagehide', () => floating?.close());

$('swap').onclick = () => {
  const [home, away] = SIDES.map(kit);
  teams.home.kit = away; teams.away.kit = home;
  drawTeams(); changed(); clearPitch(); notice();
};

// Lineups from a real match, kept up to date while it is being played.
const pick = { ...{ on: false, league: 'eng.1', game: '' }, ...JSON.parse(localStorage.pick || '{}') };
let applied = '', kitsFor = '', polling, asked = 0;
const savePick = () => { localStorage.pick = JSON.stringify(pick); };
const espn = async path => { const r = await fetch('/espn/' + path), body = await r.json(); if (!r.ok) throw new Error(body.error); return body; };
function gameLabel(m) {
  const score = m.score.every(s => s != null) ? `${m.score[0]}-${m.score[1]}` : 'v';
  if (m.state === 'in') return `Live ${m.clock}: ${m.home} ${score} ${m.away}`;
  if (m.state === 'post') return `${m.home} ${score} ${m.away} (finished)`;
  return `${m.home} v ${m.away}, ${new Date(m.start).toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })}`;
}
function drawTitle(m) {
  const score = m?.score.every(s => s != null) && m.state !== 'pre' ? `${m.score[0]}–${m.score[1]}` : 'v';
  $('title').replaceChildren(m ? `${m.home} ${score} ${m.away}` : 'Live pitch');
  if (m && m.state !== 'pre') $('title').append(el('small', { textContent: m.state === 'post' ? 'Full time' : m.clock }));
  $('choose').textContent = m ? 'Change match' : 'Pick a match';
}
async function follow() {
  clearTimeout(polling);
  if (!pick.on || !pick.game) drawTitle(null);
  if (!pick.on) return;
  const turn = ++asked, current = () => pick.on && turn === asked;
  let wait = 30000;
  try {
    const games = await espn(pick.league);
    if (!current()) return;
    if (!games.some(g => g.id === pick.game)) pick.game = '';
    if (document.activeElement !== $('game') || !$('game').options.length)
      $('game').replaceChildren(new Option(games.length ? 'Choose the match' : 'No matches listed', ''), ...games.map(g => new Option(gameLabel(g), g.id, false, g.id === pick.game)));
    drawTitle(games.find(g => g.id === pick.game));
    let text = '';
    if (pick.game) {
      const m = await espn(`${pick.league}/${pick.game}`);
      if (!current()) return;
      if (m.teams) apply(m.teams);
      text = !m.teams ? 'No lineups yet. They usually come out about an hour before kick-off, and will fill in here.'
        : m.state === 'in' ? 'Substitutions and red cards update by themselves.'
        : m.state === 'post' ? 'Showing the starting elevens.' : 'Lineups are in.';
      if (m.teams && !m.teams.home.kit) text += ' ESPN\'s kit colours are too alike to use, so check that the names are on the right team.';
    }
    $('fixturetext').textContent = text;
  } catch (e) {
    if (!current()) return;
    $('fixturetext').textContent = e.message;
    wait = 10000;
  }
  polling = setTimeout(follow, wait);
}
function apply(next) {
  const text = pick.game + JSON.stringify(next);
  if (text === applied) return;             // leave the viewer's own edits alone until ESPN has news
  applied = text;
  for (const side of SIDES) {
    // Colours only once per match, so a swap survives the next substitution.
    const colour = kitsFor === pick.game ? teams[side].kit : next[side].kit;
    teams[side] = { ...next[side], kit: colour };
  }
  kitsFor = pick.game;
  drawTeams(); changed();
}
function showPick() { $('live').checked = pick.on; $('fixture').hidden = !pick.on; $('league').value = pick.league; }
$('live').onchange = () => {
  pick.on = $('live').checked;
  // Whatever was typed before comes back when this is switched off.
  if (pick.on) localStorage.typed = JSON.stringify(teams);
  else {
    teams = localStorage.typed ? JSON.parse(localStorage.typed) : { home: fresh(), away: fresh() };
    applied = kitsFor = '';
    drawTeams(); changed();
  }
  savePick(); showPick(); follow();
};
$('league').onchange = () => { pick.league = $('league').value; pick.game = ''; $('game').replaceChildren(); $('fixturetext').textContent = ''; savePick(); follow(); };
$('game').onchange = () => { pick.game = $('game').value; $('game').blur(); savePick(); follow(); };

drawTeams();
check();
drawKits();
showPick();
follow();
notice();
connect();
