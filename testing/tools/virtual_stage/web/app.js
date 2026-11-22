import { Stage, THREE, project, ray } from '/web/stage.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { PlanEditor } from '/web/editor.js';

const $ = (s) => document.querySelector(s);
const api = async (path, body) => {
  const r = await fetch(path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await r.json();
  if (!r.ok || j.error) throw new Error(j.error || j.detail || r.statusText);
  return j;
};
const fmt = (x, d = 2) => (x == null || Number.isNaN(x) ? '–' : Number(x).toFixed(d));
const CAPTURE = [1280, 720];

const S = {
  world: null, tab: 'replay', A: null, B: null, t: 0, playing: false, speed: 1, last: performance.now(),
  notes: [], live: null, ws: null, liveState: null, liveSeq: 0, sent: 0, preview: null, roomPose: 0,
  photos: {}, overlays: { truth: true, det: true, guides: true, photo: false, real: true }, recording: null,
};

// --- setup -------------------------------------------------------------------------
const world = await api('/api/world');
S.world = world;
const stage = new Stage(world);
const views = {
  a: stage.makeRenderer($('#view-a canvas'), ...CAPTURE),
  b: stage.makeRenderer($('#view-b canvas'), ...CAPTURE),
  aud: stage.makeRenderer($('#view-aud canvas'), ...CAPTURE),
  dir: stage.makeRenderer($('#view-dir canvas'), 800, 600),
};
for (const k of ['a', 'b', 'aud']) {
  const o = document.querySelector(`#view-${k === 'aud' ? 'aud' : k} canvas.overlay`);
  o.width = CAPTURE[0]; o.height = CAPTURE[1];
  views[k].overlay = o;
  views[k].hud = document.querySelector(`#view-${k === 'aud' ? 'aud' : k} .hud`);
}
const dirCam = new THREE.PerspectiveCamera(50, 4 / 3, 0.1, 200);
dirCam.position.set(4.6, 5.4, 12.8);
const orbit = new OrbitControls(dirCam, $('#view-dir canvas'));
orbit.target.set(0, 1, -1.5);
orbit.update();
const frustum = new THREE.LineSegments(new THREE.BufferGeometry(), new THREE.LineBasicMaterial({ color: 0x5aa9ff }));
const trail = new THREE.Line(new THREE.BufferGeometry(), new THREE.LineBasicMaterial({ color: 0x4cc38a }));
const trailB = new THREE.Line(new THREE.BufferGeometry(), new THREE.LineBasicMaterial({ color: 0xf5b84b }));
const frustumB = new THREE.LineSegments(new THREE.BufferGeometry(), new THREE.LineBasicMaterial({ color: 0xf5b84b }));
stage.helpers.add(frustum, trail, trailB, frustumB);
const audienceView = world.audience;

function fillSelect(sel, items, value = (x) => x.id, label = (x) => x.name) {
  sel.innerHTML = items.map((x) => `<option value="${value(x)}">${label(x)}</option>`).join('');
}
fillSelect($('#fast-scene'), world.scenes, (x) => x.id, (x) => x.name);
fillSelect($('#live-scene'), world.scenes, (x) => x.id, (x) => x.name);
fillSelect($('#scene-pick'), world.scenes, (x) => x.id, (x) => x.name);
fillSelect($('#fast-noise'), world.noise.map((n) => ({ id: n, name: n })));
$('#fast-noise').value = 'typical';
const constants = Object.entries(world.constants);
fillSelect($('#sweep-constant'), constants.map(([k, v]) => ({ id: k, name: `${k} (${v})` })));
$('#constants').innerHTML = constants.map(([k, v]) => `${k} = ${v}`).join('<br>');
fillSelect($('#room-pose'), world.sweep.map((p, i) => ({ id: i, name: `${p[0]} (${p[1]}, ${p[2]}, ${p[3]})` })));

// --- tabs ----------------------------------------------------------------------------
document.querySelectorAll('header [data-tab]').forEach((b) => b.addEventListener('click', () => setTab(b.dataset.tab)));
function setTab(tab) {
  S.tab = tab;
  document.querySelectorAll('header [data-tab]').forEach((b) => b.classList.toggle('on', b.dataset.tab === tab));
  document.querySelectorAll('aside [data-panel]').forEach((s) => s.classList.toggle('hidden', s.dataset.panel !== tab));
  if (tab === 'live') connectLive();
  if (tab === 'scenes') editor.load($('#scene-pick').value);
  if (tab === 'room') { $('#ov-photo').checked = S.overlays.photo = true; }
}

// --- runs ---------------------------------------------------------------------------
async function refreshRuns() {
  const runs = await api('/api/runs');
  $('#runs').innerHTML = runs.map((r) => {
    const m = r.metrics || {};
    const over = Object.entries(r.overrides || {}).map(([k, v]) => `${k.split('.').pop()}=${v}`).join(' ');
    return `<div class="run ${S.A?.id === r.id ? 'a' : ''} ${S.B?.id === r.id ? 'b' : ''}" data-id="${r.id}">
      <div class="t">${r.mode === 'live' ? '● LIVE ' : ''}${r.scene_id} ${r.label ? '· ' + r.label : ''}</div>
      <div class="m">${r.created?.replace('T', ' ')} · ${r.mode === 'live' ? 'Apple Vision' : 'sim detector: ' + (r.noise === 'live' ? 'typical' : r.noise)} ${over ? '· ' + over : ''}</div>
      <div class="m">framed ${fmt(100 * (m.well_framed ?? 0), 0)}% · in shot ${fmt(100 * (m.in_shot ?? 0), 0)}% · pan rev ${fmt(m.pan_visible_rev_min, 1)}/min · pumps ${fmt(m.zoom_pumps_min, 1)}/min${r.notes ? ' · ' + r.notes + ' notes' : ''}</div></div>`;
  }).join('') || '<div class="muted">No runs yet: start a fast run below.</div>';
  document.querySelectorAll('.run').forEach((el) => el.addEventListener('click', (e) => loadRun(el.dataset.id, e.altKey ? 'B' : 'A')));
  return runs;
}
$('#refresh-runs').onclick = refreshRuns;
$('#clear-b').onclick = () => { S.B = null; layout(); refreshRuns(); renderMetrics(); };

function index(run) {
  run.duration = run.frames.length ? run.frames[run.frames.length - 1].t : 0;
  run.det = { ptz: [], audience: [] };
  for (const d of run.detections || []) (run.det[d.camera] ||= []).push(d);
  run.decisions = (run.events || []).filter((e) => e.event === 'decision');
  run.targets ||= [];
  return run;
}
async function loadRun(id, slot = 'A') {
  const run = index(await api(`/api/runs/${id}`));
  run.id = id;
  S[slot] = run;
  if (slot === 'A') { S.t = Math.min(S.t, run.duration); await loadNotes(); }
  S.preview = null;
  layout();
  updateTrails();
  renderMetrics();
  refreshRuns();
  drawTrack();
}
// A recreated live test carries the real camera's recorded path (ref_*):
// shown beside the simulation, never fed to the tracking.
const hasReal = (run) => !!run?.frames?.[0]?.ref_view;
const realOn = () => S.overlays.real && !S.B && !S.preview && hasReal(S.A);
function layout() {
  const ab = (!!S.B || realOn()) && S.tab !== 'live';
  $('#view-b').classList.toggle('hidden', !ab);
  $('#programs').classList.toggle('ab', ab);
  $('#view-a .which').textContent = ab ? (S.B ? 'A' : 'SIMULATED') : '';
  $('#view-b .which').textContent = S.B ? 'B' : 'REAL CAMERA PATH (live, rendered)';
  loadRecording();
}
async function loadRecording() {
  const ref = S.A?.scene?.reference;
  const show = realOn() && ref?.recording;
  $('#view-real').classList.toggle('hidden', !show);
  if (!show) { S.recording = null; return; }
  if (S.recording?.name === ref.recording) return;
  const manifest = await api(`/api/recordings/${ref.recording}`);
  const video = $('#view-real video');
  video.src = `/recordings/${ref.recording}/${manifest.files.ptz}`;
  // Scene t = 0 is LEAD seconds before the arm.
  const t0 = Date.parse(ref.armed_utc[0]) / 1000 - (S.A.scene.arm_at || 0);
  S.recording = { name: ref.recording, start: manifest.start, end: manifest.end, t0, video };
}
function syncRecording() {
  const r = S.recording;
  if (!r || !r.video.duration) return;
  const real = r.t0 + S.t;
  const target = real - r.start;   // the served copy is retimed to real time
  const hud = $('#view-real .hud');
  if (target < 0 || target > r.video.duration) { hud.textContent = 'recording not running at this time'; r.video.pause(); return; }
  hud.textContent = `recording ${fmt(real - r.start, 1)} s`;
  const rate = S.speed;
  if (S.playing) {
    if (Math.abs(r.video.currentTime - target) > 0.5) r.video.currentTime = target;
    r.video.playbackRate = Math.max(0.0625, Math.min(16, rate));
    if (r.video.paused) r.video.play().catch(() => {});
  } else {
    if (!r.video.paused) r.video.pause();
    if (Math.abs(r.video.currentTime - target) > 0.05) r.video.currentTime = target;
  }
}

function at(list, t) { // last item with item.t <= t
  let lo = 0, hi = list.length - 1, best = -1;
  while (lo <= hi) { const mid = (lo + hi) >> 1; if (list[mid].t <= t) { best = mid; lo = mid + 1; } else hi = mid - 1; }
  return best;
}
function frameAt(run, t) {
  const f = run.frames;
  if (!f.length) return null;
  const i = Math.max(0, at(f, t));
  const a = f[i], b = f[Math.min(f.length - 1, i + 1)];
  const k = b.t > a.t ? Math.min(1, Math.max(0, (t - a.t) / (b.t - a.t))) : 0;
  const lerp = (x, y) => x + (y - x) * k;
  const view = { ...a.view, yaw: lerp(a.view.yaw, b.view.yaw), pitch: lerp(a.view.pitch, b.view.pitch),
    hfov: lerp(a.view.hfov, b.view.hfov), vfov: lerp(a.view.vfov, b.view.vfov) };
  const byId = new Map(b.people.map((p) => [p.id, p]));
  const people = a.people.map((p) => {
    const q = byId.get(p.id);
    return q && q.visible === p.visible ? { ...p, x: lerp(p.x, q.x), y: lerp(p.y, q.y), z: lerp(p.z, q.z) } : p;
  });
  const out = { ...a, view, people, pose: a.pose.map((v, j) => lerp(v, b.pose[j])) };
  if (a.ref_view && b.ref_view) {
    out.ref_view = { ...a.ref_view, yaw: lerp(a.ref_view.yaw, b.ref_view.yaw), pitch: lerp(a.ref_view.pitch, b.ref_view.pitch),
      hfov: lerp(a.ref_view.hfov, b.ref_view.hfov), vfov: lerp(a.ref_view.vfov, b.ref_view.vfov) };
    out.ref_pose = a.ref_pose.map((v, j) => lerp(v, b.ref_pose[j]));
  }
  return out;
}

// --- metrics -------------------------------------------------------------------------
const METRICS = [
  ['well_framed', 'Well framed', 1, '%'], ['in_shot', 'In shot', 1, '%'], ['too_wide', 'Too wide', -1, '%'],
  ['too_tight', 'Too tight', -1, '%'], ['head_cut', 'Head cut', -1, '%'], ['longest_loss_s', 'Longest loss (s)', -1],
  ['torso_error_p50', 'Torso off-centre p50', -1], ['torso_error_p90', 'Torso off-centre p90', -1],
  ['headroom_error_p50', 'Headroom error p50', -1], ['pan_visible_rev_min', 'Pan reversals ≥2%/min', -1],
  ['tilt_visible_rev_min', 'Tilt reversals ≥2%/min', -1], ['pan_small_rev_min', 'Pan wobble ≥0.5%/min', -1],
  ['tilt_small_rev_min', 'Tilt wobble ≥0.5%/min', -1], ['zoom_pumps_min', 'Zoom pumps/min', -1], ['zoom_busy', 'Lens moving', -1, '%'],
];
function renderMetrics() {
  const a = S.A?.metrics || {}, b = S.B?.metrics, real = S.A?.reference_metrics;
  const other = b || real;
  const v = (m, key, pct) => (m?.[key] == null ? '–' : pct ? fmt(100 * m[key], 0) + '%' : fmt(m[key], 2));
  $('#metrics').innerHTML = `<tr><th></th><th>${b ? 'A' : 'Sim'}</th>${b ? '<th>B</th>' : ''}${real ? '<th title="the real camera, live, scored on the same recreated people">Real</th>' : ''}</tr>` +
    METRICS.map(([key, label, dir, pct]) => {
      let cls = '';
      if (other && a[key] != null && other[key] != null && a[key] !== other[key]) cls = (a[key] - other[key]) * dir > 0 ? 'better' : 'worse';
      return `<tr><td>${label}</td><td class="${cls}">${v(a, key, pct)}</td>${b ? `<td>${v(b, key, pct)}</td>` : ''}${real ? `<td>${v(real, key, pct)}</td>` : ''}</tr>`;
    }).join('') + (S.A?.code ? `<tr><td>Tracking code</td><td colspan="3" style="text-align:left">${S.A.code}</td></tr>` : '');
}

// --- notes ---------------------------------------------------------------------------
async function loadNotes() {
  S.notes = S.A ? await api(`/api/runs/${S.A.id}/notes`) : [];
  renderNotes();
}
function renderNotes() {
  $('#notes').innerHTML = S.notes.length ? S.notes.map((n, i) => `<div class="note" data-t="${n.t}">
      <span class="when">${fmt(n.t, 1)}s</span><span class="pill ${n.verdict}">${n.verdict}</span><span>${(n.text || '').replace(/</g, '&lt;')}</span>
      <span class="x" data-del="${i}">✕</span></div>`).join('') : '<span class="muted">No notes yet.</span>';
  document.querySelectorAll('.note').forEach((el) => el.addEventListener('click', async (e) => {
    if (e.target.dataset.del !== undefined) { S.notes = await api(`/api/runs/${S.A.id}/notes`, { delete: +e.target.dataset.del }); renderNotes(); drawTrack(); return; }
    S.t = +el.dataset.t; S.playing = false;
  }));
  drawTrack();
}
async function addNote(verdict) {
  if (!S.A) return;
  const text = $('#note-text').value.trim();
  S.notes = await api(`/api/runs/${S.A.id}/notes`, { t: S.t, verdict, text });
  $('#note-text').value = '';
  renderNotes();
}
$('#like').onclick = () => addNote('like');
$('#dislike').onclick = () => addNote('dislike');
$('#note').onclick = () => addNote('note');

// --- transport -----------------------------------------------------------------------
$('#play').onclick = () => { S.playing = !S.playing; };
$('#speed').onchange = (e) => { S.speed = +e.target.value; };
for (const k of ['truth', 'det', 'guides', 'photo', 'real']) $('#ov-' + k).onchange = (e) => { S.overlays[k] = e.target.checked; layout(); };
document.addEventListener('keydown', (e) => {
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName)) {
    if (e.key === 'Enter' && document.activeElement.id === 'note-text') addNote('note');
    return;
  }
  if (e.key === ' ') { S.playing = !S.playing; e.preventDefault(); }
  if (e.key === 'ArrowRight') S.t += e.shiftKey ? 5 : 1;
  if (e.key === 'ArrowLeft') S.t = Math.max(0, S.t - (e.shiftKey ? 5 : 1));
  if (e.key === 'l') addNote('like');
  if (e.key === 'd') addNote('dislike');
  if (e.key === 'n') { $('#note-text').focus(); e.preventDefault(); }
});
const track = $('#track');
let dragging = false;
const seek = (e) => {
  const run = S.preview || S.A;
  if (!run) return;
  const r = track.getBoundingClientRect();
  S.t = Math.max(0, Math.min(run.duration, (e.clientX - r.left) / r.width * run.duration));
};
track.addEventListener('mousedown', (e) => { dragging = true; seek(e); });
window.addEventListener('mousemove', (e) => dragging && seek(e));
window.addEventListener('mouseup', () => { dragging = false; });

