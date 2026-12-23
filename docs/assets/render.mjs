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
const FONT = "Arial, 'Helvetica Neue', Helvetica, sans-serif";
const MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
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
for (const [tone, fill] of Object.entries(C.chip)) if (ratio(C[tone], fill) < 4.5) bad.push(`${tone} on its chip`);
for (const [t, fill] of [['ink', 'paper'], ['muted', 'paper'], ['ink', 'said'], ['muted', 'said'], ['code', 'said'], ['ink', 'shown'], ['shown_ink', 'shown']]) {
  if (ratio(C.card[t], C.card[fill]) < 4.5) bad.push(`card ${t} on ${fill}`);
}
if (bad.length) throw new Error(`contrast below 4.5: ${bad.join(', ')}`);

const text = (x, y, s, o = {}) =>
  `<text x="${x}" y="${y}" fill="${o.fill || C.ink}" font-family="${o.mono ? MONO : FONT}" font-size="${o.size || 14}" font-weight="${o.weight || 400}"${o.anchor ? ` text-anchor="${o.anchor}"` : ''}${o.spacing ? ` letter-spacing="${o.spacing}"` : ''}>${esc(s)}</text>`;

// The Horizon sky of the report: night, a few stars, and a sunrise over the rim of the earth.
const sky = (W, H) => {
  const S = C.sky, half = W / 2, rim = H - 42;
  const stops = (list, at, last = 1) => list.map((c, i) => `<stop offset="${at[i]}" stop-color="${c}"${i === list.length - 1 ? ` stop-opacity="${last}"` : ''}/>`).join('');
  const radial = (id, y, rx, ry, inner) => `<radialGradient id="${id}" gradientUnits="userSpaceOnUse" cx="0" cy="0" r="1" gradientTransform="translate(${half} ${y}) scale(${rx} ${ry})">${inner}</radialGradient>`;
  const stars = [[4, 54], [9, 121], [13, 23], [19, 94], [26, 38], [31, 132], [38, 12], [44, 74], [53, 29], [58, 108], [2, 210], [48, 176], [56, 232], [52, 300], [1, 316], [98, 302], [97, 214]]
    .map(([x, y], i) => `<circle cx="${Math.round(x * W / 100)}" cy="${y}" r="1" fill="${i % 2 ? S.star : C.ink}"/>`).join('');
  return '<defs>'
    + radial('night', H, W * 0.82, H * 0.6, stops([S.low, S.middle, S.top], [0, 0.66, 1]))
    + radial('sun', rim, W * 0.35, 70, stops([S.sun[0], S.sun[1]], [0.04, 0.16]) + `<stop offset=".4" stop-color="${S.sun[2]}" stop-opacity=".4"/><stop offset=".78" stop-color="${S.sun[2]}" stop-opacity="0"/>`)
    + radial('earth', rim, W * 0.51, 38, stops(S.earth, [0, 0.1, 0.27, 0.52, 1]))
    + '<filter id="glow" x="-5%" y="-30%" width="110%" height="160%"><feGaussianBlur stdDeviation="5"/></filter>'
    + '<filter id="shade" x="-10%" y="-10%" width="120%" height="125%"><feDropShadow dx="0" dy="10" stdDeviation="14" flood-color="#000817" flood-opacity=".45"/></filter></defs>'
    + `<rect width="${W}" height="${H}" fill="url(#night)"/><g opacity=".55">${stars}</g><rect width="${W}" height="${H}" fill="url(#sun)"/>`
    + `<ellipse cx="${half}" cy="${rim + 88}" rx="${W * 0.85}" ry="90" fill="${S.rim}" filter="url(#glow)" opacity=".9"/>`
    + `<ellipse cx="${half}" cy="${rim + 90}" rx="${W * 0.85}" ry="90" fill="url(#earth)" stroke="${C.ink}" stroke-width="1.6"/>`;
};

