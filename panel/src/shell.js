// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// ------------------------------------------------------------------ the frame: the side menu, the bar on top, the sky behind
const MENU = [['projects', 'Projects'], ['map', 'Memory map'], ['review', 'Review'], ['watcher', 'Watcher'], ['log', 'History'], ['settings', 'Settings']], LOW = [['updates', 'Updates'], ['help', 'Help']];
const TITLES = { projects: 'Projects', map: 'Memory map', review: 'Review', watcher: 'Watcher', log: 'History', settings: 'Settings', updates: 'Updates', help: 'Help', copy: 'Your chats', pins: 'Pinned', list: 'Memories' };
const onSky = () => S.view === 'map' || S.view === 'project';      // everywhere else the globes stand on the page itself
const layer = (name, else_) => UI.layers && typeof UI.layers[name] === 'boolean' ? UI.layers[name] : else_, setLayer = (name, on) => uiSet('layers', { ...(UI.layers || {}), [name]: on });
const mustFold = () => innerWidth < 1080, folded = () => !phone() && (mustFold() || layer('fold', innerWidth < 1320)), railWide = () => phone() ? 0 : folded() ? 76 : 248;
const night = on => { root.dataset.paper = on ? 'night' : 'day'; const b = $('#bar .paper'); b.innerHTML = icon(on ? 'sun' : 'moon'); b.setAttribute('aria-label', on ? 'Switch to day' : 'Switch to night'); b.dataset.tip = on ? 'Day' : 'Night'; };
// the projects as a family tree: a parent first, its children under it, by name
function tree() {
  const by = PROJECTS.slice().sort((a, b) => a.name.localeCompare(b.name)), out = [], add = (P, deep) => { if (out.some(x => x[0] === P)) return; out.push([P, deep]); for (const c of by) if (c.parent === P.id) add(c, deep + 1); };
  for (const P of by) if (!P.parent) add(P, 0); by.forEach(P => add(P, 0)); return out;
}
const waitAll = () => PROJECTS.reduce((s, P) => s + waitN(P), 0), upTo = n => n > 99 ? '99+' : num(n);
const flagsNow = () => (WAT.data ? WAT.data.flags : []).filter(f => !f.false_alarm);
function railHTML() {
  const k = waitAll(), flags = flagsNow(), fold = folded(), here = { project: '', copy: 'projects', list: 'projects', pins: 'review' }[S.view], at = here === undefined ? S.view : here;
  const item = ([v, name]) => { const side = v === 'review' && k ? `<b class="num" aria-label="${many(k, 'waits', 'wait')} for your OK">${upTo(k)}</b>` : v === 'watcher' && WAT.data ? `<i class="dot${flags.length ? flags.some(f => f.level === 'red') ? ' bad' : ' see' : !WAT.data.settings || WAT.data.settings.enabled ? '' : ' off'}"></i>` : v === 'updates' && DATA.version ? `<small>${esc(DATA.version)}</small>` : ''; return `<button class="it" data-go="${v}"${at === v ? ' aria-current="page"' : ''}${fold ? ` ${tip(name)} aria-label="${name}"` : ''}>${icon(v)}<span>${name}</span>${side}</button>`; };
  const mine = tree().map(([P, deep]) => { const n = waitN(P), live = P.live.length; return `<button class="it${deep ? ' kid' : ''}" data-p="${esc(P.id)}"${S.view === 'project' && S.P === P ? ' aria-current="page"' : ''}${fold ? ` ${tip(P.name, live ? 'A chat is working in it' : '')} aria-label="${esc(P.name)}"` : ''}>${face(P.id, 26)}<span>${esc(P.name)}</span>${n ? `<b class="num">${upTo(n)}</b>` : live ? '<i class="dot now"></i>' : ''}</button>`; }).join('');
  return `<div class="mark">${LOGO}<span>Project Memory</span></div><div class="menu">${MENU.map(item).join('')}</div>
<div class="mine">${PROJECTS.length ? `<div class="cap"><span>Your projects</span><button data-setup="setup" ${tip('Add or remove a project in Setup')} aria-label="Add or remove a project in Setup">${icon('plus', 17)}</button></div>${mine}` : ''}</div>
<div class="low">${LOW.map(item).join('')}${mustFold() ? '' : `<button class="it fold" data-act="fold"${fold ? ` ${tip('Unfold the menu')} aria-label="Unfold the menu"` : ''}>${icon('fold')}<span>Fold the menu</span></button>`}</div>`;
}
let railWas = '', railAt = '';
// more projects than fit: the list fades at its end, and the open project is always in view
function railEnd() { const m = $('#rail .mine'); if (m) m.classList.toggle('deep', m.scrollHeight - m.clientHeight - m.scrollTop > 4); }
$('#rail').addEventListener('scroll', railEnd, { passive: true, capture: true });
function drawRail() {
  const html = railHTML(), k = waitAll(); $$('#bar .waiting').forEach(b => { b.textContent = upTo(k); b.hidden = !k; b.classList.toggle('num', !!k); });
  if (html === railWas) return railEnd(); const el = $('#rail'), y = $('.mine', el) ? $('.mine', el).scrollTop : 0; railWas = html; if (tipFor && el.contains(tipFor)) hideTip(); fill(el, html); const m = $('.mine', el), id = S.view === 'project' ? S.P.id : '', on = id && id !== railAt && $('[aria-current=page]', m); m.scrollTop = y; railAt = id;
  if (on) { const a = on.getBoundingClientRect(), b = m.getBoundingClientRect(); if (a.bottom > b.bottom - 36) m.scrollTop += a.bottom - b.bottom + 36; else if (a.top < b.top) m.scrollTop -= b.top - a.top + 8; }
  railEnd();
}
// where the person is: the page's name, or the project with a way to the next one
let whereWas = '';
function drawWhere() {
  const html = S.view === 'project' ? `<button data-go="${S.from === 'map' ? 'map">Memory map' : 'projects">Projects'}</button><i aria-hidden="true">/</i><button class="pick" data-pop="projects" aria-haspopup="menu" aria-expanded="false"><span>${esc(S.P.name)}</span>${icon('down', 17)}</button>`
    : S.view === 'pins' ? `<button data-go="review">Review</button><i aria-hidden="true">/</i><h1>Pinned</h1>` : S.view === 'list' || S.view === 'copy' ? `<button data-go="projects">Projects</button><i aria-hidden="true">/</i><h1>${S.view === 'list' ? BUCKETS.find(b => b[0] === S.bucket)[1] : TITLES.copy}</h1>` : `<h1>${TITLES[S.view]}</h1>`;
  if (html !== whereWas) { whereWas = html; $('#where').innerHTML = html; }
}