function drawTrack() {
  const g = track.getContext('2d'), W = track.width, H = track.height;
  g.clearRect(0, 0, W, H);
  const run = S.preview || S.A;
  if (!run || !run.duration) return;
  const x = (t) => (t / run.duration) * W;
  const lane = (y0, y1, values, color, dash = []) => {
    g.strokeStyle = color; g.setLineDash(dash); g.lineWidth = 2; g.beginPath();
    values.forEach(([t, v], i) => { const px = x(t), py = y1 - v * (y1 - y0); i ? g.lineTo(px, py) : g.moveTo(px, py); });
    g.stroke(); g.setLineDash([]);
  };
  g.fillStyle = '#7d8592'; g.font = '20px -apple-system, sans-serif';
  g.fillText('zoom', 6, 40); g.fillText('pan / tilt speed', 6, 128);
  const series = (r, fn) => r.frames.filter((_, i) => i % 3 === 0).map((f) => [f.t, fn(f)]);
  lane(14, 84, series(run, (f) => (f.pose[2] - 1365) / 2730), '#5aa9ff');
  if (S.B && !S.preview) lane(14, 84, series(S.B, (f) => (f.pose[2] - 1365) / 2730), '#f5b84b', [8, 6]);
  else if (hasReal(run) && !S.preview) lane(14, 84, series(run, (f) => (f.ref_pose[2] - 1365) / 2730), '#ffffff', [6, 6]);
  if (run.frames[0]?.speeds) {
    lane(96, 186, series(run, (f) => 0.5 - (f.speeds[0] - 50) / 98), '#ff9f43');
    lane(96, 186, series(run, (f) => 0.5 - (f.speeds[1] - 50) / 98), '#4cc38a');
  }
  g.fillStyle = 'rgba(255,107,107,.85)';
  for (const t of run.metrics?.lost_at || []) g.fillRect(x(t), 0, 2, 10);
  for (const n of S.preview ? [] : S.notes) {
    g.fillStyle = n.verdict === 'like' ? '#4cc38a' : n.verdict === 'dislike' ? '#ff6b6b' : '#f5b84b';
    g.beginPath(); g.moveTo(x(n.t), 12); g.lineTo(x(n.t) - 9, 0); g.lineTo(x(n.t) + 9, 0); g.fill();
  }
  for (const e of run.events || []) if (e.event === 'arm' && e.ok !== false) { g.fillStyle = '#5aa9ff'; g.fillRect(x(e.t), 0, 3, H); }
  g.fillStyle = '#fff'; g.fillRect(x(S.t) - 1, 0, 3, H);
}

