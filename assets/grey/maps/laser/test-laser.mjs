// Dire Wolf Security - test the laser export against a running map server.
//
//   node test-laser.mjs [server] [lon] [lat]
//   node test-laser.mjs http://127.0.0.1 7.4246 43.7384      (the Monaco test build)
//
// Builds a few SVGs from the server's real tiles, checks them, and writes them
// to the current folder so you can open them. Exit code 0 = all good.
// install.sh --check runs it with the test point from maps.conf.
// License: GPL-3.0
import { writeFileSync } from 'node:fs';
import * as L from './laser.js';

const server = process.argv[2] || 'http://127.0.0.1';
const lon = Number(process.argv[3] ?? 7.4246), lat = Number(process.argv[4] ?? 43.7384);
let failed = 0;
const ok = (cond, msg) => { console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${msg}`); if (!cond) failed++; };

// ---- unit checks: no server needed
console.log('Geometry');
{
  const sq = L.rectShape(0, 0, 10, 10);
  const pieces = L.clipLine([[-5, 5], [5, 5], [5, 15], [8, 5], [15, 5]], sq);
  ok(pieces.length === 2 && pieces[0].length === 3 && pieces[0][0][0] === 0, 'line clipped to a square in 2 pieces');
  const ring = L.clipRing([[-5, -5], [5, -5], [5, 5], [-5, 5], [-5, -5]], sq);
  ok(ring && Math.abs(Math.min(...ring.map((p) => p[0]))) < 1e-9, 'ring clipped to a square');
  const circ = L.circleShape(0, 0, 10);
  const c = L.clipLine([[-20, 0], [20, 0]], circ);
  ok(c.length === 1 && Math.abs(c[0][0][0] + 10) < 0.01 && Math.abs(c[0][1][0] - 10) < 0.01, 'line clipped to a circle');
  const j = L.joinLines([[[0, 0], [1, 0]], [[2, 0], [1, 0]], [[2, 0], [3, 1]], [[9, 9], [10, 10]]], 0.01);
  ok(j.length === 2 && j.some((l) => l.length === 4), 'pieces that meet are joined, others left alone');
  const s = L.simplify([[0, 0], [1, 0.01], [2, 0], [3, 5]], 0.1);
  ok(s.length === 3, 'simplify drops a point within tolerance');
  ok(L.existsIn({ start_year: 1834, end_year: 1901 }, 1850) && !L.existsIn({ start_year: 1834, end_year: 1901 }, 1901)
    && L.existsIn({}, -500) && L.existsIn({ start_year: -460 }, -430), 'year test (start <= year < end, open ends, BC)');
}

// ---- against the server
async function run(name, opts) {
  console.log(`\n${name}`);
  let res;
  try {
    res = await L.exportSvg({ server, center: [lon, lat], ...opts });
  } catch (e) {
    ok(false, 'export failed: ' + e.message);
    return null;
  }
  const { svg, stats } = res;
  const file = `laser-test-${name}.svg`;
  writeFileSync(file, svg);
  ok(svg.startsWith('<?xml') && svg.trim().endsWith('</svg>'), `SVG written: ${file} (${Math.round(svg.length / 1024)} KB)`);
  ok(svg.includes(`width="${opts.widthMm}mm"`) && svg.includes(`height="${opts.heightMm}mm"`), `size ${opts.widthMm} x ${opts.heightMm} mm`);
  ok(!/NaN|undefined|Infinity/.test(svg), 'no NaN/undefined in the SVG');
  // every coordinate inside the paper
  const nums = [...svg.matchAll(/[ML](-?[\d.]+) (-?[\d.]+)/g)].map((m) => [Number(m[1]), Number(m[2])]);
  ok(nums.every(([x, y]) => x >= -0.01 && y >= -0.01 && x <= opts.widthMm + 0.01 && y <= opts.heightMm + 0.01),
    `all ${nums.length} points inside the paper`);
  console.log(`        zoom ${stats.zoom}, ${stats.tiles} tiles, ${stats.metresAcross} m across, about 1:${stats.scale}`);
  for (const [id, g] of Object.entries(stats.groups)) {
    console.log(`        ${id.padEnd(15)} ${g.kind.padEnd(7)} ${g.paths !== undefined ? g.paths + ' paths, ' + g.lengthMm + ' mm' : g.areas + ' areas'}`);
  }
  return res;
}

const a = await run('modern-rect', {
  source: 'modern', widthMm: 200, heightMm: 250, metresAcross: 2500, marginMm: 10, shape: 'rect',
  title: 'MONACO', subtitle: 'Monte Carlo', coords: true, bandMm: 40,
  groups: { 'water-fill': { on: true }, 'buildings-fill': { on: true } },
});
if (a) {
  const roads = a.stats.groups['roads-minor'];
  ok(roads && roads.paths > 0, 'streets found');
  // joined: far fewer street paths than if every tile piece stayed separate
  const b = await L.exportSvg({ server, center: [lon, lat], source: 'modern', widthMm: 200, heightMm: 250, metresAcross: 2500,
    marginMm: 10, shape: 'rect', title: 'MONACO', bandMm: 40, joinMm: 0, minLengthMm: 0 });
  ok(b.stats.groups['roads-minor'].paths >= roads.paths, `joining merges pieces (${b.stats.groups['roads-minor'].paths} -> ${roads.paths} paths)`);
}
await run('modern-circle', { source: 'modern', widthMm: 120, heightMm: 120, metresAcross: 1500, shape: 'circle', circleCut: true, marginMm: 3 });

if (process.argv.includes('--historical')) {
  await run('historical', { source: 'historical', year: Number(process.env.YEAR || 1850), widthMm: 300, heightMm: 300,
    metresAcross: 3000, shape: 'rect', title: 'THEN', bandMm: 0 });
}

console.log(failed ? `\n${failed} check(s) failed.` : '\nAll checks passed.');
process.exit(failed ? 1 : 0);