// ---- small menus: a list of things to do or to choose, beside the button that opened it
let popBy = null;
function openPop(by, html) {
  const el = $('#pop'); if (popBy === by) return shutPop(); shutPop(); hideTip(); el.innerHTML = html; el.hidden = false; popBy = by; by.setAttribute('aria-expanded', 'true'); sky.adopt($$('canvas[data-globe]'));
  const b = by.getBoundingClientRect(), w = el.offsetWidth, h = el.offsetHeight, right = b.right - w > 8 && b.left + w > innerWidth - 12 || by.classList.contains('ib'); el.style.left = clamp(right ? b.right - w : b.left, 8, innerWidth - w - 8) + 'px'; el.style.top = (b.bottom + 6 + h > innerHeight - 8 && b.top - h - 6 > 8 ? b.top - h - 6 : Math.min(b.bottom + 6, Math.max(8, innerHeight - h - 8))) + 'px';
  const at_ = $('[aria-checked=true]', el) || $('button', el); if (at_) at_.focus({ preventScroll: true });
}
function shutPop(back) { const by = popBy; if (!by) return; popBy = null; $('#pop').hidden = true; $('#pop').innerHTML = ''; if (by.isConnected) { by.setAttribute('aria-expanded', 'false'); if (back) by.focus({ preventScroll: true }); } }
const POPS = {
  projects: () => tree().map(([P, deep]) => `<button role="menuitemradio" aria-checked="${S.P === P}" data-p="${esc(P.id)}"${deep ? ' style="padding-left:24px"' : ''}>${face(P.id, 26)}<span>${esc(P.name)}</span>${waitN(P) ? `<b class="num">${upTo(waitN(P))}</b>` : ''}${S.P === P ? icon('tick') : ''}</button>`).join('') + `<hr><button data-go="projects">${icon('projects')}<span>All projects</span></button>`,
  project: P => `${S.view === 'project' ? '' : `<button data-p="${esc(P.id)}">${icon('open')}<span>Open it</span></button>`}<button data-log="${esc(P.id)}">${icon('log')}<span>Its history</span></button>${P.writable && P.ready ? `<button data-set="${esc(P.id)}">${icon('settings')}<span>Its settings</span></button>` : ''}${P.ready && !NO_PAGE.has(P.state) ? `<button data-pack="${esc(P.id)}">${icon('hand')}<span>Hand it over</span></button>` : ''}<button data-act="tomap" data-of="${esc(P.id)}">${icon('map')}<span>See it on the map</span></button><hr><button data-act="folder" data-of="${esc(P.id)}">${icon('folder')}<span>Copy where its folder is</span></button>`,
};
const drawer = on => { $('#rail').classList.toggle('open', on); $('#scrim').hidden = !on; $('#more').setAttribute('aria-expanded', on); };

