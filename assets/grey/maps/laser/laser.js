// Dire Wolf Security - laser SVG export for the grey cell map server.
//
// Turns the server's vector tiles into an SVG sized in millimetres for a laser
// cutter or engraver: one colour per operation (cut, score, engrave), lines
// joined across tile edges, no duplicate strokes, tiny bits dropped.
//
// An ES module with no dependencies. The /laser/ page uses it in the browser;
// test-laser.mjs uses it in Node 18+. Nothing here talks to the internet:
// tiles come from the map server given as `server`.
//
// License: GPL-3.0. Map data: (c) OpenStreetMap contributors (ODbL) or
// OpenHistoricalMap (CC0), depending on the source.

// ------------------------------------------------------------------ colours
// The first colours of LightBurn's layer palette. Each colour is one layer
// (one operation) in LightBurn; Glowforge and most other laser software also
// split a design by colour.
export const PALETTE = [
  { hex: '#000000', name: 'black' },
  { hex: '#0000FF', name: 'blue' },
  { hex: '#FF0000', name: 'red' },
  { hex: '#00E000', name: 'green' },
  { hex: '#D0D000', name: 'yellow' },
  { hex: '#FF8000', name: 'orange' },
  { hex: '#00E0E0', name: 'cyan' },
  { hex: '#FF00FF', name: 'magenta' },
  { hex: '#B4B4B4', name: 'grey' },
];

// ------------------------------------------------------------------ what to draw
// A group is one SVG layer. kind: 'line' (stroked paths), 'outline' (the edges
// of areas, as lines) or 'fill' (filled areas, for raster engraving).
// match(props) picks features from `layer` of the source.
const notTunnel = (p) => p.brunnel !== 'tunnel';
const inList = (list) => (v) => list.includes(v);
const majorRoad = inList(['motorway', 'trunk', 'primary', 'secondary']);
const midRoad = inList(['tertiary', 'minor', 'residential', 'unclassified', 'living_street', 'road']);
const smallRoad = inList(['service', 'track', 'path', 'footway', 'cycleway', 'bridleway', 'steps', 'pedestrian']);