// --- overlays ------------------------------------------------------------------------
function rect(g, b, W, H, color, dash = [], width = 2) {
  if (!b) return;
  g.strokeStyle = color; g.lineWidth = width; g.setLineDash(dash);
  g.strokeRect(b[0] * W, b[1] * H, b[2] * W, b[3] * H); g.setLineDash([]);
}
function dot(g, p, W, H, color, r = 5) {
  if (!p || p[0] == null) return;
  g.fillStyle = color; g.beginPath(); g.arc(p[0] * W, p[1] * H, r, 0, 7); g.fill();
}
function drawGuides(g, W, H) {
  g.strokeStyle = 'rgba(255,255,255,.35)'; g.lineWidth = 1;
  g.beginPath(); g.moveTo(W / 2 - 14, H / 2); g.lineTo(W / 2 + 14, H / 2); g.moveTo(W / 2, H / 2 - 14); g.lineTo(W / 2, H / 2 + 14); g.stroke();
  g.strokeStyle = 'rgba(255,255,255,.12)';
  for (const f of [1 / 3, 2 / 3]) { g.beginPath(); g.moveTo(f * W, 0); g.lineTo(f * W, H); g.moveTo(0, f * H); g.lineTo(W, f * H); g.stroke(); }
  g.strokeStyle = 'rgba(255,255,255,.5)'; g.setLineDash([10, 8]);
  g.beginPath(); g.moveTo(0, 0.10 * H); g.lineTo(W, 0.10 * H); g.stroke(); g.setLineDash([]);
  g.fillStyle = 'rgba(255,255,255,.6)'; g.font = '16px -apple-system, sans-serif'; g.fillText('10% headroom', 8, 0.10 * H - 6);
}
function drawDetections(g, list, W, H) {
  for (const s of list || []) {
    rect(g, s.box, W, H, '#ff9f43', [], 2);
    g.fillStyle = '#ff9f43'; g.font = 'bold 16px ui-monospace, Menlo, monospace';
    g.fillText('#' + s.id, s.box[0] * W + 3, s.box[1] * H + 16);
    const b = s.body;
    if (b) {
      dot(g, [b.head_x, b.head_y], W, H, '#ff9f43', 4);
      dot(g, [b.shoulder_x, b.shoulder_y], W, H, '#ff9f43', 4);
      dot(g, [b.hip_x, b.hip_y], W, H, '#ff9f43', 4);
      if (b.head_top != null && b.head_x != null) { g.fillRect(b.head_x * W - 8, b.head_top * H - 1, 16, 3); }
    }
  }
}
function drawTruth(g, truths, targets, W, H) {
  for (const [id, t] of Object.entries(truths || {})) {
    if (!t) continue;
    const target = targets.includes(id);
    const c = target ? '#4cc38a' : 'rgba(76,195,138,.45)';
    rect(g, t.extent, W, H, c, [6, 6], 1.5);
    if (target && t.torso_x != null) {
      g.strokeStyle = c; g.lineWidth = 2; g.beginPath();
      const top = t.head_top ? t.head_top[1] : t.extent[1];
      g.moveTo(t.torso_x * W, top * H); g.lineTo(t.torso_x * W, (t.extent[1] + t.extent[3]) * H); g.stroke();
    }
    dot(g, t.head_top, W, H, c, 5);
    if (target) { dot(g, t.shoulders, W, H, c, 4); dot(g, t.hips, W, H, t.hips?.[2] ? c : 'rgba(76,195,138,.35)', 4); }
  }
}
function decisionAt(run, t) {
  if (run.telemetry?.length) {
    const i = at(run.telemetry, t);
    if (i < 0) return '';
    const a = run.telemetry[i].automation || {};
    const d = a.decision || {};
    return `${a.state || ''} ${d.state ? '· ' + d.state : ''} ${a.trackingSource ? '· ' + a.trackingSource : ''} ${a.message ? '· ' + a.message.slice(0, 70) : ''}`;
  }
  const i = at(run.decisions, t);
  if (i < 0) return '';
  const e = run.decisions[i];
  return `${e.state} · ${e.decision || 'no decision'} · ${e.source || ''} · ${e.rate || 4}/s`;
}
function photo(name) {
  if (!S.photos[name]) { const im = new Image(); im.src = '/reference/' + name; S.photos[name] = im; }
  return S.photos[name];
}

