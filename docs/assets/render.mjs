// Draws a README picture, <name>.svg, from <name>.json and palette.json. Every word comes from the JSON and every
// colour from the palette; the page is one SVG that loads no font and nothing else from outside.
// Usage: node docs/assets/render.mjs cover|flow   (needs Node only)
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const NAME = process.argv[2];
if (!/^(cover|flow)$/.test(NAME || '')) throw new Error('usage: node render.mjs cover|flow');
const F = JSON.parse(readFileSync(path.join(HERE, `${NAME}.json`), 'utf8'));
const C = JSON.parse(readFileSync(path.join(HERE, 'palette.json'), 'utf8'));
const FONT = "'DejaVu Sans', Inter, Arial, sans-serif";
const MONO = "'DejaVu Sans Mono', monospace";
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

// Contrast check: every text colour on every fill it is drawn on must reach 4.5 (WCAG AA for normal text).
const lum = (hex) => {
  const v = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2];
};
const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
const bad = [];
for (const [kind, fill] of Object.entries(C.fill)) {
  for (const t of C.text_on[kind]) if (ratio(C[t], fill) < 4.5) bad.push(`${t} on ${kind}`);
}
for (const t of ['ok', 'warm', 'bad', 'unsure', 'accent', 'ink', 'soft', 'muted']) {
  if (ratio(C[t], C.paper) < 4.5) bad.push(`${t} on paper`);
}
if (bad.length) throw new Error(`contrast below 4.5: ${bad.join(', ')}`);

const text = (x, y, s, o = {}) =>
  `<text x="${x}" y="${y}" fill="${o.fill || C.ink}" font-family="${o.mono ? MONO : FONT}" font-size="${o.size || 14}" font-weight="${o.weight || 400}"${o.anchor ? ` text-anchor="${o.anchor}"` : ''}${o.spacing ? ` letter-spacing="${o.spacing}"` : ''}>${esc(s)}</text>`;

const cover = () => {
  let y = 130, out = '';
  out += `<rect x="0" y="0" width="12" height="${F.height}" fill="${C.accent}"/>`;
  out += text(60, 78, F.eyebrow, { fill: C.accent, size: 15, weight: 700, spacing: 3, mono: true });
  out += text(60, 150, F.name, { size: 30, weight: 700, mono: true, fill: C.soft });
  y = 230;
  for (const line of F.headline) {
    let x = 60, runs = '';
    for (const r of line) {
      runs += `<tspan fill="${r.accent ? C.accent : C.ink}">${esc(r.t)}</tspan>`;
    }
    out += `<text x="${x}" y="${y}" font-family="${FONT}" font-size="40" font-weight="700" xml:space="preserve">${runs}</text>`;
    y += 52;
  }
  y = 290;
  for (const l of F.description) { out += text(60, y, l, { fill: C.soft, size: 18 }); y += 28; }
  let x = 60;
  for (const v of F.verdicts) {
    const w = 56 + v.t.length * 11;
    out += `<rect x="${x}" y="344" width="${w}" height="40" rx="20" fill="${C.panel}" stroke="${C[v.tone]}" stroke-width="2"/>`;
    out += `<circle cx="${x + 20}" cy="364" r="6" fill="${C[v.tone]}"/>`;
    out += text(x + 34, 370, v.t, { size: 17, weight: 700, fill: C[v.tone] });
    x += w + 16;
  }
  out += text(60, 412, F.footer, { size: 16, fill: C.muted });
  // A report card on the right: three sections of the real report.html, worded from cover.json.
  const cx = 870, cy = 70;
  out += `<rect x="${cx}" y="${cy}" width="300" height="280" rx="16" fill="${C.panel}" stroke="${C.line}" stroke-width="2"/>`;
  out += text(cx + 24, cy + 40, F.report.title, { size: 17, weight: 700 });
  F.report.rows.forEach((r, i) => {
    const ry = cy + 70 + i * 64;
    out += `<rect x="${cx + 20}" y="${ry}" width="260" height="52" rx="10" fill="${C.fill.check}"/>`;
    out += text(cx + 36, ry + 23, r[0], { size: 14, weight: 700 });
    out += text(cx + 36, ry + 42, r[1], { size: 12.5, fill: C.soft });
    out += `<circle cx="${cx + 256}" cy="${ry + 26}" r="9" fill="${C.ok}"/>`;
    out += `<path d="M${cx + 251} ${ry + 26} l4 4 l7 -8" stroke="${C.paper}" stroke-width="2.4" fill="none"/>`;
  });
  return out;
};

const flow = () => {
  const N = Object.fromEntries(F.nodes.map((n) => [n.id, n]));
  let out = `<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto"><path d="M0 0 L10 5 L0 10 z" fill="${C.muted}"/></marker></defs>`;
  for (const c of F.columns) out += text(c.x, 56, c.title, { fill: C.accent, size: 14, weight: 700, spacing: 3, mono: true });
  // Edges first, so that boxes sit on top of them.
  for (const e of F.edges) {
    const a = N[e.from], b = N[e.to];
    let d;
    if (e.side === 'down') {
      const x = a.x + a.w / 2;
      d = `M${x} ${a.y + a.h} V${b.y}`;
    } else {
      const x1 = a.x + a.w, y1 = a.y + a.h / 2, x2 = b.x, y2 = b.y + b.h / 2, xm = Math.round((x1 + x2) / 2);
      d = y1 === y2 ? `M${x1} ${y1} H${x2}` : `M${x1} ${y1} H${xm} V${y2} H${x2}`;
    }
    out += `<path d="${d}" fill="none" stroke="${C.muted}" stroke-width="2" marker-end="url(#a)"/>`;
  }
  const tones = { 'Done': 'ok', 'Partly done': 'warm', 'Not done': 'bad', "Can't tell": 'unsure' };
  for (const n of F.nodes) {
    out += `<rect x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="14" fill="${C.fill[n.kind]}" stroke="${C.line}" stroke-width="2"${n.kind === 'gap' ? ' stroke-dasharray="7 5"' : ''}/>`;
    out += text(n.x + 18, n.y + 30, n.name, { size: 16, weight: 700 });
    let y = n.y + 56;
    for (const l of n.lines) {
      if (n.chips && tones[l]) {
        out += `<circle cx="${n.x + 26}" cy="${y - 5}" r="6" fill="${C[tones[l]]}"/>`;
        out += text(n.x + 42, y, l, { size: 15, weight: 700, fill: C[tones[l]] });
        y += 30;
      } else if (n.id === 'record' && /\.(md|json)$/.test(l)) {
        out += text(n.x + 18, y, l, { size: 14, mono: true, fill: C.ink }); y += 22;
      } else { out += text(n.x + 18, y, l, { size: 13, fill: C.soft }); y += 19; }
    }
  }
  out += text(30, F.height - 12, F.footer, { size: 13, fill: C.muted });
  return out;
};

const body = NAME === 'cover' ? cover() : flow();
const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${F.width}" height="${F.height}" viewBox="0 0 ${F.width} ${F.height}"><rect width="100%" height="100%" fill="${C.paper}"/>${body}</svg>`;
// Non-ASCII characters become numeric references, so the file is ASCII-only text.
const ascii = (t) => t.replace(/[^\x00-\x7f]/gu, (c) => `&#${c.codePointAt(0)};`);
writeFileSync(path.join(HERE, `${NAME}.svg`), ascii(svg) + '\n');