export const SOURCES = {
  modern: {
    label: 'Today (OpenStreetMap)',
    data: 'openmaptiles',
    style: 'positron',
    credit: '© OpenStreetMap contributors',
    groups: [
      { id: 'roads-major', label: 'Main roads', layer: 'transportation', kind: 'line', on: true, color: '#000000', width: 0.6,
        match: (p) => majorRoad(p.class) && notTunnel(p) },
      { id: 'roads-minor', label: 'Streets', layer: 'transportation', kind: 'line', on: true, color: '#0000FF', width: 0.3,
        match: (p) => midRoad(p.class) && notTunnel(p) },
      { id: 'roads-small', label: 'Paths and service roads', layer: 'transportation', kind: 'line', on: false, color: '#B4B4B4', width: 0.15,
        match: (p) => smallRoad(p.class) && notTunnel(p) },
      { id: 'rail', label: 'Railways', layer: 'transportation', kind: 'line', on: true, color: '#FF8000', width: 0.3,
        match: (p) => inList(['rail', 'transit'])(p.class) && notTunnel(p) },
      { id: 'waterways', label: 'Rivers and streams', layer: 'waterway', kind: 'line', on: true, color: '#00E0E0', width: 0.4,
        match: (p) => notTunnel(p) },
      { id: 'water-edge', label: 'Shorelines (lakes, sea)', layer: 'water', kind: 'outline', on: true, color: '#00E0E0', width: 0.3,
        match: () => true },
      { id: 'water-fill', label: 'Water areas (engrave)', layer: 'water', kind: 'fill', on: false, color: '#00E000',
        match: () => true },
      { id: 'parks-fill', label: 'Parks and woods (engrave)', layer: 'park', kind: 'fill', on: false, color: '#D0D000',
        match: () => true },
      { id: 'woods-fill', label: 'Woods and grass (engrave)', layer: 'landcover', kind: 'fill', on: false, color: '#D0D000',
        match: (p) => inList(['wood', 'grass'])(p.class) },
      { id: 'buildings-fill', label: 'Buildings (engrave)', layer: 'building', kind: 'fill', on: false, color: '#FF00FF',
        match: () => true },
    ],
  },
  historical: {
    label: 'Any year (OpenHistoricalMap)',
    data: 'ohm',
    style: 'ohm-historical',
    credit: 'OpenHistoricalMap',
    dated: true,
    groups: [
      { id: 'roads-major', label: 'Main roads', layer: 'transportation', kind: 'line', on: true, color: '#000000', width: 0.6,
        match: (p) => p.kind === 'highway' && majorRoad(p.class) },
      { id: 'roads-minor', label: 'Streets', layer: 'transportation', kind: 'line', on: true, color: '#0000FF', width: 0.3,
        match: (p) => p.kind === 'highway' && !majorRoad(p.class) && !smallRoad(p.class) },
      { id: 'roads-small', label: 'Paths and tracks', layer: 'transportation', kind: 'line', on: false, color: '#B4B4B4', width: 0.15,
        match: (p) => p.kind === 'highway' && smallRoad(p.class) },
      { id: 'rail', label: 'Railways', layer: 'transportation', kind: 'line', on: true, color: '#FF8000', width: 0.3,
        match: (p) => p.kind === 'railway' },
      { id: 'waterways', label: 'Rivers and streams', layer: 'waterway', kind: 'line', on: true, color: '#00E0E0', width: 0.4,
        match: () => true },
      { id: 'water-edge', label: 'Lake shores', layer: 'water', kind: 'outline', on: true, color: '#00E0E0', width: 0.3,
        match: () => true },
      { id: 'historic', label: 'Walls and historic sites', layer: 'historic', kind: 'outline', on: true, color: '#FF00FF', width: 0.4,
        match: () => true },
      { id: 'boundary', label: 'Borders', layer: 'boundary', kind: 'outline', on: false, color: '#B4B4B4', width: 0.3,
        match: () => true },
      { id: 'water-fill', label: 'Water areas (engrave)', layer: 'water', kind: 'fill', on: false, color: '#00E000',
        match: () => true },
      { id: 'green-fill', label: 'Parks, woods, fields (engrave)', layer: 'landuse', kind: 'fill', on: false, color: '#D0D000',
        match: (p) => inList(['wood', 'forest', 'scrub', 'park', 'garden', 'grass', 'meadow', 'common', 'heath', 'grassland',
          'recreation_ground', 'cemetery', 'grave_yard'])(p.class) },
      { id: 'buildings-fill', label: 'Buildings (engrave)', layer: 'building', kind: 'fill', on: false, color: '#FF00FF',
        match: () => true },
    ],
  },
};

// A feature exists in `year` when start_year <= year < end_year (missing = open).
export function existsIn(p, year) {
  const s = p.start_year ?? -Infinity;
  const e = p.end_year ?? Infinity;
  return s <= year && year < e;
}

// ------------------------------------------------------------------ Web Mercator
// "World" coordinates: 0..1 across the whole map, y down (same as the tiles).
export function lonLatToWorld(lon, lat) {
  const s = Math.sin((Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI) / 180);
  return [(lon + 180) / 360, 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)];
}
export function worldToLonLat(x, y) {
  const n = Math.PI - 2 * Math.PI * y;
  return [x * 360 - 180, (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)))];
}
// Ground distance in metres between two lon/lat points (haversine)
export function metres(a, b) {
  const R = 6371008.8, r = Math.PI / 180;
  const dLat = (b[1] - a[1]) * r, dLon = (b[0] - a[0]) * r;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a[1] * r) * Math.cos(b[1] * r) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}

// ------------------------------------------------------------------ vector tile decoding
// Mapbox Vector Tile 2.1 (protobuf), just the parts a map export needs.
class Pbf {
  constructor(buf) { this.buf = buf; this.pos = 0; this.view = new DataView(buf.buffer, buf.byteOffset, buf.byteLength); }
  varint() {
    let r = 0, s = 1, b;
    do { b = this.buf[this.pos++]; r += (b & 0x7f) * s; s *= 128; } while (b & 0x80);
    return r;
  }
  varint64() { // exact, for int64/sint64 values (negative numbers use 10 bytes)
    let r = 0n, s = 0n, b;
    do { b = this.buf[this.pos++]; r |= BigInt(b & 0x7f) << s; s += 7n; } while (b & 0x80);
    return r;
  }
  bytes() { const n = this.varint(), out = this.buf.subarray(this.pos, this.pos + n); this.pos += n; return out; }
  skip(wire) {
    if (wire === 0) this.varint();
    else if (wire === 1) this.pos += 8;
    else if (wire === 2) this.pos += this.varint();
    else if (wire === 5) this.pos += 4;
    else throw new Error('vector tile: unknown wire type ' + wire);
  }
  packed() { const end = this.varint() + this.pos, out = []; while (this.pos < end) out.push(this.varint()); return out; }
  fields(fn) {
    while (this.pos < this.buf.length) {
      const tag = this.varint();
      if (!fn(tag >> 3, tag & 7)) this.skip(tag & 7);
    }
  }
}

