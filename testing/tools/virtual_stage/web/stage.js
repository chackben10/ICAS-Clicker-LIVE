// The sanctuary in Three.js, built from the same boxes as venue.py, with
// people as camera-facing billboards of real cut-outs (as world.billboard).
import * as THREE from 'three';

const DEG = Math.PI / 180;
export const ASPECT = 16 / 9;

// --- camera maths, identical to optics.View ------------------------------------
export function basis(view) {
  const y = view.yaw * DEG, p = view.pitch * DEG;
  const sy = Math.sin(y), cy = Math.cos(y), sp = Math.sin(p), cp = Math.cos(p);
  return { right: [cy, 0, sy], up: [sy * sp, cp, -cy * sp], forward: [sy * cp, -sp, -cy * cp] };
}
export function project(view, point) {
  const { right, up, forward } = basis(view);
  const d = [point[0] - view.position[0], point[1] - view.position[1], point[2] - view.position[2]];
  const x = d[0] * right[0] + d[1] * right[1] + d[2] * right[2];
  const y = d[0] * up[0] + d[1] * up[1] + d[2] * up[2];
  const z = d[0] * forward[0] + d[1] * forward[1] + d[2] * forward[2];
  const tx = Math.tan(view.hfov * DEG / 2), ty = tx / ASPECT;
  return [0.5 + x / (2 * tx * z), 0.5 - y / (2 * ty * z), z];
}
export function ray(view, u, v) {
  const { right, up, forward } = basis(view);
  const tx = Math.tan(view.hfov * DEG / 2), ty = tx / ASPECT;
  const d = [0, 1, 2].map(i => forward[i] + right[i] * (u - 0.5) * 2 * tx - up[i] * (v - 0.5) * 2 * ty);
  const n = Math.hypot(...d);
  return d.map(x => x / n);
}
export function vfov(hfov) { return 2 * Math.atan(Math.tan(hfov * DEG / 2) / ASPECT) / DEG; }

export function spriteWorldSize(sprite, height, upper) {
  const [w, h] = sprite.size;
  let m;
  if (upper || !sprite.full_body) {
    const s = sprite.joints.left_shoulder || sprite.joints.right_shoulder;
    const span = Math.max(0.05, (s ? s[1] : 0.3) - sprite.top);
    m = 0.20 * height / span;
  } else {
    m = height / Math.max(0.1, sprite.bottom - sprite.top);
  }
  return [m * w / h, m, (1 - sprite.bottom) * m];
}

// --- procedural textures (detail for Vision and relocalization) -----------------
function canvasTexture(size, paint, repeat = true) {
  const c = document.createElement('canvas');
  c.width = c.height = size;
  paint(c.getContext('2d'), size);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  if (repeat) t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.anisotropy = 4;
  return t;
}
function seeded(seed) { let s = seed; return () => (s = (s * 16807) % 2147483647) / 2147483647; }
function wood(base, dark, seed) {
  return canvasTexture(256, (g, n) => {
    const r = seeded(seed);
    g.fillStyle = base; g.fillRect(0, 0, n, n);
    for (let i = 0; i < 70; i++) {
      g.strokeStyle = dark; g.globalAlpha = 0.08 + r() * 0.18; g.lineWidth = 1 + r() * 3;
      const y = r() * n; g.beginPath(); g.moveTo(0, y);
      for (let x = 0; x <= n; x += 16) g.lineTo(x, y + Math.sin(x / 40 + r() * 6) * 3);
      g.stroke();
    }
    g.globalAlpha = 1;
  });
}
function speckle(base, a, b, seed, scale = 1) {
  return canvasTexture(256, (g, n) => {
    const r = seeded(seed);
    g.fillStyle = base; g.fillRect(0, 0, n, n);
    for (let i = 0; i < 9000 * scale; i++) {
      g.fillStyle = r() < 0.5 ? a : b; g.globalAlpha = 0.25 + r() * 0.35;
      g.fillRect(r() * n, r() * n, 1 + r() * 1.5, 1 + r() * 1.5);
    }
    g.globalAlpha = 1;
  });
}
function plaster(base, seed) { return speckle(base, '#ffffff', '#cfc6b2', seed, 0.5); }

