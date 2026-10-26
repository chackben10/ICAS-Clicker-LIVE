// Floor plan editor: the venue from above (stage at the top), each person's
// start point, walk waypoints and seat; drag to move, click to add, alt-click
// to delete. Edits the scene JSON in place.

const X0 = -5.6, X1 = 5.6, Z0 = -5.4, Z1 = 14.2;
const COLORS = ['#5aa9ff', '#f5b84b', '#c38bff', '#4cc38a', '#ff6b6b', '#3fd0d0'];
const KIND = {
  pew: '#6b4a2b', pew_end: '#6b4a2b', wood: '#9a6634', stage: '#3b4136', piano: '#222', black: '#2a2a2e',
  wall: '#55524a', alcove: '#56604a', door: '#9a6634', tv: '#111', trim: '#4a3018',
};

export class PlanEditor {
  constructor(canvas, world, ui) {
    this.canvas = canvas; this.world = world; this.ui = ui;
    this.spec = null; this.drag = null; this.selected = null;
    this.scale = Math.min(canvas.width / (X1 - X0), canvas.height / (Z1 - Z0));
    canvas.addEventListener('mousedown', (e) => this.down(e));
    window.addEventListener('mousemove', (e) => this.move(e));
    window.addEventListener('mouseup', () => { if (this.drag) { this.drag = null; this.sync(); } });
    ui.json.addEventListener('input', () => { try { this.spec = JSON.parse(ui.json.value); this.people(); this.draw(); ui.message.textContent = ''; } catch (err) { ui.message.textContent = 'JSON: ' + err.message; } });
    ui.person.addEventListener('change', () => { this.selected = ui.person.value; this.draw(); });
  }

  async load(id) {
    const r = await fetch(`/api/scenes/${id}`);
    const p = await r.json();
    this.spec = p.spec;
    this.selected = (this.spec.people || []).find((x) => !x.seat)?.id || null;
    this.people();
    this.sync();
  }

  people() {
    const list = (this.spec?.people || []).filter((p) => !p.seat);
    this.ui.person.innerHTML = list.map((p) => `<option value="${p.id}">${p.id} (${p.actor})${p.role === 'target' ? ' · target' : ''}</option>`).join('');
    if (this.selected) this.ui.person.value = this.selected;
  }

  sync() { this.ui.json.value = JSON.stringify(this.spec, null, 1); this.draw(); }

  px(x, z) { return [(x - X0) * this.scale, (z - Z0) * this.scale]; }
  world_(e) {
    const r = this.canvas.getBoundingClientRect();
    const sx = (e.clientX - r.left) * this.canvas.width / r.width, sy = (e.clientY - r.top) * this.canvas.height / r.height;
    return [+(sx / this.scale + X0).toFixed(2), +(sy / this.scale + Z0).toFixed(2)];
  }

  handles() {
    const out = [];
    for (const p of this.spec?.people || []) {
      if (p.seat || !p.at) continue;   // recorded paths (live recreations) are not dragged
      out.push({ person: p, ref: p.at, kind: 'start' });
      for (const a of p.script || []) {
        if (a.at) out.push({ person: p, ref: a.at, kind: 'at' });
        for (const w of a.walk || []) out.push({ person: p, ref: w, action: a, kind: 'walk' });
      }
    }
    return out;
  }

  hit(e) {
    const [x, z] = this.world_(e);
    let best = null, dist = 0.35;
    for (const h of this.handles()) {
      const d = Math.hypot(h.ref[0] - x, h.ref[1] - z);
      if (d < dist) { best = h; dist = d; }
    }
    return best;
  }

  down(e) {
    if (!this.spec) return;
    const h = this.hit(e);
    if (h && e.altKey && h.kind === 'walk') {
      h.action.walk.splice(h.action.walk.indexOf(h.ref), 1);
      if (!h.action.walk.length) h.person.script.splice(h.person.script.indexOf(h.action), 1);
      this.sync(); return;
    }
    if (h) { this.drag = h; this.selected = h.person.id; this.ui.person.value = this.selected; return; }
    const person = (this.spec.people || []).find((p) => p.id === this.selected);
    if (!person) return;
    const point = this.world_(e);
    person.script ||= [];
    const walks = person.script.filter((a) => a.walk);
    if (walks.length && person.script[person.script.length - 1]?.walk) walks[walks.length - 1].walk.push(point);
    else person.script.push({ walk: [point], speed: 0.9 }, { wait: 3 });
    this.sync();
  }

