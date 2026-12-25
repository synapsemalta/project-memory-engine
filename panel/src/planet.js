// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// ------------------------------------------------------------------ inside a globe: the four layers of a project's memory
// The globe stays what it is, glass with its stars. Looked into, it shows what else the memory holds, all of it light: close
// round the sun, small and golden, what always applies; around that the checkpoints, the memory bank, as one long spiral of
// sparks with the newest at its outer end; on the glass the permanent memory, as always; and outside it, as faint dust, the
// notes that are not sorted yet. Every star and every spark is one real thing and can be pointed at and clicked. Each layer
// moves in its own way, so the eye tells them apart: the rules circle the sun, every orbit on its own axis and against the
// next, the galaxy turns against the glass, the dust drifts across. All of it slows down under the pointer.
const SHOWN = 360, soft = (a, b, x) => { const t = clamp((x - a) / (b - a)); return t * t * (3 - 2 * t); };
const LAYER_OF = { haze: 0, perm: 1, point: 2, core: 3 };
const mul3 = (a, b) => { const o = []; for (let c = 0; c < 3; c++) for (let r = 0; r < 3; r++) o.push(a[r] * b[c * 3] + a[r + 3] * b[c * 3 + 1] + a[r + 6] * b[c * 3 + 2]); return o; }, turn3 = (m, v) => [m[0] * v[0] + m[3] * v[1] + m[6] * v[2], m[1] * v[0] + m[4] * v[1] + m[7] * v[2], m[2] * v[0] + m[5] * v[1] + m[8] * v[2]];      // by columns
const about = { x: a => [1, 0, 0, 0, Math.cos(a), Math.sin(a), 0, -Math.sin(a), Math.cos(a)], y: a => [Math.cos(a), 0, -Math.sin(a), 0, 1, 0, Math.sin(a), 0, Math.cos(a)], z: a => [Math.cos(a), Math.sin(a), 0, -Math.sin(a), Math.cos(a), 0, 0, 0, 1] };
const ORBIT = i => mul3(about.z([.42, -.3, .95, -1][i]), about.x([.5, -.72, .12, -.25][i])), LEAN = about.z(-.21), RUN = [.30, -.23, .18, -.14];      // how each orbit lies, how the galaxy leans, and how fast each orbit runs