function materials() {
  const std = (o) => new THREE.MeshStandardMaterial({ roughness: 0.85, metalness: 0, ...o });
  return {
    carpet: std({ map: speckle('#9ea495', '#7d8577', '#b9bdb0', 3, 1.2) }),
    stage: std({ map: speckle('#a7ae9c', '#899180', '#c4c9b8', 5, 1.2) }),
    wall: std({ map: plaster('#ece3cf', 7) }),
    alcove: std({ map: speckle('#8f9a78', '#7b8665', '#a3ad8c', 9, 0.6) }),
    ceiling: std({ color: '#efe8d8' }),
    pew: std({ map: wood('#8a5a2e', '#3f2510', 11), roughness: 0.55 }),
    pew_end: std({ map: wood('#94632f', '#45290f', 13), roughness: 0.55 }),
    wood: std({ map: wood('#9a6634', '#4a2b12', 17), roughness: 0.5 }),
    trim: std({ map: wood('#6f4421', '#2d1806', 19) }),
    door: std({ map: wood('#a06a36', '#58361a', 23) }),
    piano: std({ color: '#121212', roughness: 0.25, metalness: 0.2 }),
    black: std({ color: '#1c1c1e', roughness: 0.6 }),
    tv: std({ color: '#0b0c10', roughness: 0.15, metalness: 0.4 }),
    window: new THREE.MeshBasicMaterial({ color: '#fbf6ea' }),
    panel: std({ map: speckle('#3b2a1e', '#2a1d14', '#5a4430', 29, 0.5) }),
    cross: std({ color: '#d9d4c4' }),
    solid: std({ color: '#888888' }),
  };
}

// UVs in metres, so a texture tiles once per metre on every face.
function metricUVs(geometry, size) {
  const [sx, sy, sz] = size;
  const faces = [[sz, sy], [sz, sy], [sx, sz], [sx, sz], [sx, sy], [sx, sy]];
  const uv = geometry.attributes.uv;
  for (let f = 0; f < 6; f++) for (let k = 0; k < 4; k++) {
    const i = f * 4 + k;
    uv.setXY(i, uv.getX(i) * faces[f][0], uv.getY(i) * faces[f][1]);
  }
  uv.needsUpdate = true;
}

export class Stage {
  constructor(world) {
    this.world = world;
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color('#d8d2c2');
    this.mats = materials();
    this.loader = new THREE.TextureLoader();
    this.textures = new Map();
    this.people = new Map();
    this.buildVenue();
    this.helpers = new THREE.Group();
    this.scene.add(this.helpers);
  }

  buildVenue() {
    const v = this.world.venue;
    for (const b of v.boxes) {
      const size = [b.max[0] - b.min[0], b.max[1] - b.min[1], b.max[2] - b.min[2]];
      const g = new THREE.BoxGeometry(...size);
      metricUVs(g, size);
      const m = new THREE.Mesh(g, this.mats[b.kind] || this.mats.solid);
      m.position.set((b.min[0] + b.max[0]) / 2, (b.min[1] + b.max[1]) / 2, (b.min[2] + b.max[2]) / 2);
      m.userData.box = b;
      this.scene.add(m);
    }
    // Hymnals on the pew backs: decoration (not occluders), detail like the photos.
    const r = seeded(31);
    const red = new THREE.MeshStandardMaterial({ color: '#9b2b25', roughness: 0.7 });
    const blk = new THREE.MeshStandardMaterial({ color: '#191919', roughness: 0.7 });
    for (const b of v.boxes) {
      if (!b.name.endsWith('-back')) continue;
      const len = b.max[0] - b.min[0];
      for (let k = 0; k < Math.floor(len / 1.3); k++) {
        const x = b.min[0] + 0.5 + k * 1.3 + r() * 0.2;
        [red, blk].forEach((mat, j) => {
          const book = new THREE.Mesh(new THREE.BoxGeometry(0.16, 0.22, 0.05), mat);
          book.position.set(x + j * 0.18, b.max[1] - 0.12, b.max[2] + 0.04);
          this.scene.add(book);
        });
      }
    }
    for (const l of v.lights) {
      let light;
      if (l.type === 'hemisphere') light = new THREE.HemisphereLight(l.sky, l.ground, l.intensity);
      else { light = new THREE.DirectionalLight(l.color, l.intensity); light.position.set(...l.position); }
      this.scene.add(light);
    }
  }