function drawProgramOverlay(target, frame, run) {
  const g = target.overlay.getContext('2d'), W = target.overlay.width, H = target.overlay.height;
  g.clearRect(0, 0, W, H);
  if (S.tab === 'room' && S.overlays.photo) {
    const pose = world.sweep[S.roomPose];
    const im = photo(pose[0] === 'reference' ? 'ptz.jpg' : pose[0] === 'structural-wide' ? 'ptz-wide.jpg' : '');
    if (im.complete && im.naturalWidth) { g.globalAlpha = +$('#room-opacity').value; g.drawImage(im, 0, 0, W, H); g.globalAlpha = 1; }
  }
  if (S.overlays.guides) drawGuides(g, W, H);
  if (!frame) return;
  if (S.overlays.truth && frame.truth) drawTruth(g, frame.truth.ptz, run?.targets || [], W, H);
  if (S.overlays.det && run?.det) { const i = at(run.det.ptz, S.t); if (i >= 0) drawDetections(g, run.det.ptz[i].subjects, W, H); }
}
function drawAudienceOverlay(frame, run, ptzView) {
  const target = views.aud, g = target.overlay.getContext('2d'), W = target.overlay.width, H = target.overlay.height;
  g.clearRect(0, 0, W, H);
  if (S.overlays.photo) {
    const im = photo('audience.jpg');
    if (im.complete && im.naturalWidth) { g.globalAlpha = S.tab === 'room' ? +$('#room-opacity').value : 0.45; g.drawImage(im, 0, 0, W, H); g.globalAlpha = 1; }
  }
  if (!frame) return;
  if (ptzView) { // where the PTZ is looking, on a plane through the target
    const tp = frame.people?.find((p) => (run?.targets || []).includes(p.id));
    const z = tp ? tp.z : -1.5;
    const pts = [[0, 0], [1, 0], [1, 1], [0, 1]].map(([u, v]) => {
      const d = ray(ptzView, u, v), s = (z - ptzView.position[2]) / d[2];
      return project(audienceView, [0, 1, 2].map((i) => ptzView.position[i] + d[i] * s));
    });
    g.strokeStyle = '#5aa9ff'; g.lineWidth = 2; g.beginPath();
    pts.forEach((p, i) => (i ? g.lineTo(p[0] * W, p[1] * H) : g.moveTo(p[0] * W, p[1] * H))); g.closePath(); g.stroke();
  }
  if (S.overlays.truth && frame.truth) drawTruth(g, frame.truth.audience, run?.targets || [], W, H);
  if (S.overlays.det && run?.det) { const i = at(run.det.audience, S.t); if (i >= 0) drawDetections(g, run.det.audience[i].subjects, W, H); }
}