const utf8 = new TextDecoder();

function decodeValue(buf) {
  const p = new Pbf(buf);
  let v = null;
  p.fields((f, w) => {
    if (f === 1 && w === 2) v = utf8.decode(p.bytes());
    else if (f === 2 && w === 5) { v = p.view.getFloat32(p.pos, true); p.pos += 4; }
    else if (f === 3 && w === 1) { v = p.view.getFloat64(p.pos, true); p.pos += 8; }
    else if (f === 4 && w === 0) v = Number(BigInt.asIntN(64, p.varint64()));
    else if (f === 5 && w === 0) v = Number(p.varint64());
    else if (f === 6 && w === 0) { const z = p.varint64(); v = Number((z >> 1n) ^ -(z & 1n)); }
    else if (f === 7 && w === 0) v = p.varint() !== 0;
    else return false;
    return true;
  });
  return v;
}

const zigzag = (n) => (n >>> 1) ^ -(n & 1);

// Geometry commands -> list of parts (each a list of [x, y]); polygon rings are closed.
function decodeGeometry(cmds) {
  const parts = [];
  let x = 0, y = 0, part = null;
  for (let i = 0; i < cmds.length;) {
    const c = cmds[i++], id = c & 7, n = c >> 3;
    if (id === 1 || id === 2) {
      for (let k = 0; k < n; k++) {
        x += zigzag(cmds[i++]); y += zigzag(cmds[i++]);
        if (id === 1) { part = []; parts.push(part); }
        part.push([x, y]);
      }
    } else if (id === 7 && part && part.length) {
      part.push([part[0][0], part[0][1]]);
    }
  }
  return parts;
}

// bytes (Uint8Array, not gzipped) -> { layerName: { extent, features: [{ type, props, parts }] } }
// type: 1 point, 2 line, 3 polygon
export function decodeTile(bytes) {
  const tile = {};
  const top = new Pbf(bytes);
  top.fields((f, w) => {
    if (f !== 3 || w !== 2) return false;
    const lp = new Pbf(top.bytes());
    let name = '', extent = 4096;
    const keys = [], values = [], raw = [];
    lp.fields((lf, lw) => {
      if (lf === 1 && lw === 2) name = utf8.decode(lp.bytes());
      else if (lf === 2 && lw === 2) raw.push(lp.bytes());
      else if (lf === 3 && lw === 2) keys.push(utf8.decode(lp.bytes()));
      else if (lf === 4 && lw === 2) values.push(decodeValue(lp.bytes()));
      else if (lf === 5 && lw === 0) extent = lp.varint();
      else return false;
      return true;
    });
    const features = raw.map((fb) => {
      const fp = new Pbf(fb);
      let type = 0, tags = [], geom = [];
      fp.fields((ff, fw) => {
        if (ff === 2 && fw === 2) tags = fp.packed();
        else if (ff === 3 && fw === 0) type = fp.varint();
        else if (ff === 4 && fw === 2) geom = fp.packed();
        else return false;
        return true;
      });
      const props = {};
      for (let i = 0; i + 1 < tags.length; i += 2) props[keys[tags[i]]] = values[tags[i + 1]];
      return { type, props, parts: decodeGeometry(geom) };
    });
    tile[name] = { extent, features };
    return true;
  });
  return tile;
}