class Inside {
  constructor(g) { this.g = g; this.k = RM ? 1 : 0; this.to = 1; this.hot = null; this.only = null; this.lit = [1, 1, 1, 1]; this.pace = 1; this.calm = false; this.auto = g.yaw; this.spin = { galaxy: 0, dust: 0, orbit: [0, 0, 0, 0] }; this.aims = [null, null, null, null]; if (!g.held) g.goal = { yaw: g.yaw, pitch: .46 }; this.fill(); }
  fill() {
    const g = this.g, P = g.P, r = rng(hash(P.id + 'in')), rules = new Set(givenTo(P).map(x => x.id)), list = this.list = [], seg = this.seg = []; this.where = new Map();
    // what always applies: golden, on two to four thin orbits close round the sun
    const own = g.nodes.filter(n => n.rec && rules.has(n.rec.id)), rings = own.length > 44 ? 4 : own.length > 20 ? 3 : own.length > 7 ? 2 : 1;
    const orbit = (i, t) => { const R = .285 + i * .04; return turn3(ORBIT(i), [Math.cos(t) * R, 0, Math.sin(t) * R]); }; this.orbit = orbit;
    own.forEach((n, j) => { const i = j % rings, m = Math.ceil((own.length - i) / rings), t = TAU * ((j - i) / rings + .7 * (r() - .5)) / m + i * 1.3, look = { n, layer: 'core', ring: i, t, size: own.length > 30 ? 3.6 : 4.4, col: [1, .82, .36], kind: 3 }; list.push(look); this.where.set(n, look); });
    if (own.length) for (let i = 0; i < rings; i++) for (let k = 0; k < 90; k++) seg.push(...orbit(i, TAU * k / 90), ...orbit(i, TAU * (k + 1) / 90), 1);
    this.orbits = seg.length / 7;
    // the checkpoints: one thread, from the newest at the outer end inwards; the longer the history, the more turns
    const points = P.points.filter(c => c.status !== 'overdue').slice(0, SHOWN), step = .0455, out = .79, deep = .455, turns = Math.max(.2, points.length * step / (Math.PI * (out + deep))), at = (u, lift = 0, side = 0) => { const R = out - (out - deep) * u * Math.min(1, turns / 1.6) + side, t = -TAU * turns * (u * .5 * (out + deep) * 2 / (out + deep)) - .5; return [Math.cos(t) * R, lift, Math.sin(t) * R]; };
    // even steps along the thread, though its turns get shorter: walked once in small steps, then cut into equal parts
    const walk = [0]; for (let i = 1; i <= 600; i++) { const a = at((i - 1) / 600), b = at(i / 600); walk.push(walk[i - 1] + Math.hypot(a[0] - b[0], a[2] - b[2])); } const place = s => { const want = s * walk[600]; let lo = 0, hi = 600; while (hi - lo > 1) { const m = lo + hi >> 1; if (walk[m] < want) lo = m; else hi = m; } return (lo + (want - walk[lo]) / Math.max(1e-6, walk[hi] - walk[lo])) / 600; };
    const warm = u => u < .5 ? [lerp(.93, 1, u * 2), lerp(.95, .86, u * 2), lerp(1, .66, u * 2)] : [1, lerp(.86, .70, u * 2 - 1), lerp(.66, .36, u * 2 - 1)];
    points.forEach((cp, j) => { const u = place((j + .25 + .5 * r()) / points.length), q = at(u, (r() + r() - 1) * .034, (r() + r() - 1) * .034), big = r() ** 2; list.push({ n: null, cp, layer: 'point', from: q, q, u, size: lerp(1.75, 1.25, u) + big * lerp(1.7, 1.1, u), col: warm(u), kind: 0 }); });
    if (points.length > 1) { const n = Math.min(520, Math.ceil(turns * 110)); for (let i = 0; i < n; i++) seg.push(...at(i / n), ...at((i + 1) / n), .55 + .45 * (1 - i / n)); }
    for (let i = 0; i < Math.min(1500, points.length * 5); i++) { const u = place(r()), w = (r() + r() + r() - 1.5) * .085; list.push({ n: null, cp: null, layer: 'point', from: null, q: at(u, (r() + r() + r() - 1.5) * .05, w), u, size: .55 + .55 * r() * r(), col: warm(u), kind: 5 }); }
    // the notes not sorted yet: dust outside the glass, more of it the more there are
    for (let i = 0, n = Math.min(260, Math.round(notesLeft(P) * 1.2)); i < n; i++) { const y = r() * 2 - 1, t = r() * TAU, s = Math.sqrt(1 - y * y), R = 1.045 + .13 * r() * r(); list.push({ n: null, cp: null, layer: 'haze', q: [Math.cos(t) * s * R, y * R, Math.sin(t) * s * R], u: r(), size: .9 + .8 * r(), col: [.86, .91, 1], kind: 5 }); }
    for (const m of list) { m.hi = 0; m.on = 0; } this.shown = points.length; this.data = new Float32Array(list.length * 11); this.lines = new Float32Array(seg); this.buf = null;
  }
  // which real thing the line of a layer leads to: one in good sight on the side of the names, for as long as it stays there,
  // then the next. The line's end glides over and from then on sits exactly on it
  aim(i, y, now) {
    const g = this.g, a = this.aims[i], u = m => (m.x - g.x) / g.R, v = m => (m.y - g.y) / g.R, far = m => Math.hypot(u(m), v(m)), lost = !a || (a.m.n || a.m).on < .5 && a.m.on < .5;
    const good = [m => m.layer === 'haze' && u(m) > .3 && v(m) < -.45 && far(m) > 1.01 && m.z > -.35, m => m.z > .1 && u(m) > .3 && far(m) > .86, m => m.cp && u(m) > .34 && m.z > -.1 && far(m) < .86, m => m.layer === 'core' && u(m) > .07 && far(m) > .2][i], stay = [m => u(m) > .15 && v(m) < -.3, m => m.z > .02 && u(m) > .2 && far(m) > .74, m => u(m) > .22 && m.z > -.3, m => u(m) > -.03][i];
    if (lost || !stay(a.m)) {
      const all = i === 1 ? g.nodes.filter(n => n.rec && n.on > .8 && !n.dim && !this.where.has(n)).map(n => { const s = g.screen(n.p); return { n, x: s.x, y: s.y, z: s.z, on: 1 }; }) : this.list.filter(m => m.on > .5 || i === 0 && m.layer === 'haze' && m.on > .2); let best = null, d0 = 1e9; const mine = [m => m.layer === 'haze', m => m.z > .1, m => m.cp, m => m.layer === 'core'][i];
      for (const fit of [good, mine]) if (!best) for (const m of all) { if (!fit(m)) continue; const d = Math.abs(m.y - y) * [.5, 1, .7, .8][i] - m.x * (fit === good ? .35 : 2) - (m.size || 0) * 9 - m.z * 30; if (d < d0) { d0 = d; best = m; } }      // a layer with few things: wherever one is
      if (!best) return this.aims[i] = null; if (!a || (best.n || best) !== (a.m.n || a.m)) this.aims[i] = { m: best, t0: now, from: a ? { x: a.x, y: a.y } : null };
    }
    const b = this.aims[i], m = b.m; if (i === 1) { const s = g.screen(m.n.p); m.x = s.x; m.y = s.y; m.z = s.z; } const w = !b.from || RM ? 1 : ease(clamp((now - b.t0) / 800)); b.x = b.from ? lerp(b.from.x, m.x, w) : m.x; b.y = b.from ? lerp(b.from.y, m.y, w) : m.y; b.there = w; return b;
  }
  // one step: how far it is open, how bright each layer is, and where everything stands on the screen. True while something moves
  step(dt) {
    const g = this.g, was = this.k, quick = 1 - Math.exp(-dt / 120), d = this.data; let moving = false; if (g.t > .55 || !this.to) this.k = clamp(RM ? this.to : this.k + (this.to ? dt / 1500 : -dt / 600)); if (was !== this.k) moving = true;
    for (let i = 0; i < 4; i++) { const want = this.only == null || this.only === i ? 1 : .16; if (Math.abs(want - this.lit[i]) > .004) moving = true; this.lit[i] += (want - this.lit[i]) * (RM ? 1 : quick); }
    // the inner layers follow the hand that turns the globe, and beside that each runs its own way
    const want = g.still || this.only != null ? 0 : this.calm ? .22 : 1, slow = dt / 1000 * (this.pace += (want - this.pace) * (1 - Math.exp(-dt / 260))) * (RM ? 0 : 1), S = this.spin; S.galaxy -= slow * .062; S.dust += slow * .035; for (let i = 0; i < 4; i++) S.orbit[i] += slow * RUN[i]; if (!RM && !g.still && !g.held && !g.goal) { g.yaw += slow * .045; this.auto += slow * .045; }
    const M = g.matrix(), V = mul3(about.x(g.pitch), about.y(g.yaw - this.auto)), G = mul3(mul3(V, LEAN), about.y(S.galaxy)), D = mul3(V, mul3(about.z(.5), about.x(S.dust))); this.V = V; this.G = G;
    const fly = soft(.05, .62, this.k); this.glow = soft(.3, .9, this.k); this.list.forEach((m, j) => {
      let p = m.layer === 'core' ? turn3(V, this.orbit(m.ring, m.t + S.orbit[m.ring])) : turn3(m.layer === 'point' ? G : D, m.q); if (m.n && fly < 1) { const a = turn3(M, m.n.p); p = p.map((v, i) => lerp(a[i], v, fly)); } const s = g.screen(p, true); m.x = s.x; m.y = s.y; m.z = s.z; const hot = m.cp && this.hot === m.cp ? 1.6 : 0, hi = m.n ? m.n.hi : m.hi + (hot - m.hi) * quick; if (Math.abs(hi - m.hi) > .002) moving = true; m.hi = hi;
      m.on = (m.n ? m.n.on * (1 - .8 * m.n.dim) : m.layer === 'point' ? soft(0, .12, this.k * 1.1 - .12 - m.u * .8) * (g.only ? .35 : 1) : soft(.45, 1, this.k)) * this.lit[LAYER_OF[m.layer]]; d[j * 11] = p[0]; d[j * 11 + 1] = p[1]; d[j * 11 + 2] = p[2]; d[j * 11 + 3] = m.col[0]; d[j * 11 + 4] = m.col[1]; d[j * 11 + 5] = m.col[2]; d[j * 11 + 6] = m.kind; d[j * 11 + 7] = m.size; d[j * 11 + 8] = m.on; d[j * 11 + 9] = m.hi; d[j * 11 + 10] = 0;
    });
    return moving;
  }
}