function setFrustum(line, v) {
  const far = 18, pts = [];
  const corners = [[0, 0], [1, 0], [1, 1], [0, 1]].map(([u, w]) => ray(v, u, w).map((d, i) => v.position[i] + d * far));
  for (const c of corners) pts.push(...v.position, ...c);
  for (let i = 0; i < 4; i++) pts.push(...corners[i], ...corners[(i + 1) % 4]);
  line.geometry.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3));
}
function updateTrails() {
  for (const [line, run] of [[trail, S.A], [trailB, S.B]]) {
    const pts = [];
    if (run) for (const f of run.frames) { const p = f.people.find((q) => run.targets.includes(q.id)); if (p && p.visible) pts.push(p.x, p.y + 0.02, p.z); }
    line.geometry.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3));
    line.visible = pts.length > 0;
  }
}

// --- render loop ---------------------------------------------------------------------
function hudText(frame, run) {
  const p = frame.pose, s = frame.speeds || [50, 50, 50];
  return `t ${fmt(S.t, 2)}s   pan ${Math.round(p[0])}  tilt ${Math.round(p[1])}  zoom ${Math.round(p[2])}  (${fmt(frame.view.hfov, 1)}°)\n` +
    `speed P${Math.round(s[0])} T${Math.round(s[1])} Z${Math.round(s[2])}   ${run ? decisionAt(run, S.t) : ''}`;
}
function renderRun() {
  const run = S.preview || S.A;
  if (!run) return;
  const fa = frameAt(run, S.t);
  stage.setPeople(fa.people);
  stage.render(views.a, fa.view);
  drawProgramOverlay(views.a, fa, run);
  views.a.hud.textContent = hudText(fa, run);
  stage.render(views.aud, audienceView);
  drawAudienceOverlay(fa, run, fa.view);
  views.aud.hud.textContent = '';
  setFrustum(frustum, fa.view);
  frustumB.visible = false;
  if (S.B && !S.preview) {
    const fb = frameAt(S.B, Math.min(S.t, S.B.duration));
    stage.setPeople(fb.people);
    stage.render(views.b, fb.view);
    drawProgramOverlay(views.b, fb, S.B);
    views.b.hud.textContent = hudText(fb, S.B);
    setFrustum(frustumB, fb.view); frustumB.visible = true;
    stage.setPeople(fa.people);
  }
  if (realOn()) {
    stage.render(views.b, fa.ref_view);
    const g = views.b.overlay.getContext('2d'), W = views.b.overlay.width, H = views.b.overlay.height;
    g.clearRect(0, 0, W, H);
    if (S.overlays.guides) drawGuides(g, W, H);
    if (S.overlays.truth && fa.ref_truth) drawTruth(g, fa.ref_truth, run.targets || [], W, H);
    const p = fa.ref_pose;
    views.b.hud.textContent = `real camera  pan ${Math.round(p[0])}  tilt ${Math.round(p[1])}  zoom ${Math.round(p[2])}  (${fmt(fa.ref_view.hfov, 1)}°)\nfrom the live telemetry (${run.scene?.reference?.code || ''})`;
    setFrustum(frustumB, fa.ref_view); frustumB.visible = true;
    syncRecording();
  }
  stage.renderFree(views.dir, dirCam);
}
function renderRoom() {
  const pose = world.sweep_views[S.roomPose];
  stage.setPeople([]);
  stage.render(views.a, pose);
  drawProgramOverlay(views.a, null, null);
  views.a.hud.textContent = `${world.sweep[S.roomPose].join('  ')}   hfov ${fmt(pose.hfov, 1)}°`;
  stage.render(views.aud, audienceView);
  drawAudienceOverlay(null, null, pose);
  setFrustum(frustum, pose);
  stage.renderFree(views.dir, dirCam);
}