async function gunzipIfNeeded(bytes) {
  if (bytes.length < 2 || bytes[0] !== 0x1f || bytes[1] !== 0x8b) return bytes;
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

// ------------------------------------------------------------------ geometry helpers
const lerp = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
const same = (a, b, eps) => Math.abs(a[0] - b[0]) <= eps && Math.abs(a[1] - b[1]) <= eps;

// A convex clip shape: points in order. `inward(i)` gives the edge's inward normal.
export function convexShape(points) {
  let area = 0;
  for (let i = 0; i < points.length; i++) {
    const a = points[i], b = points[(i + 1) % points.length];
    area += a[0] * b[1] - b[0] * a[1];
  }
  const sign = area > 0 ? 1 : -1;
  const edges = points.map((a, i) => {
    const b = points[(i + 1) % points.length];
    // inward normal of edge a->b for a polygon with this orientation
    return { a, n: [-(b[1] - a[1]) * sign, (b[0] - a[0]) * sign] };
  });
  return { points, edges };
}
export const rectShape = (x0, y0, x1, y1) => convexShape([[x0, y0], [x1, y0], [x1, y1], [x0, y1]]);
export function circleShape(cx, cy, r, steps = 256) {
  const pts = [];
  for (let i = 0; i < steps; i++) {
    const t = (i / steps) * 2 * Math.PI;
    pts.push([cx + r * Math.cos(t), cy + r * Math.sin(t)]);
  }
  return convexShape(pts);
}

// Clip a polyline to a convex shape (Cyrus-Beck). Returns the pieces inside.
export function clipLine(pts, shape) {
  const out = [];
  let cur = null;
  for (let i = 0; i + 1 < pts.length; i++) {
    const p0 = pts[i], p1 = pts[i + 1];
    const d = [p1[0] - p0[0], p1[1] - p0[1]];
    let tE = 0, tL = 1, keep = true;
    for (const { a, n } of shape.edges) {
      const num = n[0] * (p0[0] - a[0]) + n[1] * (p0[1] - a[1]);
      const den = n[0] * d[0] + n[1] * d[1];
      if (den === 0) { if (num < 0) { keep = false; break; } continue; }
      const t = -num / den;
      if (den > 0) tE = Math.max(tE, t); else tL = Math.min(tL, t);
      if (tE > tL) { keep = false; break; }
    }
    if (!keep) { cur = null; continue; }
    const q0 = tE === 0 ? p0 : lerp(p0, p1, tE);
    const q1 = tL === 1 ? p1 : lerp(p0, p1, tL);
    if (cur && tE === 0) cur.push(q1);
    else { cur = [q0, q1]; out.push(cur); }
    if (tL !== 1) cur = null;
  }
  return out.filter((l) => l.length > 1);
}

// Clip a closed ring to a convex shape (Sutherland-Hodgman). Returns a ring or null.
export function clipRing(ring, shape) {
  let pts = ring.slice(0, -1);
  for (const { a, n } of shape.edges) {
    if (!pts.length) break;
    const inside = (p) => n[0] * (p[0] - a[0]) + n[1] * (p[1] - a[1]) >= 0;
    const next = [];
    for (let i = 0; i < pts.length; i++) {
      const p = pts[i], q = pts[(i + 1) % pts.length];
      const pi = inside(p), qi = inside(q);
      if (pi) next.push(p);
      if (pi !== qi) {
        const dp = n[0] * (p[0] - a[0]) + n[1] * (p[1] - a[1]);
        const dq = n[0] * (q[0] - a[0]) + n[1] * (q[1] - a[1]);
        next.push(lerp(p, q, dp / (dp - dq)));
      }
    }
    pts = next;
  }
  if (pts.length < 3) return null;
  pts.push(pts[0]);
  return pts;
}

// Join lines whose ends meet (within eps). Tiles cut every long road into
// pieces; joined, the laser draws each road in one pass.
export function joinLines(lines, eps) {
  const cell = (p) => [Math.floor(p[0] / eps), Math.floor(p[1] / eps)];
  const index = new Map();
  const add = (p, ref) => {
    const [cx, cy] = cell(p), k = cx + ',' + cy;
    if (!index.has(k)) index.set(k, []);
    index.get(k).push(ref);
  };
  const lineObjs = lines.map((pts) => ({ pts, used: false }));
  lineObjs.forEach((l) => { add(l.pts[0], { l, start: true }); add(l.pts[l.pts.length - 1], { l, start: false }); });
  const find = (p, self) => {
    const [cx, cy] = cell(p);
    for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) {
      for (const ref of index.get((cx + dx) + ',' + (cy + dy)) || []) {
        if (ref.l.used || ref.l === self) continue;
        const q = ref.start ? ref.l.pts[0] : ref.l.pts[ref.l.pts.length - 1];
        if (same(p, q, eps)) return ref;
      }
    }
    return null;
  };
  const out = [];
  for (const l of lineObjs) {
    if (l.used) continue;
    l.used = true;
    let pts = l.pts.slice();
    for (let dir = 0; dir < 2; dir++) { // grow the end, then the start
      for (;;) {
        const end = pts[pts.length - 1];
        if (pts.length > 2 && same(end, pts[0], eps)) break; // closed ring
        const ref = find(end, null);
        if (!ref) break;
        ref.l.used = true;
        const more = ref.start ? ref.l.pts : ref.l.pts.slice().reverse();
        pts = pts.concat(more.slice(1));
      }
      pts.reverse();
    }
    if (pts.length > 2 && same(pts[0], pts[pts.length - 1], eps)) pts[pts.length - 1] = pts[0];
    out.push(pts);
  }
  return out;
}