  move(e) {
    if (!this.drag) return;
    const [x, z] = this.world_(e);
    this.drag.ref[0] = x; this.drag.ref[1] = z;
    this.draw();
  }

  draw() {
    const g = this.canvas.getContext('2d'), W = this.canvas.width, H = this.canvas.height;
    g.fillStyle = '#15181d'; g.fillRect(0, 0, W, H);
    const boxes = [...this.world.venue.boxes].sort((a, b) => a.max[1] - b.max[1]);
    for (const b of boxes) {
      if (['floor', 'ceiling', 'wall-back'].includes(b.name) || b.kind === 'window' || b.kind === 'tv') continue;
      if (b.kind === 'trim' || b.kind === 'cross' || b.kind === 'panel') continue;
      const [x0, z0] = this.px(b.min[0], b.min[2]), [x1, z1] = this.px(b.max[0], b.max[2]);
      g.fillStyle = KIND[b.kind] || '#444';
      g.fillRect(x0, z0, Math.max(1, x1 - x0), Math.max(1, z1 - z0));
    }
    g.fillStyle = '#9aa1ad'; g.font = '12px -apple-system, sans-serif';
    g.fillText('STAGE', ...this.px(-4.4, -4.9)); g.fillText('pulpit', ...this.px(0.7, -2.0));
    g.fillText('table', ...this.px(0.8, 0.9)); g.fillText('cameras', ...this.px(0.4, 12.4));
    const [cx, cz] = this.px(0, 12.6); g.fillStyle = '#5aa9ff'; g.fillRect(cx - 5, cz - 5, 10, 10);
    (this.spec?.people || []).forEach((p, i) => {
      const color = COLORS[i % COLORS.length];
      if (p.seat) {
        const v = this.world.venue, bank = v.pew_banks[p.seat[0]];
        const x = bank[0] + (bank[1] - bank[0]) * p.seat[2], z = v.pew_first + (p.seat[1] - 1) * v.pew_spacing + 0.22;
        const [sx, sz] = this.px(x, z); g.fillStyle = '#7d8592'; g.beginPath(); g.arc(sx, sz, 4, 0, 7); g.fill();
        return;
      }
      if (p.path) {   // a recorded path: drawn, not editable here
        g.strokeStyle = color; g.lineWidth = 1.2; g.beginPath();
        p.path.filter((q) => q[3] !== 'hidden').forEach((q, k) => { const [x, z] = this.px(q[1], q[2]); k ? g.lineTo(x, z) : g.moveTo(x, z); });
        g.stroke();
        const [x0, z0] = this.px(p.path[0][1], p.path[0][2]);
        g.fillStyle = '#fff'; g.font = 'bold 12px -apple-system, sans-serif'; g.fillText(p.id, x0 + 8, z0 - 6);
        return;
      }
      if (!p.at) return;
      const sel = p.id === this.selected;
      let cur = p.at;
      g.strokeStyle = color; g.lineWidth = sel ? 2.5 : 1.5; g.setLineDash([]);
      const start = this.px(...cur);
      g.fillStyle = color; g.beginPath(); g.arc(start[0], start[1], sel ? 8 : 6, 0, 7); g.fill();
      g.fillStyle = '#fff'; g.font = 'bold 12px -apple-system, sans-serif'; g.fillText(p.id, start[0] + 9, start[1] - 7);
      for (const a of p.script || []) {
        if (a.at) { cur = a.at; const q = this.px(...cur); g.strokeRect(q[0] - 6, q[1] - 6, 12, 12); }
        for (const w of a.walk || []) {
          const [x0, z0] = this.px(...cur), [x1, z1] = this.px(...w);
          g.beginPath(); g.moveTo(x0, z0); g.lineTo(x1, z1); g.stroke();
          g.fillStyle = color; g.fillRect(x1 - 4, z1 - 4, 8, 8);
          cur = w;
        }
      }
    });
  }
}