let frameCount = 0;
function loop(now) {
  const dt = (now - S.last) / 1000; S.last = now;
  frameCount++;
  if (S.tab === 'live' && S.liveState?.on_air) {
    renderLive();
  } else if (S.tab === 'room') {
    renderRoom();
  } else {
    const run = S.preview || S.A;
    if (run && S.playing) { S.t += dt * S.speed; if (S.t >= run.duration) { S.t = run.duration; S.playing = false; } }
    renderRun();
    if (frameCount % 4 === 0) drawTrack();
  }
  $('#play').textContent = S.playing ? '❚❚ Pause' : '▶ Play';
  const run = S.preview || S.A;
  $('#time').textContent = `${fmt(S.t)} / ${fmt(run?.duration ?? 0)} s`;
  requestAnimationFrame(loop);
}

// --- live ----------------------------------------------------------------------------
function connectLive() {
  if (S.ws && S.ws.readyState <= 1) return;
  const ws = new WebSocket(`ws://127.0.0.1:${world.ports.ws}`);
  ws.binaryType = 'arraybuffer';
  ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.type === 'state') S.liveState = m; };
  ws.onclose = () => { S.ws = null; setTimeout(() => S.tab === 'live' && connectLive(), 1500); };
  S.ws = ws;
}
function sendFrame(canvas, camera, state) {
  const ws = S.ws;
  if (!ws || ws.readyState !== 1 || ws.bufferedAmount > 6e6) return;
  canvas.toBlob(async (blob) => {
    if (!blob) return;
    const header = new TextEncoder().encode(JSON.stringify({ camera, seq: state.seq, t: state.t }));
    const out = new Uint8Array(4 + header.length + blob.size);
    new DataView(out.buffer).setUint32(0, header.length, true);
    out.set(header, 4);
    out.set(new Uint8Array(await blob.arrayBuffer()), 4 + header.length);
    if (ws.readyState === 1) ws.send(out);
    S.sent++;
  }, 'image/jpeg', 0.88);
}
let liveTick = 0;
function renderLive() {
  const st = S.liveState;
  if (!st) return;
  if (st.reference) renderReference();
  liveTick++;
  stage.setPeople(st.people);
  if (st.seq !== S.liveSeq) {
    S.liveSeq = st.seq;
    stage.render(views.a, st.view);
    sendFrame(views.a.canvas, 'ptz', st);              // ~30-60/s, the app gates to its preview rate
    if (liveTick % 2 === 0) {
      stage.render(views.aud, audienceView);
      sendFrame(views.aud.canvas, 'audience', st);
    }
  }
  const W = views.a.overlay.width, H = views.a.overlay.height;
  views.a.overlay.getContext('2d').clearRect(0, 0, W, H);
  if (S.overlays.guides) drawGuides(views.a.overlay.getContext('2d'), W, H);
  views.aud.overlay.getContext('2d').clearRect(0, 0, W, H);
  views.a.hud.textContent = `LIVE ${st.running ? 'scene t ' + fmt(st.t, 1) + 's' : '(idle)'}   pan ${Math.round(st.pose[0])} tilt ${Math.round(st.pose[1])} zoom ${Math.round(st.pose[2])}   frames sent ${S.sent}`;
  setFrustum(frustum, st.view);
  if (liveTick % 3 === 0) stage.renderFree(views.dir, dirCam);
}
let referenceSent = 0;
function renderReference() {
  if (performance.now() - referenceSent < 4000) return;
  referenceSent = performance.now();
  const ref = world.sweep_views[0];
  for (const [view, v, name] of [[views.aud, audienceView, 'reference_audience'], [views.a, ref, 'reference_ptz']]) {
    view.renderer.setSize(1920, 1080, false);
    stage.setPeople([]);
    stage.render(view, v);
    sendFrame(view.canvas, name, { seq: 0, t: 0 });
    view.renderer.setSize(...CAPTURE, false);
  }
}
async function pollLive() {
  if (S.tab === 'live') {
    try {
      const s = await api('/api/live');
      S.live = s;
      $('#launch-cmd').textContent = s.launch_command;
      const a = s.automation || {};
      $('#live-status').textContent =
        `cameras on air: ${s.on_air ? 'yes' : 'no'}   NDI receivers: ptz ${s.ndi_connections?.ptz ?? 0}, audience ${s.ndi_connections?.audience ?? 0}${s.ndi_error ? '\nNDI error: ' + s.ndi_error : ''}\n` +
        `Production Hub Dev (${s.app_url}): ${s.status.app ? 'reachable' : 'not reachable'}${s.app_process != null ? ' (exited ' + s.app_process + ')' : ''}\n` +
        `automation: ${a.state || '–'} ${a.armed ? '· ARMED' : ''} ${a.message ? '· ' + a.message : ''}\n` +
        `frames published: ptz ${s.status.frames.ptz}, audience ${s.status.frames.audience}\n` +
        `scene: ${s.scene} ${s.running ? '· running t=' + s.t + 's' : ''}   pose ${s.pose.join(', ')}`;
    } catch (e) { $('#live-status').textContent = String(e); }
  }
  setTimeout(pollLive, 1000);
}
$('#on-air').onclick = async () => { connectLive(); await api('/api/live/on-air', { scene: $('#live-scene').value }); };
$('#launch-app').onclick = async () => { const r = await api('/api/live/launch-app', {}); $('#live-status').textContent = r.result; };
$('#live-start').onclick = async () => { connectLive(); await api('/api/live/start', { scene: $('#live-scene').value, label: $('#live-label').value }); };
$('#live-stop').onclick = async () => {
  const r = await api('/api/live/stop', {});
  if (r.id) { await refreshRuns(); setTab('replay'); loadRun(r.id); }
};

