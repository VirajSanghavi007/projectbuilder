// Pure maths for the viewer (no three.js, so Node tests can import it).
//
// Frames: the drawing is Z-up in mm; the glb is Y-up in metres with (x, y, z)drawing -> (x, z, -y)scene
// (projectbuilder/export3d.py). Sun azimuth is degrees from true north, clockwise. north_deg is the angle from
// drawing up (+y) to true north, clockwise, the same convention as bipv/surfaces.tilt_azimuth.

const RAD = Math.PI / 180;

// Unit vector from the model towards the sun, in scene coordinates.
export function sunDirection(az, el, northDeg = 0) {
  const a = (az - northDeg) * RAD;   // angle in the drawing, clockwise from drawing up
  const c = Math.cos(el * RAD);
  const dx = Math.sin(a) * c, dy = Math.cos(a) * c, dz = Math.sin(el * RAD);
  return [clean(dx), clean(dz), clean(-dy)];
}

function clean(v) {
  return Math.abs(v) < 1e-12 ? 0 : v;
}

// Points of a sun path (only above the horizon) on a dome of the given radius.
export function domePoints(points, radius, northDeg = 0) {
  return points.filter((p) => p.el >= 0).map((p) => sunDirection(p.az, p.el, northDeg).map((v) => v * radius));
}

// Blue (low) -> yellow (high) colour ramp, clamped; a flat range gives the high end.
const LOW = [0.19, 0.31, 0.74], MID = [0.36, 0.75, 0.45], HIGH = [0.96, 0.82, 0.16];
export function ramp(value, min, max) {
  if (!(max > min)) return HIGH.slice();
  const t = Math.min(1, Math.max(0, (value - min) / (max - min)));
  const [a, b, u] = t < 0.5 ? [LOW, MID, t * 2] : [MID, HIGH, (t - 0.5) * 2];
  if (t === 0) return LOW.slice();
  if (t === 1) return HIGH.slice();
  return a.map((v, i) => Math.round((v + (b[i] - v) * u) * 1000) / 1000);
}

function hourOf(t) {
  const m = /T(\d\d):(\d\d)/.exec(t);
  return m ? Number(m[1]) + Number(m[2]) / 60 : NaN;
}

// Sun position at a local hour (decimal) on one day's path, interpolated; null when the sun is down.
export function sunAt(day, hour) {
  for (let i = 0; i + 1 < day.length; i++) {
    const h0 = hourOf(day[i].t), h1 = hourOf(day[i + 1].t);
    if (hour >= h0 && hour <= h1 && h1 > h0) {
      const u = (hour - h0) / (h1 - h0);
      let d = day[i + 1].az - day[i].az;
      if (d > 180) d -= 360;
      if (d < -180) d += 360;
      const az = (((day[i].az + d * u) % 360) + 360) % 360;
      return { az: round(az), el: round(day[i].el + (day[i + 1].el - day[i].el) * u) };
    }
  }
  return null;
}

function round(v) {
  return Math.round(v * 1000) / 1000;
}

// kWh per kWp for each panel id, from the step 4 rows of its surface and kind (mean if several rows).
export function yieldByPanel(panels, rows) {
  const sums = {};
  for (const r of rows) {
    const k = `${r.surface}|${r.kind}`;
    sums[k] = sums[k] || [0, 0];
    sums[k][0] += r.kwh_per_kwp;
    sums[k][1] += 1;
  }
  const values = {};
  for (const p of panels) {
    const s = sums[`${p.surface}|${p.kind}`];
    if (s) values[p.id] = s[0] / s[1];
  }
  const v = Object.values(values);
  return { values, min: v.length ? Math.min(...v) : 0, max: v.length ? Math.max(...v) : 0 };
}

// Column chart geometry: columns at most 24 px wide from one baseline, at least a 2 px gap between them.
export function barLayout(values, width, height, left = 44, top = 12, bottom = 18) {
  const max = Math.max(0, ...values);
  const plotH = height - top - bottom, base = top + plotH;
  const band = (width - left - 4) / Math.max(values.length, 1);
  const w = Math.max(2, Math.min(24, band - 2));
  const bars = values.map((v, i) => {
    const h = max > 0 ? (Math.max(0, v) / max) * plotH : 0;
    return { x: left + i * band + (band - w) / 2, y: base - h, w, h, v };
  });
  return { bars, max, plotH, base, left, top };
}

// The step after this one (the last step stays itself): the gate moves there after Approve.
export function nextStep(steps, step) {
  const i = steps.indexOf(step);
  return i >= 0 && i + 1 < steps.length ? steps[i + 1] : step;
}

// A file URL tagged with the run that made it, so a re-run or fix loads the new file, not the cached one.
export function versioned(url, stamp) {
  if (!stamp) return url;
  return `${url}${url.includes("?") ? "&" : "?"}v=${encodeURIComponent(stamp)}`;
}

// N, E, S and W on the dome's horizon ring (true directions, turned by north_deg like the sun).
export function compassPoints(radius, northDeg = 0) {
  return [["N", 0], ["E", 90], ["S", 180], ["W", 270]].map(([label, az]) =>
    ({ label, pos: sunDirection(az, 0, northDeg).map((v) => v * radius) }));
}

// Camera distance from the model centre: close for the model alone; with the sun path, far enough that the
// dome (a sphere of radius 1.5 x size) fits the narrower field of view (fovDeg is the vertical angle, aspect
// is width / height), with 10 % to spare.
export function cameraDistance(size, withDome, aspect = 1, fovDeg = 45) {
  if (!withDome) return size * 1.4;
  const halfV = (fovDeg * RAD) / 2;
  const halfH = Math.atan(Math.tan(halfV) * aspect);
  return (size * 1.5 * 1.1) / Math.sin(Math.min(halfV, halfH));
}

// Seconds as the activity feed says them: "8 s", "1 min 12 s". Negative (clock skew) counts as 0.
export function elapsed(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`;
}

// What the project has cost so far: never "$0.00" once money is spent.
export function money(usd) {
  if (!usd) return "$0.00";
  return usd < 0.01 ? "under $0.01" : `$${usd.toFixed(2)}`;
}

// The project named in a link like "#project=yugee-run%202", or null.
export function projectFromHash(hash) {
  const m = /^#project=(.+)$/.exec(hash || "");
  if (!m) return null;
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return null;
  }
}