// ------------------------------------------------------------------ the globes take their places
function frameUp(ms) {
  const w = innerWidth, h = innerHeight, ph = phone(), cut = S.view === 'project' && S.cut && S.P.ready && !NO_PAGE.has(S.P.state), rail = railWide(), bar = ph ? 56 : 64, sheetW = ph ? 0 : clamp((w - rail) * .6, 540, 1020), map = S.view === 'map', full = !onSky(), wide = S.wide && S.view === 'project', open = !map && !wide;
  for (const [name, on] of Object.entries({ phone: ph, folded: folded(), full, map, reading: S.view === 'project' && !wide, wide, cut: cut && wide })) root.classList.toggle(name, on);
  root.style.setProperty('--rail', rail + 'px'); root.style.setProperty('--sheet', ph ? '100vw' : full ? w - rail + 'px' : sheetW + 'px'); root.style.setProperty('--skyh', Math.round(h * .4) + 'px');
  $('#home').classList.toggle('away', open); sheet.classList.toggle('shut', !open); $('#time').classList.toggle('away', !map); $('#tools').hidden = !(map || S.view === 'project'); $('#wide').hidden = map; $('#wide span').textContent = wide ? S.from === 'map' ? 'Open its page' : 'Back to the page' : 'Just the globe'; $('#cut').hidden = map || !S.P || !S.P.ready || NO_PAGE.has(S.P.state); $('#cut span').textContent = cut ? 'Close it' : 'Look inside'; $('#cut').setAttribute('aria-pressed', !!cut);
  S.rail = rail; S.edge = open && !ph ? w - sheetW : w; sky.offstage = full; let extra = 0;
  if (!full && sky.globes.length) {
    const room = !open ? { x: rail, y: bar, w: w - rail, h: h - bar - (ph ? 72 : 88) } : ph ? { x: 0, y: bar, w, h: h * .4 - bar } : { x: rail, y: bar, w: w - rail - sheetW, h: h - bar };
    if (map) { const head = $('#home'); extra = sky.showAll(room, { x: rail, y: 0, w: Math.min(head.offsetWidth, w) + 30, h: head.offsetTop + head.offsetHeight + 10, far: ph ? null : { x: w - $('#tools').offsetWidth - 40, y: $('#tools').offsetTop + $('#tools').offsetHeight + 10 } }, ms, true); }
    else {
      const side = wide && cut, R = side ? ph ? Math.min(room.w * .42, room.h * .27) : Math.min(room.w * .295, room.h * .45) : wide ? Math.min(room.w * (ph ? .4 : .32), room.h * .45) : ph ? Math.min(room.h * .47, w * .33) : Math.min((room.w - 48) * .43, room.h * .42), x = side && !ph ? room.x + room.w * .365 : room.x + (ph || wide ? room.w : room.w - 40) / 2;
      sky.focus(S.P.id, { x, y: room.y + room.h * (side && ph ? .4 : wide ? .55 : ph ? .47 : .5), R, stage: { x: 0, y: bar, w, h: h - bar } }, ms);
    }
  } else if (full) sky.focused = null;
  sky.layers(!full && cut ? sky.focused : null); drawLayers();
  $('#names').className = map ? 'free' : 'small'; $('#room').style.height = map ? h + extra + 'px' : 0; root.classList.toggle('tall', map && extra > 0);
}
function dust() {
  const c = $('#dust'), w = c.width = Math.ceil(innerWidth / 2), h = c.height = Math.ceil(innerHeight / 2), x = c.getContext('2d'), d = x.createImageData(w, h), r = rng(3), N = 64, G = Array.from({ length: N * N }, r);
  const at = (a, b) => { const i = Math.floor(a), j = Math.floor(b), u = a - i, v = b - j, s = u * u * (3 - 2 * u), t = v * v * (3 - 2 * v), q = (m, n) => G[((n % N + N) % N) * N + (m % N + N) % N]; return lerp(lerp(q(i, j), q(i + 1, j), s), lerp(q(i, j + 1), q(i + 1, j + 1), s), t); };
  for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) {
    const a = i / h, b = j / h, f = at(a * 3 + 9, b * 3) * .55 + at(a * 7, b * 7 + 4) * .3 + at(a * 17, b * 17) * .15, band = Math.exp(-Math.pow((b - .92 + a * .42) * 2.1, 2)) * f, low_ = b * b, k = (j * w + i) * 4, z = (r() - .5) * 2.4;
    d.data[k] = 9 + low_ * 9 + band * 21 + z; d.data[k + 1] = 17 + low_ * 14 + band * 31 + z; d.data[k + 2] = 37 + low_ * 26 + band * 55 + z; d.data[k + 3] = 255;
  }
  x.putImageData(d, 0, 0);
}