// --- fast runs and sweeps -------------------------------------------------------------
$('#fast-run').onclick = async () => {
  const btn = $('#fast-run');
  btn.disabled = true; btn.textContent = 'Running…';
  try {
    const r = await api('/api/fast', {
      scene: $('#fast-scene').value, seed: +$('#fast-seed').value, noise: $('#fast-noise').value,
      label: $('#fast-label').value, overrides: $('#fast-overrides').value.split('\n'),
    });
    if ($('#fast-compare').checked && S.A) S.B = S.A;
    await loadRun(r.id, 'A');
  } catch (e) { alert(e.message); }
  btn.disabled = false; btn.textContent = 'Run';
};
$('#sweep-run').onclick = async () => {
  const btn = $('#sweep-run');
  btn.disabled = true; btn.textContent = 'Sweeping…';
  try {
    const r = await api('/api/sweep', {
      scene: $('#fast-scene').value, noise: $('#fast-noise').value, constant: $('#sweep-constant').value,
      values: $('#sweep-values').value.split(',').map((v) => v.trim()).filter(Boolean), seeds: +$('#sweep-seeds').value,
      overrides: $('#fast-overrides').value.split('\n'), label: $('#fast-label').value || 'sweep',
    });
    const rows = r.results.map((x) => x.error ? `<tr><td>${x.value}</td><td colspan="6" class="worse">${x.error.slice(-120)}</td></tr>` :
      `<tr data-id="${x.id}"><td>${x.value}</td><td>${x.seed}</td><td>${fmt(100 * x.metrics.well_framed, 0)}%</td><td>${fmt(100 * x.metrics.in_shot, 0)}%</td>
       <td>${fmt(x.metrics.pan_visible_rev_min, 1)}</td><td>${fmt(x.metrics.tilt_visible_rev_min, 1)}</td><td>${fmt(x.metrics.zoom_pumps_min, 1)}</td></tr>`).join('');
    $('#sweep').innerHTML = `<table><tr><th>value</th><th>seed</th><th>framed</th><th>in shot</th><th>pan rev</th><th>tilt rev</th><th>pumps</th></tr>${rows}</table>`;
    document.querySelectorAll('#sweep tr[data-id]').forEach((tr) => tr.addEventListener('click', (e) => loadRun(tr.dataset.id, e.altKey ? 'B' : 'A')));
    refreshRuns();
  } catch (e) { alert(e.message); }
  btn.disabled = false; btn.textContent = 'Sweep';
};

