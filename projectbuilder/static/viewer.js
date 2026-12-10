// The 3D viewer: the step's glb, panels coloured by kind or by yield, the sun path dome and a sun light
// with shadows for a chosen day and time.
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { cameraDistance, compassPoints, domePoints, ramp, sunAt, sunDirection, yieldByPanel } from "./sunmath.js";

// Same colours as projectbuilder/export3d.py PANEL_COLORS (sRGB 0-255).
export const KIND_COLORS = {
  roof_tiles: [30, 45, 90], spandrel: [60, 40, 110], facade: [40, 70, 120], railing: [70, 110, 140],
  floor: [50, 60, 70], fins: [120, 60, 40], louvers: [140, 90, 30],
};

export class Viewer {
  constructor(container, legend) {
    this.container = container;
    this.legend = legend;
    this.renderer = new THREE.WebGLRenderer({ antialias: true });
    this.renderer.setPixelRatio(window.devicePixelRatio);
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    container.appendChild(this.renderer.domElement);
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0xe9ede6);
    this.camera = new THREE.PerspectiveCamera(45, 1, 0.1, 5000);
    this.camera.position.set(30, 25, 30);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8f99, 0.9));
    this.sun = new THREE.DirectionalLight(0xffffff, 2.2);
    this.sun.castShadow = true;
    this.sun.shadow.mapSize.set(2048, 2048);
    this.scene.add(this.sun, this.sun.target);
    // A small sun on the dome for the chosen day and time.
    this.sunMarker = new THREE.Mesh(new THREE.SphereGeometry(1, 16, 12), new THREE.MeshBasicMaterial({ color: 0xffb000 }));
    this.sunMarker.visible = false;
    this.scene.add(this.sunMarker);
    this.framedDome = false;
    this.showDome = true;
    this.dark = false;
    this.ground = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.ShadowMaterial({ opacity: 0.25 }));
    this.ground.rotation.x = -Math.PI / 2;
    this.ground.receiveShadow = true;
    this.scene.add(this.ground);
    this.model = null;
    this.dome = null;
    this.size = 20;
    this.center = new THREE.Vector3();
    this.panels = new Map();       // panel id -> mesh
    this.original = new Map();     // mesh -> material
    this.mode = "kind";
    this.yields = null;
    this.sunpath = null;
    this.northDeg = 0;
    this.url = null;
    this.panelRows = [];
    new ResizeObserver(() => this.resize()).observe(container);
    this.resize();
    this.renderer.setAnimationLoop(() => {
      this.controls.update();
      this.renderer.render(this.scene, this.camera);
    });
  }

  resize() {
    const w = this.container.clientWidth || 1, h = this.container.clientHeight || 1;
    this.renderer.setSize(w, h);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  clear() {
    if (this.model) this.scene.remove(this.model);
    this.model = null;
    this.url = null;
    this.panels.clear();
    this.original.clear();
    this.drawLegend();
  }

  async load(url) {
    if (url === this.url) return;
    const gltf = await new GLTFLoader().loadAsync(url);
    this.clear();
    this.url = url;
    this.model = gltf.scene;
    this.model.traverse((o) => {
      if (!o.isMesh) return;
      o.castShadow = true;
      o.receiveShadow = true;
      // The glb has no normals (POSITION and COLOR_0 only): shade each face from its own plane.
      o.material = o.material.clone();
      o.material.flatShading = true;
      o.material.needsUpdate = true;
      if (o.name.startsWith("panel_")) {
        this.panels.set(o.name.slice(6), o);
        this.original.set(o, o.material);
      }
    });
    this.scene.add(this.model);
    const box = new THREE.Box3().setFromObject(this.model);
    box.getCenter(this.center);
    this.size = Math.max(box.getSize(new THREE.Vector3()).length(), 1);
    this.ground.scale.set(this.size * 4, this.size * 4, 1);
    this.ground.position.set(this.center.x, box.min.y - 0.01, this.center.z);
    this.controls.target.copy(this.center);
    this.framedDome = false;
    this.frame(false);
    const cam = this.sun.shadow.camera;
    cam.left = cam.bottom = -this.size;
    cam.right = cam.top = this.size;
    cam.far = this.size * 6;
    cam.updateProjectionMatrix();
    this.drawDome();
    this.setPanels(this.panelRows);
    this.applyColors();
    this.placeSun();
  }

  setColorMode(mode) {
    this.mode = mode;
    this.applyColors();
  }

  // panels: bipv/panels.json rows (id, kind, surface); gives each panel mesh its kind for the legend.
  setPanels(panels) {
    this.panelRows = panels || [];
    for (const p of this.panelRows) {
      const mesh = this.panels.get(p.id);
      if (mesh) mesh.userData.kind = p.kind;
    }
    this.drawLegend();
  }

  setYields(panels, rows, perPanel = null) {
    this.yields = panels && rows ? yieldByPanel(panels, rows, perPanel) : null;
    this.applyColors();
  }

  applyColors() {
    for (const [id, mesh] of this.panels) {
      const v = this.yields && this.yields.values[id];
      if (this.mode === "yield" && v !== undefined) {
        const [r, g, b] = ramp(v, this.yields.min, this.yields.max);
        mesh.material = new THREE.MeshStandardMaterial({ color: new THREE.Color(r, g, b), flatShading: true });
      } else {
        mesh.material = this.original.get(mesh);
      }
    }
    this.drawLegend();
  }

  drawLegend() {
    if (!this.legend) return;
    if (!this.panels.size) {
      this.legend.innerHTML = "";
      return;
    }
    if (this.mode === "yield" && this.yields && Object.keys(this.yields.values).length) {
      const f = (v) => Math.round(v);
      this.legend.innerHTML = `<div>kWh per kWp per year</div><div class="bar"></div>` +
        `<div>${f(this.yields.min)} &nbsp;to&nbsp; ${f(this.yields.max)}</div>`;
      return;
    }
    const kinds = new Set();
    for (const mesh of this.panels.values()) if (mesh.userData.kind) kinds.add(mesh.userData.kind);
    this.legend.innerHTML = [...kinds].filter((k) => KIND_COLORS[k]).map((k) =>
      `<div><span class="sw" style="background: rgb(${KIND_COLORS[k].join(",")})"></span>${k.replace("_", " ")}</div>`)
      .join("") || "<div>panels</div>";
  }

  // Camera on the usual diagonal, at a distance that shows the model, or the whole dome when there is one.
  frame(withDome) {
    const dir = new THREE.Vector3(1.3, 1.1, 1.5).normalize();
    const dist = cameraDistance(this.size, withDome, this.camera.aspect, this.camera.fov);
    this.camera.position.copy(this.center).add(dir.multiplyScalar(dist));
    this.camera.far = Math.max(5000, dist * 4);
    this.camera.updateProjectionMatrix();
  }

  setSunPath(sunpath, northDeg = 0) {
    this.sunpath = sunpath;
    this.northDeg = northDeg || 0;
    this.drawDome();
    if (sunpath && this.model && !this.framedDome) {   // once per model, so the reviewer's own orbit is kept
      this.frame(true);
      this.framedDome = true;
    }
    this.placeSun();
  }

  label(text, pos, size) {
    const c = document.createElement("canvas");
    c.width = c.height = 64;
    const g = c.getContext("2d");
    g.font = "bold 44px sans-serif";
    g.textAlign = "center";
    g.textBaseline = "middle";
    g.fillStyle = text === "N" ? "#e0614f" : this.dark ? "#d5dcd8" : "#374151";
    g.fillText(text, 32, 34);
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(c), depthTest: false }));
    s.position.copy(pos);
    s.scale.set(size, size, 1);
    return s;
  }

  drawDome() {
    if (this.dome) this.scene.remove(this.dome);
    this.dome = null;
    if (!this.sunpath) return;
    const r = this.size * 1.5;
    this.dome = new THREE.Group();
    const add = (points, color) => {
      const pts = domePoints(points, r, this.northDeg).map((p) => new THREE.Vector3(...p).add(this.center));
      if (pts.length > 1) {
        this.dome.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts),
          new THREE.LineBasicMaterial({ color })));
      }
    };
    for (const day of Object.values(this.sunpath.days)) add(day, 0xd08a00);
    for (const hour of Object.values(this.sunpath.hours)) add(hour, 0x9aa3ad);
    const ring = [];
    for (let a = 0; a <= 360; a += 5) ring.push({ az: a, el: 0 });
    add(ring, 0x6b7280);
    for (const p of compassPoints(r * 1.08, this.northDeg)) {
      this.dome.add(this.label(p.label, new THREE.Vector3(...p.pos).add(this.center), r * 0.12));
    }
    this.dome.visible = this.showDome;
    this.scene.add(this.dome);
  }

  // Dark mode: a dark backdrop and light compass letters.
  setTheme(dark) {
    this.dark = dark;
    this.scene.background = new THREE.Color(dark ? 0x1b211e : 0xe9ede6);
    this.drawDome();
  }

  // The dome and the sun marker can be hidden; the sun light and its shadows stay.
  setShowDome(on) {
    this.showDome = on;
    if (this.dome) this.dome.visible = on;
    this.placeSun();
  }

  // Light from the sun's position for that day and decimal hour; a high default sun when unknown.
  setSunTime(dayName, hour) {
    this.day = dayName;
    this.hour = hour;
    this.placeSun();
  }

  placeSun() {
    let pos = { az: 180, el: 55 };
    let up = true;
    if (this.sunpath && this.day && this.sunpath.days[this.day]) {
      const p = sunAt(this.sunpath.days[this.day], this.hour);
      if (p) pos = p;
      else up = false;
    }
    const d = sunDirection(pos.az, pos.el, this.northDeg);
    this.sun.visible = up;
    this.sun.position.copy(this.center).add(new THREE.Vector3(...d).multiplyScalar(this.size * 2));
    const shown = !!(this.sunpath && this.day && this.sunpath.days[this.day]);
    this.sunMarker.visible = up && shown && this.showDome;
    this.sunMarker.position.copy(this.center).add(new THREE.Vector3(...d).multiplyScalar(this.size * 1.5));
    this.sunMarker.scale.setScalar(this.size * 0.03);
    this.sun.target.position.copy(this.center);
  }
}