  texture(file) {
    if (!this.textures.has(file)) {
      const t = this.loader.load('/people/' + file);
      t.colorSpace = THREE.SRGBColorSpace;
      this.textures.set(file, t);
    }
    return this.textures.get(file);
  }

  // people: PersonState JSON from the server or a run frame.
  setPeople(people) {
    const seen = new Set();
    for (const p of people) {
      seen.add(p.id);
      let mesh = this.people.get(p.id);
      if (!mesh) {
        const mat = new THREE.MeshBasicMaterial({ transparent: true, alphaTest: 0.5, side: THREE.DoubleSide });
        mesh = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), mat);
        this.people.set(p.id, mesh);
        this.scene.add(mesh);
      }
      const sprite = this.world.sprites[p.sprite];
      if (!sprite) { mesh.visible = false; continue; }
      const crop = p.crop ?? 1;
      if (mesh.userData.sprite !== p.sprite || mesh.userData.crop !== crop) {
        let map = this.texture(sprite.file);
        if (crop < 1) {   // seated: keep the sprite from the top down to the hips
          map = map.clone();
          map.repeat.set(1, crop);
          map.offset.set(0, 1 - crop);
          map.needsUpdate = true;
        }
        mesh.material.map = map;
        mesh.material.needsUpdate = true;
        mesh.userData.sprite = p.sprite;
        mesh.userData.crop = crop;
      }
      const actor = this.world.actors[p.actor] || { height: 1.7 };
      const [w, h, feet] = spriteWorldSize(sprite, actor.height, p.upper_body);
      const base = p.top != null ? p.top - (1 - sprite.top) * h : p.y - feet;
      mesh.scale.set(p.mirrored ? -w : w, h * crop, 1);
      mesh.position.set(p.x, base + h * (1 - crop / 2), p.z);
      mesh.visible = p.visible !== false;
      mesh.userData.state = p;
    }
    for (const [id, mesh] of this.people) if (!seen.has(id)) mesh.visible = false;
  }

  faceCamera(position) {
    for (const mesh of this.people.values()) {
      const dx = position[0] - mesh.position.x, dz = position[2] - mesh.position.z;
      mesh.rotation.set(0, Math.atan2(dx, dz), 0);
    }
  }

  makeRenderer(canvas, width, height) {
    const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: false });
    renderer.setPixelRatio(1);
    renderer.setSize(width, height, false);
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    const camera = new THREE.PerspectiveCamera(50, width / height, 0.05, 120);
    camera.rotation.order = 'YXZ';
    return { renderer, camera, canvas };
  }

  render(target, view, { helpers = false } = {}) {
    const c = target.camera;
    c.position.set(...view.position);
    c.rotation.set(-view.pitch * DEG, -view.yaw * DEG, 0, 'YXZ');
    c.fov = view.vfov ?? vfov(view.hfov);
    c.aspect = ASPECT;
    c.updateProjectionMatrix();
    this.faceCamera(view.position);
    this.helpers.visible = helpers;
    target.renderer.render(this.scene, c);
  }

  renderFree(target, camera) {
    this.faceCamera(camera.position.toArray());
    this.helpers.visible = true;
    target.renderer.render(this.scene, camera);
  }
}

export { THREE };