// ------------------------------------------------------------------ names and topics, written on the sky
function drawNames() {
  const box = $('#names'), top = sky.globes.slice().sort((a, b) => b.weight - a.weight)[0];
  if (box.children.length !== sky.globes.length) box.innerHTML = sky.globes.map(g => `<button data-p="${esc(g.id)}"><b></b><span class="n"></span><span class="s"></span><em></em></button>`).join('');
  sky.globes.forEach((g, i) => {
    const P = g.P, T = S.T, el = box.children[i], c = T == null ? total(P) : alive(P).filter(r => r.at <= T).length, k = T == null ? waitN(P) : 0, em = $('em', el), live = T == null && P.live[0], lost = NO_PAGE.has(P.state);
    el.hidden = T != null && !c; el.classList.toggle('big', g === top); el.classList.toggle('pale', P.pale); $('b', el).textContent = P.name; $('.n', el).innerHTML = lost ? '' : many(c, 'memory', 'memories') + (live ? '<u>, working now</u>' : ''); $('.s', el).textContent = P.whyNot || '';
    em.hidden = !k; em.innerHTML = `${num(k)}<i>${k === 1 ? ' waits' : ' wait'} for your OK</i>`;
  });
}
function drawTopics() {
  const g = S.view === 'project' ? sky.focused : null, box = $('#topics');
  box.innerHTML = !g ? '' : g.topics.map((t, i) => [t, i, t.list.filter(r => r.state !== 'deleted').length]).filter(x => x[2]).map(([t, i, n]) => `<button data-topic="${esc(t.name)}" data-i="${i}" aria-pressed="${S.topic === t.name}">${esc(t.name)}<i>${num(n)}</i></button>`).join('') + g.P.apps.map(a => `<button class="app" tabindex="-1" data-app="${a}">${APPS[a]}</button>`).join('');
  for (const el of box.children) { el._w = el.offsetWidth; el._h = el.offsetHeight; }
}
// ---- a family on the map: one soft sky around a parent and its children, like drops of the same water, and between them a
// stream of light, both ways, as their chats can look things up in each other. Kept separate: one sky, but no stream.
const sparks = Array.from({ length: 34 }, (_, i) => { const r = n => (Math.sin((i + 1) * n) * 43758.5453) % 1, u = n => Math.abs(r(n)); return { t: u(12.9), v: .04 + u(78.2) * .05, o: u(37.7) - .5, s: .6 + u(4.1) * 1.3, up: i % 2 === 0 }; });
let kinDrawn = false;
function kinShape(p, c, gp, gc) {
  const dx = c.x - p.x, dy = c.y - p.y, d = Math.hypot(dx, dy) || 1, A = Math.atan2(dy, dx), ca = Math.cos(A), sa = Math.sin(A), P = p.R * gp, C = c.R * gc, q = new Path2D(); const ring = (o, r) => { q.moveTo(o.x + r, o.y); q.arc(o.x, o.y, r, 0, TAU); }; ring(p, P); ring(c, C);      // all three turn the same way round, so they fill as one shape
  const gap = d - P - C, w = Math.min(P, C) * clamp(.62 - gap / d * .5, .2, .62), on = (o, r, a) => [o.x + Math.cos(a) * r, o.y + Math.sin(a) * r], turn = (o, r, a, s) => { const z = on(o, r, a); return [z[0] - Math.sin(a) * s, z[1] + Math.cos(a) * s]; }, m = [p.x + ca * (P + gap * .55), p.y + sa * (P + gap * .55)], h = .98, g = Math.min(P, C) * .6, e = Math.max(8, gap * .3 + g * .35), side = s => [m[0] - sa * w * s, m[1] + ca * w * s];
  const L = side(1), M = side(-1), back = A + Math.PI; q.moveTo(...on(p, P, A - h)); q.bezierCurveTo(...turn(p, P, A - h, g), M[0] - ca * e, M[1] - sa * e, ...M); q.bezierCurveTo(M[0] + ca * e, M[1] + sa * e, ...turn(c, C, back + h, -g), ...on(c, C, back + h)); q.lineTo(...on(c, C, back - h)); q.bezierCurveTo(...turn(c, C, back - h, g), L[0] + ca * e, L[1] + sa * e, ...L); q.bezierCurveTo(L[0] - ca * e, L[1] - sa * e, ...turn(p, P, A + h, -g), ...on(p, P, A + h)); q.closePath(); return q;
}
function drawKin(now, map) {
  const cv = $('#kin'), named = c => { const n = $('#names').children[sky.globes.indexOf(c)]; return n && !n.hidden; }, pairs = map ? sky.globes.map(c => [c.P.parent && sky.get(c.P.parent), c]).filter(([p, c]) => p && p !== c && c.a > .04 && p.a > .04 && named(c)) : []; if (!pairs.length && !kinDrawn) return;
  const k = Math.min(2, devicePixelRatio || 1), W = Math.round(innerWidth * k), H = Math.round(innerHeight * k), x = cv.getContext('2d'); if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; } x.setTransform(1, 0, 0, 1, 0, 0); x.globalCompositeOperation = 'source-over'; x.clearRect(0, 0, W, H); kinDrawn = pairs.length > 0; if (!kinDrawn) return; x.setTransform(k, 0, 0, k, 0, 0);
  const root = g => { let r = g; for (let i = 0; i < 9 && r.P.parent && sky.get(r.P.parent); i++) r = sky.get(r.P.parent); return r; }, homes = new Map(); for (const pair of pairs) { const r = root(pair[0]); homes.set(r, [...(homes.get(r) || []), pair]); }
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches, t = still ? 0 : now, breath = still ? 0 : Math.sin(now * .0006) * .012, all = (list, gp, gc) => { const q = new Path2D(); for (const [p, c] of list) q.addPath(kinShape(p, c, gp + breath, gc + breath)); return q; };
  for (const [r, list] of homes) {
    const far = Math.max(...list.map(([, c]) => Math.hypot(c.x - r.x, c.y - r.y) + c.R * 1.4)), a = Math.min(...list.map(([p, c]) => Math.min(p.a, c.a))), fill = (one, two) => { const g = x.createRadialGradient(r.x, r.y, r.R * .6, r.x, r.y, far); g.addColorStop(0, `rgba(108,160,255,${one * a})`); g.addColorStop(.55, `rgba(150,150,255,${two * a})`); g.addColorStop(1, `rgba(200,152,255,${one * a})`); return g; };
    for (const [grow, al] of [[.17, .035], [.12, .04], [.075, .05], [.035, .055]]) { x.fillStyle = fill(al, al * 1.25); x.fill(all(list, 1.16 + grow, 1.2 + grow)); }      // the soft edge, in four steps
    const body = all(list, 1.16, 1.2), rim = x.createRadialGradient(r.x, r.y, r.R, r.x, r.y, far); rim.addColorStop(0, `rgba(160,198,255,${.5 * a})`); rim.addColorStop(.5, `rgba(255,222,156,${.8 * a})`); rim.addColorStop(1, `rgba(208,180,255,${.55 * a})`);
    x.strokeStyle = rim; x.lineWidth = 2.6; x.stroke(body); x.globalCompositeOperation = 'destination-out'; x.fillStyle = '#000'; x.fill(body); x.globalCompositeOperation = 'source-over'; x.fillStyle = fill(.17, .23); x.fill(body);
    x.globalCompositeOperation = 'destination-out'; for (const g of new Set(list.flat())) { x.beginPath(); x.arc(g.x, g.y, g.R * .99, 0, TAU); x.fill(); } x.globalCompositeOperation = 'lighter';      // the globes are glass: nothing of it shines through them
    for (const [p, c] of list) {
      if ((c.P.family || {}).sharing === 'separate') continue; const A = Math.atan2(c.y - p.y, c.x - p.x), ca = Math.cos(A), sa = Math.sin(A), s = [p.x + ca * p.R, p.y + sa * p.R], e = [c.x - ca * c.R, c.y - sa * c.R], len = Math.hypot(e[0] - s[0], e[1] - s[1]); if ((e[0] - s[0]) * ca + (e[1] - s[1]) * sa < 6) continue;
      const m = [(s[0] + e[0]) / 2 - sa * len * .06, (s[1] + e[1]) / 2 + ca * len * .06], on = u => [(1 - u) ** 2 * s[0] + 2 * u * (1 - u) * m[0] + u * u * e[0], (1 - u) ** 2 * s[1] + 2 * u * (1 - u) * m[1] + u * u * e[1]], size = clamp(Math.min(p.R, c.R) / 100, .35, 1.1), wide = u => (4 + 16 * Math.abs(u - .5)) * size;
      for (const [w, al] of [[1.6, .07], [.9, .13], [.36, .3]]) { x.beginPath(); for (let i = 0; i <= 40; i++) { const u = i <= 20 ? i / 20 : (40 - i) / 20, z = on(u), f = wide(u) * w * (i <= 20 ? 1 : -1); x[i ? 'lineTo' : 'moveTo'](z[0] - sa * f, z[1] + ca * f); } const l = x.createLinearGradient(...s, ...e); for (const [q, col] of [[0, '255,205,110,0'], [.2, `255,205,110,${al * a}`], [.5, `255,236,200,${al * 1.3 * a}`], [.8, `150,180,255,${al * a}`], [1, '150,180,255,0']]) l.addColorStop(q, `rgba(${col})`); x.fillStyle = l; x.fill(); }
      for (const b of sparks) { const u = ((b.t + t * .001 * b.v * (b.up ? 1 : -1)) % 1 + 1) % 1, z = on(u), f = wide(u) * b.o * 1.7; x.fillStyle = `rgba(${b.up ? '255,214,120' : '170,205,255'},${Math.sin(u * Math.PI) * .95 * a})`; x.beginPath(); x.arc(z[0] - sa * f, z[1] + ca * f, b.s * size, 0, TAU); x.fill(); }
    } x.globalCompositeOperation = 'source-over';
  }
}
sky.onFrame = now => {
  if (sky.offstage) { shoot(now); return; } const map = S.view === 'map';
  for (const el of $('#names').children) { const g = sky.get(el.dataset.p); if (!g) continue; const on = map && g.a > .4; el.style.opacity = on ? 1 : 0; el.style.pointerEvents = on ? 'auto' : 'none'; if (on) el.style.transform = `translate(${g.x}px,${g.y + g.drop}px) translate(-50%,0)`; }
  drawKin(now, map);
  const g = map ? null : sky.focused;
  if (g) {
    const taken = [], bar = phone() ? 56 : 64, floor = phone() && !S.wide ? innerHeight * .4 : innerHeight - 76, head = S.wide ? $('#home').getBoundingClientRect() : null; if (head) taken.push({ x: head.x + 150, y: head.y + head.height / 2, w: 170, h: head.height / 2 });
    const mine = g.byRec.get(S.lead || S.open), at = mine && g.at(mine); if (at && at.z > 0) taken.push({ x: at.x, y: at.y, w: 15, h: 13 });      // no name lies on the star that is open
    if (g.cut && g.cut.k > .3) { taken.push({ x: g.x, y: g.y, w: g.R * .8, h: g.R * .44 }); const el = $('#layers').firstElementChild; if (el && !phone()) taken.push({ x: el._x + 400, y: innerHeight / 2, w: 420, h: innerHeight }); }      // nor on what shows inside, nor on the names of the layers
    for (const el of $('#topics').children) {
      const t = el.dataset.app ? null : g.topics[+el.dataset.i]; if (!el.dataset.app && !t) continue; const p = t ? g.screen(t.c.map(v => v * 1.05)) : sky.appPlace(g, el.dataset.app), w = el._w / 2 + 4, h = el._h / 2 + 3, y = p.y + (t && t.list.length > 1 ? 0 : 24);
      const ok = g.t > .8 && p.z > (t ? .2 : -.4) && p.x + w < S.edge - 4 && p.x - w > S.rail + 4 && y - h > bar && y + h < floor && !taken.some(o => Math.abs(o.x - p.x) < o.w + w && Math.abs(o.y - y) < o.h + h);
      if (ok) taken.push({ x: p.x, y, w, h }); el.style.opacity = ok ? clamp((p.z - .15) * 3 + .3) : 0; el.style.visibility = ok ? 'visible' : 'hidden'; el.style.transform = `translate(${p.x}px,${y}px) translate(-50%,-50%)`;
    }
  }
  leads(now); tether(); shoot(now); musicTick(S.wide);
};
// ---- a globe that is looked into: its four layers by name, each with its number and what it is. A line leads from each to one
// real thing of its layer and stays on it while it moves; its own words stand below. The name leads to the list, the words to the thing
const LAYERS = [['haze', 'Not sorted yet', notesLeft, n => n ? 'Notes from your chats, still to be sorted.' : 'Everything is sorted. The sky is clear.'],
  ['perm', 'Permanent memory', P => buckets(P).perm, () => 'What it keeps for good, on the glass.'],
  ['point', 'Checkpoints', P => P.checkpoints, n => n > SHOWN ? `The memory bank: the newest ${SHOWN}.` : 'The memory bank: your work, kept safe.'],
  ['core', 'Always applies', P => givenTo(P).length, n => n ? 'What every new chat gets first.' : 'No rule yet that every new chat gets.']];