// --- scenes ---------------------------------------------------------------------------
const editor = new PlanEditor($('#plan'), world, {
  json: $('#scene-json'), person: $('#scene-person'), message: $('#scene-msg'),
});
$('#scene-pick').onchange = () => editor.load($('#scene-pick').value);
$('#scene-save').onclick = async () => {
  const name = $('#scene-save-name').value.trim() || $('#scene-pick').value;
  try {
    const spec = JSON.parse($('#scene-json').value);
    await api(`/api/scenes/${name}`, spec);
    $('#scene-msg').textContent = `Saved ${name}.`;
    world.scenes = await api('/api/scenes');
    for (const sel of ['#fast-scene', '#live-scene', '#scene-pick']) {
      const keep = $(sel).value;
      fillSelect($(sel), world.scenes); $(sel).value = sel === '#scene-pick' ? name : keep;
    }
  } catch (e) { $('#scene-msg').textContent = e.message; }
};
$('#scene-preview').onclick = async () => {
  const name = $('#scene-save-name').value.trim() || $('#scene-pick').value;
  try {
    const spec = JSON.parse($('#scene-json').value);
    await api(`/api/scenes/${name}`, spec);
    const p = await api(`/api/scenes/${name}`);
    const ids = Object.keys(p.tracks), n = p.tracks[ids[0]].length;
    const frames = [];
    for (let i = 0; i < n; i++) frames.push({ t: i / p.rate, pose: p.pose, view: p.view, people: ids.map((id) => p.tracks[id][i]) });
    S.preview = { frames, duration: frames[frames.length - 1].t, targets: (spec.people || []).filter((x) => x.role === 'target').map((x) => x.id), events: [] };
    S.t = 0; S.playing = true;
  } catch (e) { $('#scene-msg').textContent = e.message; }
};

// --- room check -------------------------------------------------------------------------
$('#room-pose').onchange = (e) => { S.roomPose = +e.target.value; };

// --- go ---------------------------------------------------------------------------------
const runs = await refreshRuns();
if (runs.length) await loadRun(runs[0].id);
renderMetrics();
$('#status').textContent = `${Object.keys(world.actors).length} actors · ${world.scenes.length} scenes · ${runs.length} runs`;
pollLive();
requestAnimationFrame(loop);