// Douglas-Peucker simplification with tolerance `tol` (same units as the points)
export function simplify(pts, tol) {
  if (pts.length < 3 || tol <= 0) return pts;
  const keep = new Uint8Array(pts.length);
  keep[0] = keep[pts.length - 1] = 1;
  const stack = [[0, pts.length - 1]];
  const t2 = tol * tol;
  while (stack.length) {
    const [i, j] = stack.pop();
    const a = pts[i], b = pts[j];
    const dx = b[0] - a[0], dy = b[1] - a[1], len2 = dx * dx + dy * dy;
    let worst = -1, wd = t2;
    for (let k = i + 1; k < j; k++) {
      const p = pts[k];
      let d2;
      if (len2 === 0) d2 = (p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2;
      else {
        const t = Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len2));
        d2 = (p[0] - a[0] - t * dx) ** 2 + (p[1] - a[1] - t * dy) ** 2;
      }
      if (d2 > wd) { wd = d2; worst = k; }
    }
    if (worst > 0) { keep[worst] = 1; stack.push([i, worst], [worst, j]); }
  }
  return pts.filter((_, k) => keep[k]);
}

export function lineLength(pts) {
  let s = 0;
  for (let i = 1; i < pts.length; i++) s += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
  return s;
}

// ------------------------------------------------------------------ layout
// The paper: width x height mm. A title band (optional, rectangles only) at
// the bottom; the map fills the rest, or a circle in it.
export function layout(o) {
  const W = o.widthMm, H = o.heightMm, m = o.marginMm || 0;
  const band = o.shape === 'rect' && o.title ? (o.bandMm || 0) : 0;
  const box = { x: m, y: m, w: W - 2 * m, h: H - 2 * m - band };
  let shape, mapBox;
  if (o.shape === 'circle') {
    const d = Math.min(box.w, box.h);
    mapBox = { x: box.x + (box.w - d) / 2, y: box.y + (box.h - d) / 2, w: d, h: d };
    shape = circleShape(mapBox.x + d / 2, mapBox.y + d / 2, d / 2);
  } else {
    mapBox = box;
    shape = rectShape(box.x, box.y, box.x + box.w, box.y + box.h);
  }
  return { W, H, band, mapBox, shape };
}