let layersWas = '';
function drawLayers() {
  const box = $('#layers'), on = S.view === 'project' && S.wide && S.cut && S.P.ready && !NO_PAGE.has(S.P.state); box.hidden = !on; if (!on) { layersWas = ''; $('#leads').innerHTML = ''; return; }
  const html = LAYERS.map(([k, name, count, say]) => { const n = count(S.P); return `<div class="${k}"><button data-layer="${k}"><i></i><b>${num(n)}</b><span>${name}</span><small>${say(n)}</small></button><button class="one" data-lead="${k}" hidden></button></div>`; }).join(''); if (html !== layersWas) { layersWas = html; box.innerHTML = html; }
  $('#leads').innerHTML = LAYERS.map(([k]) => `<g class="${k}"><path/><circle/></g>`).join(''); for (const el of box.children) el._m = null; layersAt();
}
const layersAt = () => { for (const el of $('#layers').children) { const b = $('i', el).getBoundingClientRect(); el._x = b.left; el._y = b.top + b.height / 2; } };
const itemOf = m => m && (m.cp || m.n && m.n.rec), wordsOf = m => m.cp ? m.cp.title || 'The work was kept safe' : m.n.rec.text;
function leads(now) {
  const box = $('#layers'), c = !box.hidden && sky.focused && sky.focused.cut; if (!c) return; const open = clamp((c.k - .75) / .25); box.style.opacity = open; if (phone()) return;
  [...$('#leads').children].forEach((g, i) => {
    const el = box.children[i], a = c.k > .7 && c.aim(i, el._y, now), one = $('.one', el), m = a && a.m, lit = c.lit[i], it = itemOf(m); if (el._m !== (it || null)) { const was = one.hidden; el._m = it || null; one.hidden = !it; if (it) one.textContent = wordsOf(m); if (was !== one.hidden) layersAt(); } g.style.opacity = a ? open * (.25 + .75 * lit) : 0; if (!a) return;
    // the line ends at a small ring round the thing itself
    const x = el._x - 7, far = (m.size || 3) + 6, bend = Math.max(a.x + far + 6, Math.min(x - 40, sky.focused.x + sky.focused.R * 1.2)), dx = bend - a.x, dy = el._y - a.y, d = Math.hypot(dx, dy) || 1; g.children[0].setAttribute('d', `M${a.x + dx / d * far} ${a.y + dy / d * far}L${bend} ${el._y}H${x}`); g.children[1].setAttribute('cx', a.x); g.children[1].setAttribute('cy', a.y); g.children[1].setAttribute('r', far);
  });
}
// the line between the words on the page and their star on the globe
function tether() {
  const id = S.wide ? null : S.lead || S.open, g = S.view === 'project' ? sky.focused : null, path = $('#tether .to'), ring = $('#tether .at'), one = S.check && S.check.list[S.check.i], row = one ? $('.ask .big') : id && rowOf(id), n = g && (one ? g.byRec.get(one.id) : id && g.byRec.get(id));
  let d = '', r = 0;
  if (row && n && n.on > .3 && !phone()) {
    const b = (one ? row : $('.tick', row)).getBoundingClientRect(), s = g.at(n), y = b.top + (one ? 62 : 24), top = 64 + ($('.tabs') ? 54 : 0);
    if (y > top && y < innerHeight - 8 && s.z > 0 && s.x < S.edge + 30) { const x = b.left + (one ? -8 : 2), k = Math.max(50, (x - s.x) * .5); d = `M${x - 6} ${y}C${x - k} ${y} ${s.x + k * .7} ${s.y} ${s.x + 13} ${s.y}`; r = 13; ring.setAttribute('cx', s.x); ring.setAttribute('cy', s.y); }
  }
  let k = ''; if (r && id === S.open) { const s = g.at(n); for (const x of S.near) { const m = g.byRec.get(x), t = m && m.on > .3 && g.at(m); if (t && t.z > .05) k += `M${s.x} ${s.y}L${t.x} ${t.y}`; } }
  $('#tether .kin').setAttribute('d', k); path.setAttribute('d', d); ring.setAttribute('r', r);
}
// a memory saved while the panel is open comes in as a shooting star; where the sky is not on show, its star lights up on the small globe
const SHOTS = [];
function shoot(now) {
  const el = $('#tether .shot'); sky.eager = SHOTS.length > 0 || S.T != null; if (!SHOTS.length) { if (el.getAttribute('d')) el.setAttribute('d', ''); return; }
  let d = ''; for (let i = SHOTS.length - 1; i >= 0; i--) {
    const s = SHOTS[i]; if (now < s.t0) continue; const g = sky.get(s.P.id), n = g && g.byRec.get(s.id), k = (now - s.t0) / 850, p = !n || sky.offstage || g.a < .4 ? null : g === sky.focused ? g.at(n) : { x: g.x, y: g.y };
    if (!p || k >= 1) { SHOTS.splice(i, 1); if (n) { sky.flash(g, n.rec); if (p) chimeRise(); } continue; }
    const e = v => 1 - (1 - clamp(v)) ** 2, at = v => `${p.x + innerWidth * .4 * (1 - v)} ${p.y - innerHeight * .5 * (1 - v)}`; d += `M${at(e(k - .22))}L${at(e(k))}`;
  }
  el.setAttribute('d', d);
}