// ---- what the one sky needs for it
Object.assign(Sky.prototype, {
  // this globe is looked into, every other one closes; without a globe all close
  layers(g) { for (const x of this.globes) if (x === g) { if (!x.cut) { x.cut = new Inside(x); x.dirty = true; } x.cut.to = 1; } else if (x.cut) x.cut.to = 0; },
  shut(g) { const c = g.cut; g.cut = null; g.dirty = g.stale = true; if (c.buf) { for (const b of [c.buf, c.lineBuf]) this.gl.deleteBuffer(b); for (const v of [c.vao, c.lineVAO]) this.gl.deleteVertexArray(v); } },
  // a globe's inner light, handed to the graphics chip
  inner(c) {
    const gl = this.gl; if (!c.buf) { this.keep = null; c.buf = this.buffer(c.data, gl.DYNAMIC_DRAW); c.vao = this.vao([[c.buf, 0, 3, 44, 0, 0], [c.buf, 1, 3, 44, 12, 0], [c.buf, 2, 2, 44, 24, 0], [c.buf, 3, 3, 44, 32, 0]]); c.lineBuf = this.buffer(c.lines); const run = (from, to) => ({ n: to - from, v: this.vao([[this.strip, 0, 2, 0, 0, 0], [c.lineBuf, 1, 3, 28, from * 28, 1], [c.lineBuf, 2, 3, 28, from * 28 + 12, 1], [c.lineBuf, 3, 1, 28, from * 28 + 24, 1]]) }); c.rings = run(0, c.orbits); c.thread = run(c.orbits, c.lines.length / 7); c.lineVAO = c.rings.v; }
    else { gl.bindBuffer(gl.ARRAY_BUFFER, c.buf); gl.bufferSubData(gl.ARRAY_BUFFER, 0, c.data); }
  },
  // without WebGL 2: the same, drawn plainly
  plainIn(g, X, disc, ink, front) {
    const c = g.cut, ps = clamp(g.R / 215, .3, 2.2) ** .62, L = c.lines, draw = (from, to, col, m) => { X.beginPath(); for (let i = from; i < to; i++) { const a = g.screen(turn3(m, [L[i * 7], L[i * 7 + 1], L[i * 7 + 2]]), true), b = g.screen(turn3(m, [L[i * 7 + 3], L[i * 7 + 4], L[i * 7 + 5]]), true); if (a.z >= 0 === front) { X.moveTo(a.x, a.y); X.lineTo(b.x, b.y); } } X.strokeStyle = col; X.lineWidth = .8; X.stroke(); };
    draw(0, c.orbits, `rgba(255,212,120,${.34 * c.glow * c.lit[3]})`, c.V); draw(c.orbits, L.length / 7, `rgba(255,214,160,${.2 * c.glow * c.lit[2]})`, c.G); for (const m of c.list) if (m.z >= 0 === front && m.on > .02) { if (m.hi > .1) disc(m.x, m.y, m.size * ps * 2.6, ink(m.col, m.on * .3)); disc(m.x, m.y, Math.max(.6, m.size * ps * (1 + m.hi * .3)), ink(m.hi > .7 ? [1, 1, .95] : m.col, m.on * (front ? 1 : .6) * (m.kind === 5 ? .5 : 1))); }
  },
});