// ------------------------------------------------------------------ export
// opts: {
//   server: 'http://172.16.11.60' (or '' for the same server as the page)
//   source: 'modern' | 'historical'      year: 1850 (historical only)
//   center: [lon, lat]   metresAcross: ground distance across the map area
//      or   bounds: [west, south, east, north]
//   widthMm, heightMm, marginMm, shape: 'rect' | 'circle'
//   groups: { id: { on, color, width } }   (defaults from SOURCES)
//   border: true (cut line around the paper)   mapBorder: true (score line around the map)
//   title, subtitle, coords, bandMm (title band), credit: true
//   simplifyMm: 0.05, minLengthMm: 0.5, joinMm: 0.05, maxTiles: 900
//   onProgress(done, total)
// }
// Returns { svg, stats }
export async function exportSvg(opts) {
  const src = SOURCES[opts.source || 'modern'];
  if (!src) throw new Error('unknown source ' + opts.source);
  const server = (opts.server || '').replace(/\/$/, '');
  const fetchFn = opts.fetch || fetch;
  const L = layout(opts);
  const simplifyMm = opts.simplifyMm ?? 0.05;
  const minLen = opts.minLengthMm ?? 0.5;
  const joinMm = opts.joinMm ?? 0.05;

  // Which groups, with the caller's colour and width choices
  const groups = src.groups.map((g) => ({ ...g, ...(opts.groups && opts.groups[g.id]) })).filter((g) => g.on);

  // The map area in world coordinates (0..1), same aspect ratio as mapBox
  let wx0, wy0, wx1, wy1;
  if (opts.bounds) {
    [wx0, wy1] = lonLatToWorld(opts.bounds[0], opts.bounds[1]);
    [wx1, wy0] = lonLatToWorld(opts.bounds[2], opts.bounds[3]);
  } else {
    const [cx, cy] = lonLatToWorld(opts.center[0], opts.center[1]);
    const lat = opts.center[1] * Math.PI / 180;
    const worldW = (opts.metresAcross / (40075016.686 * Math.cos(lat))); // fraction of the world
    const worldH = worldW * (L.mapBox.h / L.mapBox.w);
    wx0 = cx - worldW / 2; wx1 = cx + worldW / 2; wy0 = cy - worldH / 2; wy1 = cy + worldH / 2;
  }
  // Keep the mapBox aspect ratio: fit the shorter way
  const scale = Math.min(L.mapBox.w / (wx1 - wx0), L.mapBox.h / (wy1 - wy0)); // mm per world unit
  const midX = (wx0 + wx1) / 2, midY = (wy0 + wy1) / 2;
  wx0 = midX - L.mapBox.w / scale / 2; wx1 = midX + L.mapBox.w / scale / 2;
  wy0 = midY - L.mapBox.h / scale / 2; wy1 = midY + L.mapBox.h / scale / 2;
  const toMm = (wx, wy) => [L.mapBox.x + (wx - wx0) * scale, L.mapBox.y + (wy - wy0) * scale];

  // Tile zoom: the most detail the server has, unless that is too many tiles
  let maxzoom = 14;
  try {
    const tj = await (await fetchFn(`${server}/data/${src.data}.json`)).json();
    if (Number.isFinite(tj.maxzoom)) maxzoom = tj.maxzoom;
  } catch (e) {
    throw new Error(`The map server has no '${src.data}' data (${server}/data/${src.data}.json). ` +
      (src.data === 'ohm' ? 'Build it with: sudo bash install.sh --step ohm --go' : String(e)));
  }
  const maxTiles = opts.maxTiles || 900;
  let z = maxzoom, tx0, ty0, tx1, ty1;
  for (; z >= 0; z--) {
    const n = 2 ** z;
    tx0 = Math.floor(wx0 * n); tx1 = Math.floor(wx1 * n); ty0 = Math.max(0, Math.floor(wy0 * n)); ty1 = Math.min(n - 1, Math.floor(wy1 * n));
    if ((tx1 - tx0 + 1) * (ty1 - ty0 + 1) <= maxTiles) break;
  }
  const n = 2 ** z;
  const tiles = [];
  for (let ty = ty0; ty <= ty1; ty++) for (let tx = tx0; tx <= tx1; tx++) tiles.push([tx, ty]);

  // Collect pieces in mm, per group
  const lines = Object.fromEntries(groups.map((g) => [g.id, []]));
  const fills = Object.fromEntries(groups.map((g) => [g.id, []]));
  const layersWanted = new Set(groups.map((g) => g.layer));
  let done = 0;
  const work = tiles.slice();
  const fetchOne = async ([tx, ty]) => {
    const x = ((tx % n) + n) % n; // wrap across the date line
    const res = await fetchFn(`${server}/data/${src.data}/${z}/${x}/${ty}.pbf`);
    if (res.status === 204 || res.status === 404) return;
    if (!res.ok) throw new Error(`tile ${z}/${x}/${ty}: HTTP ${res.status}`);
    const tile = decodeTile(await gunzipIfNeeded(new Uint8Array(await res.arrayBuffer())));
    for (const layerName of layersWanted) {
      const layer = tile[layerName];
      if (!layer) continue;
      const E = layer.extent;
      const own = rectShape(0, 0, E, E); // drop the tile's buffer: no strokes twice
      const mm = (p) => toMm((tx + p[0] / E) / n, (ty + p[1] / E) / n);
      for (const f of layer.features) {
        if (f.type === 1) continue;
        if (src.dated && !existsIn(f.props, opts.year)) continue;
        for (const g of groups) {
          if (g.layer !== layerName || !g.match(f.props)) continue;
          if (g.kind === 'fill') {
            if (f.type !== 3) continue;
            const rings = [];
            for (const ring of f.parts) {
              const r1 = clipRing(ring, own);
              if (!r1) continue;
              const r2 = clipRing(r1.map(mm), L.shape);
              if (r2) rings.push(r2);
            }
            if (rings.length) fills[g.id].push(rings);
          } else {
            if (g.kind === 'line' && f.type !== 2) continue;
            for (const part of f.parts) {
              for (const piece of clipLine(part, own)) {
                for (const p2 of clipLine(piece.map(mm), L.shape)) lines[g.id].push(p2);
              }
            }
          }
        }
      }
    }
  };
  const workers = Array.from({ length: Math.min(8, work.length) }, async () => {
    while (work.length) {
      await fetchOne(work.shift());
      done++;
      if (opts.onProgress) opts.onProgress(done, tiles.length);
    }
  });
  await Promise.all(workers);

  // Join, simplify, drop tiny bits
  const stats = { zoom: z, tiles: tiles.length, groups: {}, scale: 0 };
  const finalLines = {};
  for (const g of groups) {
    if (g.kind === 'fill') {
      stats.groups[g.id] = { label: g.label, color: g.color, kind: g.kind, areas: fills[g.id].length };
      continue;
    }
    const joined = joinLines(lines[g.id], joinMm).map((l) => simplify(l, simplifyMm)).filter((l) => lineLength(l) >= minLen);
    finalLines[g.id] = joined;
    stats.groups[g.id] = { label: g.label, color: g.color, kind: g.kind, paths: joined.length,
      lengthMm: Math.round(joined.reduce((s, l) => s + lineLength(l), 0)) };
  }
  // Scale: ground metres across the map area at its middle
  const [lonA, latM] = worldToLonLat(wx0, midY), [lonB] = worldToLonLat(wx1, midY);
  const across = metres([lonA, latM], [lonB, latM]);
  stats.metresAcross = Math.round(across);
  stats.scale = Math.round((across * 1000) / L.mapBox.w);
  stats.center = worldToLonLat(midX, midY);
  stats.bounds = [...worldToLonLat(wx0, wy1), ...worldToLonLat(wx1, wy0)];

  const svg = buildSvg({ opts, src, L, groups, finalLines, fills, stats });
  return { svg, stats };
}