// ------------------------------------------------------------------ the Memory map's words and its time bar
function drawHome() {
  const T = S.T, h2 = $('#home h2'), p = $('#home p'), n = T == null ? 0 : ALL().filter(r => r.state !== 'deleted' && r.state !== 'old' && r.at <= T).length, ps = T == null ? 0 : PROJECTS.filter(P => alive(P).some(r => r.at <= T)).length;
  if (S.loading) { h2.textContent = 'Reading your projects…'; p.textContent = ''; return; }
  if (S.wide && S.P) { h2.textContent = S.P.name; p.textContent = S.cut ? 'Point at a star to read it, click it to open it.' : 'Click a star to read it. Drag to turn, scroll to come closer.'; return; }
  h2.textContent = !PROJECTS.length ? 'No projects yet' : T == null ? 'Everything your AI remembers' : n ? `On ${long(T)} it knew ${many(n, 'thing', 'things')} in ${many(ps, 'project', 'projects')}` : `On ${long(T)} it knew nothing yet`;
  p.innerHTML = !PROJECTS.length ? 'Set one up in Project Memory Setup: it shows up here. <button data-setup="setup">Open Setup</button>' : T == null ? 'Click a globe to look inside, or drag the time bar to look back.' : 'Drag along the bottom, or let go at the right end to come back to now.';
}
let SPAN = 150;
function drawRule() {
  const all = ALL().filter(r => r.state !== 'old'), first = all.reduce((m, r) => Math.min(m, r.at), Date.now()); SPAN = clamp(daysBack(first) + 4, 30, 1500);
  const el = $('#rule'), w = el.clientWidth, h = 62, base = 38, days = Array(SPAN + 1).fill(0); if (!w) return;
  for (const r of all) { const d = daysBack(r.at); if (d >= 0 && d <= SPAN) days[d]++; }
  const max = Math.max(1, ...days), X = d => (1 - d / SPAN) * (w - 4) + 2, step = (w - 4) / SPAN, left = w - 34; let out = `<line class="base" x1="0" x2="${w}" y1="${base + .5}" y2="${base + .5}"/>`;
  days.forEach((c, d) => { if (c) { const b = 3 + Math.sqrt(c / max) * 31; out += `<rect class="day${d < 7 ? ' new' : ''}${S.T != null && d < (Date.now() - S.T) / DAY ? ' later' : ''}" x="${X(d) - step * .36}" y="${base - b}" width="${Math.max(1.5, step * .72)}" height="${b}" rx="1"/>`; } });
  let used = left; for (let d = 0; d <= SPAN; d++) { const t = new Date(Date.now() - d * DAY); if (t.getDate() === 1 && X(d) < used - 60 && X(d) > 4) { used = X(d); out += `<text x="${X(d)}" y="57">${t.toLocaleDateString('en-GB', { month: innerWidth < 900 || SPAN > 300 ? 'short' : 'long' })}</text>`; } }
  const d = S.T == null ? 0 : clamp((Date.now() - S.T) / DAY, 0, SPAN);
  out += `<text class="now" text-anchor="end" x="${w}" y="57">Now</text><line class="hand" x1="${X(d)}" x2="${X(d)}" y1="0" y2="${base + 5}"/><circle cx="${X(d)}" cy="${base}" r="6" fill="#FBF4E6"/>`;
  el.setAttribute('viewBox', `0 0 ${w} ${h}`); el.innerHTML = out; el.setAttribute('aria-valuemax', SPAN); el.setAttribute('aria-valuenow', Math.round(d)); el.setAttribute('aria-valuetext', S.T == null ? 'Now' : long(S.T));
}
function timeTo(d) { S.T = d < .8 ? null : Date.now() - d * DAY; sky.T = S.T; drawRule(); drawHome(); drawNames(); }