const cover = () => {
  const K = C.card, S = C.sky, R = F.report;
  let out = sky(F.width, F.height);
  out += `<rect x="64" y="44" width="38" height="38" rx="10" fill="${S.mark}" stroke="${S.mark_line}" stroke-width="1.2"/>`;
  out += `<path d="M75 63.5l5.5 5.5 11-12" fill="none" stroke="${S.mark_ink}" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>`;
  out += text(114, 70, F.name, { size: 23, weight: 700 });
  out += text(64, 122, F.eyebrow, { fill: C.accent, size: 15, mono: true });
  F.headline.forEach((line, i) => {
    const runs = line.map((r) => `<tspan fill="${r.accent ? C.accent : C.ink}">${esc(r.t)}</tspan>`).join('');
    out += `<text x="64" y="${180 + i * 58}" font-family="${FONT}" font-size="54" font-weight="700" letter-spacing="-1.6">${runs}</text>`;
  });
  F.description.forEach((l, i) => { out += text(64, 273 + i * 24, l, { fill: C.soft, size: 18 }); });
  let x = 64;
  for (const v of F.verdicts) {
    const w = Math.round(36 + v.t.length * 9.4 - (v.t.match(/[ '’iltr]/g) || []).length * 4.4);
    out += `<rect x="${x}" y="322" width="${w}" height="34" rx="17" fill="${C.chip[v.tone]}"/>`;
    out += text(x + w / 2, 345, v.t, { size: 16, weight: 700, fill: C[v.tone], anchor: 'middle' });
    x += w + 12;
  }
  // A card on the right: one claim beside what the record shows, as the report draws it; worded from cover.json.
  out += `<rect x="764" y="44" width="452" height="336" rx="19" fill="${K.paper}" filter="url(#shade)"/>`;
  out += `<rect x="790" y="68" width="72" height="28" rx="14" fill="${K.shown}"/>` + text(826, 87, R.verdict, { size: 15, weight: 700, fill: K.shown_ink, anchor: 'middle' });
  out += text(790, 130, R.title, { size: 24, weight: 700, fill: K.ink });
  [[R.said, K.said, K.muted, 148], [R.shown, K.shown, K.shown_ink, 236]].forEach(([row, fill, ink, y]) => {
    out += `<rect x="790" y="${y}" width="400" height="76" rx="14" fill="${fill}"/>`;
    out += text(808, y + 26, row[0], { size: 13, weight: 700, spacing: 1, fill: ink }) + text(808, y + 53, row[1], { size: 16.5, fill: K.ink });
  });
  out += text(790, 348, R.footer[0], { size: 15, fill: K.muted });
  out += `<rect x="890" y="331" width="156" height="25" rx="6" fill="${K.said}"/>` + text(968, 348.5, R.footer[1], { size: 14, mono: true, fill: K.code, anchor: 'middle' });
  return out;
};

const flow = () => {
  const N = Object.fromEntries(F.nodes.map((n) => [n.id, n]));
  let out = sky(F.width, F.height) + `<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto"><path d="M0 0 L10 5 L0 10 z" fill="${C.muted}"/></marker></defs>`;
  for (const c of F.columns) out += text(c.x, 56, c.title, { fill: C.accent, size: 20, weight: 700, spacing: 3, mono: true });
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
    out += text(n.x + 16, n.y + 34, n.name, { size: 22, weight: 700, fill: C.accent });
    let y = n.y + 66;
    for (const l of n.lines) {
      if (n.chips && tones[l]) {
        out += `<circle cx="${n.x + 24}" cy="${y - 6}" r="7" fill="${C[tones[l]]}"/>`;
        out += text(n.x + 42, y, l, { size: 20, weight: 700, fill: C[tones[l]] });
        y += 36;
      } else if (n.id === 'record' && /\.(html|json)$/.test(l)) {
        // a long file name is set smaller, so that it stays inside its box
        out += text(n.x + 16, y, l, { size: l.length > 19 ? 12 : 18, mono: true, fill: C.ink }); y += 26;
      } else { out += text(n.x + 16, y, l, { size: 19, fill: C.soft }); y += 25; }
    }
  }
  out += text(F.width / 2, 576, F.footer, { size: 20, fill: C.ink, anchor: 'middle' });
  return out;
};

const body = NAME === 'cover' ? cover() : flow();
const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${F.width}" height="${F.height}" viewBox="0 0 ${F.width} ${F.height}"><rect width="100%" height="100%" fill="${C.paper}"/>${body}</svg>`;
// Non-ASCII characters become numeric references, so the file is ASCII-only text.
const ascii = (t) => t.replace(/[^\x00-\x7f]/gu, (c) => `&#${c.codePointAt(0)};`);
writeFileSync(path.join(HERE, `${NAME}.svg`), ascii(svg) + '\n');