// ------------------------------------------------------------------ SVG
const num = (v) => {
  const s = v.toFixed(2);
  return s.indexOf('.') < 0 ? s : s.replace(/\.?0+$/, '');
};
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const pathD = (pts, close) => 'M' + pts.map((p) => num(p[0]) + ' ' + num(p[1])).join('L') + (close ? 'Z' : '');

export function formatCoords(lon, lat) {
  return `${Math.abs(lat).toFixed(5)}° ${lat >= 0 ? 'N' : 'S'}, ${Math.abs(lon).toFixed(5)}° ${lon >= 0 ? 'E' : 'W'}`;
}
export function yearWords(y) { return y <= 0 ? (1 - y) + ' BC' : (y < 1000 ? 'AD ' + y : String(y)); }

function buildSvg({ opts, src, L, groups, finalLines, fills, stats }) {
  const out = [];
  const layer = (id, label, attrs) =>
    `<g id="${id}" inkscape:groupmode="layer" inkscape:label="${esc(label)}" ${attrs}>`;
  out.push('<?xml version="1.0" encoding="UTF-8"?>');
  out.push(`<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" ` +
    `width="${num(L.W)}mm" height="${num(L.H)}mm" viewBox="0 0 ${num(L.W)} ${num(L.H)}">`);
  const when = src.dated ? `, year ${yearWords(opts.year)}` : '';
  out.push(`<!-- Made by the Dire Wolf map server laser export. Units: mm. Centre ${stats.center[1].toFixed(5)}, ${stats.center[0].toFixed(5)}` +
    `${when}. Scale about 1:${stats.scale}. Data: ${esc(src.credit)}. Each colour is one laser layer. -->`);
  const fillGroups = groups.filter((g) => g.kind === 'fill');
  const lineGroups = groups.filter((g) => g.kind !== 'fill');
  // Fills first (engraved under the lines)
  for (const g of fillGroups) {
    out.push(layer(g.id, g.label, `fill="${g.color}" stroke="none" fill-rule="evenodd"`));
    for (const rings of fills[g.id]) out.push(`<path d="${rings.map((r) => pathD(r.slice(0, -1), true)).join('')}"/>`);
    out.push('</g>');
  }
  for (const g of lineGroups) {
    out.push(layer(g.id, g.label, `fill="none" stroke="${g.color}" stroke-width="${num(g.width ?? 0.2)}" stroke-linecap="round" stroke-linejoin="round"`));
    const ls = finalLines[g.id];
    for (let i = 0; i < ls.length; i += 200) { // a few big paths, not thousands of small ones
      out.push(`<path d="${ls.slice(i, i + 200).map((l) => pathD(l, false)).join('')}"/>`);
    }
    out.push('</g>');
  }
  // Map border (score) and paper edge (cut)
  const mb = L.mapBox;
  if (opts.mapBorder !== false) {
    out.push(layer('map-border', 'Map border', `fill="none" stroke="${opts.mapBorderColor || '#000000'}" stroke-width="0.3"`));
    out.push(opts.shape === 'circle'
      ? `<circle cx="${num(mb.x + mb.w / 2)}" cy="${num(mb.y + mb.h / 2)}" r="${num(mb.w / 2)}"/>`
      : `<rect x="${num(mb.x)}" y="${num(mb.y)}" width="${num(mb.w)}" height="${num(mb.h)}"/>`);
    out.push('</g>');
  }
  // Title band text. Laser software differs in how it reads SVG text: convert
  // it to paths in Inkscape (Path > Object to Path) if yours does not show it.
  const textLines = [];
  if (L.band > 0) {
    const cx = L.W / 2, top = mb.y + mb.h, b = L.band;
    if (opts.title) textLines.push(`<text x="${num(cx)}" y="${num(top + b * 0.45)}" font-size="${num(b * 0.3)}" font-weight="bold" letter-spacing="${num(b * 0.02)}">${esc(opts.title)}</text>`);
    if (opts.subtitle) textLines.push(`<text x="${num(cx)}" y="${num(top + b * 0.65)}" font-size="${num(b * 0.14)}" font-style="italic">${esc(opts.subtitle)}</text>`);
    if (opts.coords) textLines.push(`<text x="${num(cx)}" y="${num(top + b * 0.82)}" font-size="${num(b * 0.09)}">${esc(formatCoords(stats.center[0], stats.center[1]))}</text>`);
  }
  if (opts.credit !== false) {
    const fs = Math.max(1.6, Math.min(3, L.W / 120));
    // In the title band; or bottom-right inside the map; or, on a round map,
    // centred just inside the bottom of the circle (so a round cut keeps it).
    let x, y, anchor;
    if (L.band > 0) { x = L.W / 2; y = L.H - (opts.marginMm || 0) - fs * 0.6; anchor = 'middle'; }
    else if (opts.shape === 'circle') { x = mb.x + mb.w / 2; y = mb.y + mb.h - fs * 1.2; anchor = 'middle'; }
    else { x = mb.x + mb.w - fs; y = mb.y + mb.h - fs * 0.6; anchor = 'end'; }
    textLines.push(`<text x="${num(x)}" y="${num(y)}" font-size="${num(fs)}" text-anchor="${anchor}">${esc('Map data ' + src.credit)}</text>`);
  }
  if (textLines.length) {
    out.push(layer('text', 'Text', `fill="${opts.textColor || '#000000'}" stroke="none" text-anchor="middle" font-family="Georgia, 'Times New Roman', serif"`));
    out.push(...textLines);
    out.push('</g>');
  }
  if (opts.border !== false) {
    out.push(layer('cut', 'Cut line (paper edge)', `fill="none" stroke="${opts.cutColor || '#FF0000'}" stroke-width="0.1"`));
    out.push(opts.shape === 'circle' && L.band === 0 && opts.circleCut
      ? `<circle cx="${num(mb.x + mb.w / 2)}" cy="${num(mb.y + mb.h / 2)}" r="${num(mb.w / 2 + (opts.marginMm || 0))}"/>`
      : `<rect x="0" y="0" width="${num(L.W)}" height="${num(L.H)}"/>`);
    out.push('</g>');
  }
  out.push('</svg>');
  return out.join('\n');
}
