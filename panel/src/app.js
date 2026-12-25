// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// ------------------------------------------------------------------ drawing and moving
const scroller = () => phone() ? document.scrollingElement : sheet, busyBody = () => document.body.classList.toggle('busy', S.busy > 0);
// the project a click is about: the one on show, or the one chosen on the Settings page
const here = () => S.view === 'settings' ? byId(S.set) || null : S.P;
// what the person is in the middle of is never drawn over: new words, ticked rows, a window or a menu on top
const quiet = () => !S.edit && !S.ticked.size && !S.sure && !S.check && !HAND.P && !popBy && $('#ask').hidden && !(document.activeElement && /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName));
// what makes a button the same one after its list was written anew: what it does, and to which memory (a hit of the search: its words)
const sameAs = b => b.dataset.hit ? b.textContent : [(b.closest('.row') || { dataset: {} }).dataset.id, b.id, b.classList[0], JSON.stringify(b.dataset)].join('|');
const standsFor = (who, box) => $$('button', box).find(b => !b.disabled && sameAs(b) === who);
// a list written anew under the person's hands: the button that had the keyboard keeps it
function fill(box, html) { const a = document.activeElement, who = a && a.tagName === 'BUTTON' && box.contains(a) && sameAs(a); box.innerHTML = html; const b = who && standsFor(who, box); if (b) b.focus({ preventScroll: true }); }
// and one that is written anew between pressing a button and letting go of it (hits that come in, progress that moves): the browser then gives no click, because what was pressed is gone
let press = null;
addEventListener('pointerdown', e => { const b = e.button === 0 && e.pointerType === 'mouse' && e.target.closest && e.target.closest('button'); press = b ? { b, who: sameAs(b), x: e.clientX, y: e.clientY } : null; }, true);
addEventListener('pointerup', e => { const p = press; press = null; if (!p || p.b.isConnected || Math.hypot(e.clientX - p.x, e.clientY - p.y) > 8) return; const b = standsFor(p.who); if (b) b.click(); }, true);
const PAGES = { projects: () => dashHTML(), list: () => listHTML(), project: () => projectHTML(S.P), review: () => reviewHTML(), pins: () => pinsHTML(), watcher: () => watcherHTML(), log: () => logHTML(), settings: () => setPageHTML(), updates: () => updatesHTML(), help: () => helpHTML(), copy: () => copyHTML() };
let drawn = '', coming = 0;
function draw(keep_) {
  const box = scroller(), y = box.scrollTop, top = phone() ? 60 : 130, anchor = keep_ && $$('.row[data-id]', sheet).find(r => r.getBoundingClientRect().bottom > top), from = anchor && anchor.getBoundingClientRect().top;
  const folds = $$('details[data-fold]', sheet).filter(d => d.open).map(d => d.dataset.fold), page = PAGES[S.view];
  if (page) {
    const html = page();
    if (!keep_ || html !== drawn) {
      drawn = html; if (tipFor && sheet.contains(tipFor)) hideTip(); if (keep_) fill(sheet, html); else sheet.innerHTML = html; for (const f of folds) { const d = $(`details[data-fold="${f}"]`, sheet); if (d) d.open = true; }
      box.scrollTop = keep_ ? y : 0; const now = anchor && y > 0 && rowOf(anchor.dataset.id); if (now) box.scrollTop += now.getBoundingClientRect().top - from;
    }
  } else { drawn = ''; sheet.innerHTML = ''; }
  if (phone() && S.view === 'settings') { const nav = $('.setnav', sheet), on = nav && $('[aria-current=page]', nav); if (on) nav.scrollLeft = on.offsetLeft - (nav.clientWidth - on.offsetWidth) / 2; }
  frameParts(); drawActs(); watchRows(); drawWhen(); lightUp(); readWaiting();
}
// the menu, the bar and the words on the sky; every small globe on the page gets its picture
function frameParts() { drawRail(); drawWhere(); drawHome(); sky.adopt($$('canvas[data-globe]')); }
const nameOf = () => S.view === 'project' ? (S.from === 'map' ? 'in-' : '') + S.P.id : S.view === 'projects' ? '' : S.view === 'settings' ? 'set-' + S.set : S.view === 'list' ? 'list-' + S.bucket : S.view;
// where a project's globe is on the page at this moment, on its card or small in the menu: from there it flies to its place
function takeOff(id) {
  if (S.view === 'map' || RM) return null; const all = sky.cells.filter(c => c.g.id === id).map(c => [c, c.el.getBoundingClientRect()]).filter(([, b]) => b.width && b.bottom > 64 && b.top < innerHeight && b.right > 8), [c, b] = all.sort((a, b_) => b_[1].width - a[1].width)[0] || []; if (!c) return null;
  const at = sky.spot(c, b.width, b.height); return { x: b.left + at.x, y: b.top + at.y, R: at.R };
}
function go(view, o = {}) {
  const was = S.view, wasP = S.P, off = !onSky(), r = o.open && find(o.open), on = r && r.state !== 'waiting' && r.state !== 'deleted' ? r.id : null, moved = was !== view || (view === 'project' && wasP !== o.P), other = moved || S.wide !== !!o.wide, fly = view === 'project' && moved ? takeOff(o.P.id) : null; closeAll();
  Object.assign(S, { view, P: view === 'project' ? o.P : null, tab: o.tab || (r || o.kind || o.topic ? 'memories' : 'over'), kind: r && r.state === 'old' ? 'old' : o.kind || null, topic: o.topic || null, by: null, q: '', cq: o.cq || '', bin: !!(r && r.state === 'deleted'), open: on, near: on ? nearOf(r) : [], wide: !!o.wide, cut: !!o.wide, shut: false, from: o.wide && o.from || '', more: 60, shown: PAGE, edit: null, sure: null, lead: null, check: null, sort: null, link: null, chat: o.chat || null, only: o.only || '', bucket: o.bucket || S.bucket || 'perm' });
  if (view === 'log') Object.assign(S, { what: o.what || 'all', of: o.of || '' }); if (view === 'settings') S.set = o.set || S.set || firstSet(); if (view === 'project') S.last = o.P.id; S.ticked.clear(); TALK.key = '';
  stop(); if (S.T != null) timeTo(0); if (r && view === 'project') showRow(r);
  if (other) { sky.zoom = 1; scrollTo(0, 0); for (const g of sky.globes) { sky.light(g, null, null); g.goal = null; g.hold = false; g.hot = null; } if (onSky()) { if (fly) sky.from(o.P.id, fly, off); else if (off) sky.arrive = true; } drawHome(); frameUp(); }
  draw(); drawNames(); drawTopics(); if (view === 'map') { frameUp(); drawRule(); } const wh = $('#when'); if (other) { wh.classList.remove('late'); void wh.offsetWidth; wh.classList.add('late'); sheet.classList.remove('come'); void sheet.offsetWidth; sheet.classList.add('come'); clearTimeout(coming); coming = setTimeout(() => sheet.classList.remove('come'), 1000); }
  address();
  document.title = (S.P ? S.P.name : view === 'list' ? BUCKETS.find(b => b[0] === S.bucket)[1] : TITLES[view]) + ', Project Memory';
  if (r && view === 'project') { reveal(r.id); if (on) deepen(r); } else if (view !== 'map') sheet.focus({ preventScroll: true });
}
const address = () => { const name = nameOf(); if (location.hash.slice(1) !== name) { try { history.pushState(null, '', name ? '#' + name : location.pathname); } catch (e) { /* the address stays */ } } };
const showRow = r => { const i = listOf(r.P).indexOf(r); if (i >= S.shown) S.shown = i + 60; };
const closeAll = () => { drawer(false); shutPop(); hideTip(); $('#ask').hidden = true; asked++; };
const LISTS = ['project', 'review', 'log', 'pins', 'list'], seen = new Set(); let eye = null;
function watchRows() {
  if (eye) eye.disconnect(); seen.clear(); if (!LISTS.includes(S.view)) return;
  eye = new IntersectionObserver(es => { let end = false; for (const e of es) { if (e.target.id === 'tail') { end = end || e.isIntersecting; continue; } e.isIntersecting ? seen.add(e.target.dataset.id) : seen.delete(e.target.dataset.id); } lightUp(); hereOn(); if (end) { S.shown += PAGE * 2; draw(true); } }, { root: phone() ? null : sheet, rootMargin: '-130px 0px -10px' });
  $$('.row[data-id]', sheet).forEach(r => eye.observe(r)); const tail = $('#tail'); if (tail) eye.observe(tail);
}
// on the big globe the memories in view shine; a filter leaves the others dim
function lightUp() {
  const g = S.view === 'project' ? sky.focused : null; if (!g || !S.P) return; let only = null;
  if (S.tab === 'memories' && (S.kind || S.topic || S.by || S.q.trim()) && !S.bin) only = new Set([...listOf(S.P, true), ...listOf(S.P)].map(r => r.id)); else if (S.tab === 'rules') only = new Set(givenTo(S.P).map(r => r.id));
  sky.light(g, new Set([...seen, ...S.near]), only);
}
function point(id, turn) {      // the globe turns to a memory, and its star shines
  if (S.view !== 'project') return; const r = id && find(id), g = r && sky.get(r.P.id); for (const x of sky.globes) { x.hot = x === g ? id : null; x.dirty = true; x.hold = false; if (x !== g) x.goal = null; } if (!g) return;
  const n = g.byRec.get(id); if (turn && n && !(g.cut && g.cut.where.get(n))) { g.hold = true; g.faceTo(n.p, .5, sky.focused && !phone() ? .1 : .32); }
}
function reveal(id) { const row = rowOf(id); if (row) { const box = scroller(), y = row.getBoundingClientRect().top - (phone() ? innerHeight * .42 : 64 + 120); box.scrollBy({ top: y, behavior: RM ? 'auto' : 'smooth' }); } point(id, true); }
const SMALL = new Set('them they with from this that have been were will your more than when only into over what also ever once again each other their there these those which never every after before while still today people says goes does make makes made stand came come gets like very much most many keep about just back down'.split(' '));
// memories close to one, at once: the ones that share its rarer words, first in the same topic; the engine's own answer follows
function nearOf(r) {
  const words = t => new Set(low(t).split(/[^\p{L}\p{N}]+/u).filter(w => w.length > 3 && !SMALL.has(w))), mine = words((r.text + ' ' + r.why).slice(0, 900)), all = alive(r.P).filter(x => x !== r), own = new Map(), how = {}; if (!mine.size) return [];
  for (const x of all) { const w = words(x.text.slice(0, 400)); own.set(x, w); for (const y of w) if (mine.has(y)) how[y] = (how[y] || 0) + 1; }
  return all.map(x => { let k = 0; for (const w of own.get(x)) if (mine.has(w)) k += 1 / Math.sqrt(how[w]); if (k && x.topic === r.topic) k += .3; if (x.kind === 'decision' || x.kind === 'rule') k *= 1.3; return [k, x]; }).filter(x => x[0] > .3).sort((a, b) => b[0] - a[0] || b[1].at - a[1].at).slice(0, 12).reduce((out, x) => { if (out.length < 3 && !out.some(o => { const q = [...own.get(x[1])]; return q.filter(w => own.get(o).has(w)).length > q.length * .6; })) out.push(x[1]); return out; }, []).map(x => x.id);
}
function openRow(id) { const was = S.open, r = find(id); S.edit = S.sure = S.lead = null; S.open = was === id ? null : id; S.near = S.open ? nearOf(r) : []; lightUp(); for (const x of [was, id]) if (x) redrawRow(x); point(S.open, true); if (S.open) { chime(r); deepen(r); } }
function deepen(r) {            // what an open memory said before, and what is close to it by meaning
  full(r).then(() => { if (S.open === r.id && !S.edit) redrawRow(r.id); }).catch(() => {});
  if (r.state === 'ok' || r.state === 'done') api(`/api/nearby?project=${r.P.id}&kind=${r.rkind}&id=${encodeURIComponent(r.rid)}`).then(out => { const ids = (out.nearby || []).map(x => r.P.byRec.get(r.P.id + '/' + x.kind + '/' + x.id)).filter(x => x && x !== r && (x.state === 'ok' || x.state === 'done')).slice(0, 3).map(x => x.id); if (ids.length && S.open === r.id) { S.near = ids; if (!S.edit) redrawRow(r.id); lightUp(); } }).catch(() => {});
}
// what waits for an OK is shown with every word of it, before Accept can be clicked
function readWaiting() { if (S.view !== 'review' && !(S.view === 'project' && (S.tab === 'memories' || S.tab === 'over'))) return; for (const li of $$('.row[data-id]', sheet)) { const r = find(li.dataset.id); if (r && r.state === 'waiting' && !r.versions && !r.asking) { r.asking = true; full(r).then(() => { if (S.edit !== r.id) redrawRow(r.id); }).catch(() => {}).finally(() => { r.asking = false; }); } } }
function redrawRow(id) { const el = rowOf(id), r = find(id); if (!el || !r || el.classList.contains('ev')) return; const at_ = document.activeElement, was = el.contains(at_) && ['tick', 'words'].find(c => at_.classList.contains(c)), t = document.createElement('template'); drawn = ''; t.innerHTML = rowHTML(r); const fresh = t.content.firstElementChild; el.replaceWith(fresh); if (eye) eye.observe(fresh); if (S.edit === id) { const a = $('#words'); a.focus(); a.setSelectionRange(a.value.length, a.value.length); } else if (was) { const b = $('.' + was, fresh); if (b) b.focus({ preventScroll: true }); } }
function tickRow(r, on) { on ? S.ticked.add(r.id) : S.ticked.delete(r.id); drawn = ''; const row = rowOf(r.id); if (row) { row.classList.toggle('on', on); const t = $('.tick', row); if (t) t.setAttribute('aria-checked', on); } }
const tickable = () => S.view === 'review' ? PROJECTS.flatMap(waits).filter(r => r.P.writable) : S.view === 'pins' ? PROJECTS.flatMap(pinned).filter(r => r.P.writable && r.state !== 'old') : S.view === 'list' ? listRows().filter(r => r.P.writable) : !S.P || !S.P.writable ? [] : S.tab === 'rules' ? givenTo(S.P) : S.tab === 'over' ? waits(S.P) : S.kind === 'old' ? [] : (w => [...listOf(S.P, true), ...listOf(S.P)].filter(r => (r.state === 'waiting') === w))([...S.ticked].some(id => (find(id) || {}).state === 'waiting'));
function drawActs() {
  const box = $('#acts'); for (const id of S.ticked) if (!find(id)) S.ticked.delete(id); const k = S.ticked.size; sheet.classList.toggle('picking', !!k); if (!box) return; box.hidden = !k; if (!k) return;
  const rs = [...S.ticked].map(find), wait = rs.every(r => r.state === 'waiting'), tasks = rs.some(r => typeOf(r) === 'task'), all = tickable().length;
  box.innerHTML = `<span>${num(k)} ticked${all > k ? ` <button class="lnk" data-many="all">Tick all ${num(all)}</button>` : ''}</span>${S.bin ? '<button class="b go_" data-many="back">Put back</button>' : wait ? '<button class="b go_" data-many="yes">Accept</button><button class="b" data-many="no">Decline</button>' : `${tasks ? '<button class="b" data-many="done">Mark as done</button>' : ''}<button class="b go_" data-many="delete">Delete</button>`}<button class="b" data-many="none">Cancel</button>`;
}

// ------------------------------------------------------------------ the page's edge: when
function drawWhen() {
  const box = $('#when'), P = S.P, on = S.view === 'project' && P.ready && S.tab === 'memories' && !S.bin && !S.check && !S.chat && !S.wide && !phone() && P.records.length > 0; box.hidden = !on; if (!on) return;
  const list = listOf(P), h = box.clientHeight, old = P.records.reduce((m, r) => Math.max(m, daysBack(r.at)), 28), Y = d => 6 + d / old * (h - 16), D = {}; let out = ''; for (const r of list) { const d = daysBack(r.at); D[d] = (D[d] || 0) + 1; }
  const max = Math.max(1, ...Object.values(D)); for (const d in D) { const w = 3 + Math.sqrt(D[d] / max) * 13; out += `<rect x="${38 - w}" y="${Y(+d) - .75}" width="${w}" height="1.5"/>`; }
  for (let d = 0, last = -99; d <= old; d++) { const t = new Date(Date.now() - d * DAY); if (t.getDate() === 1 && Y(d) - last > 26) { out += `<text x="16" y="${Y(d) + 4}">${t.toLocaleDateString('en-GB', { month: 'short' })}</text>`; last = Y(d); } }
  $('svg', box).innerHTML = out + '<rect class="here_" x="18" y="0" width="20" height="4" rx="2"/>'; box._y = Y; box._old = old; hereOn();
}
function hereOn() { const box = $('#when'); if (box.hidden || !box._y) return; const top = $$('.row[data-id]', sheet).find(r => seen.has(r.dataset.id)), r = top && find(top.dataset.id); if (r) $('.here_', box).setAttribute('y', box._y(daysBack(r.at)) - 2); }
$('#when').addEventListener('pointerdown', e => {
  const box = $('#when'), to = ev => {
    const d = clamp((ev.clientY - box.getBoundingClientRect().top - 6) / (box.clientHeight - 16)) * box._old, list = listOf(S.P), i = list.findIndex(r => daysBack(r.at) >= d), r = list[i < 0 ? list.length - 1 : i]; if (!r) return;
    if (i >= S.shown - 20) { S.shown = i + PAGE; draw(true); } const row = rowOf(r.id); if (row) sheet.scrollTop += row.getBoundingClientRect().top - 190;
  };
  to(e); const up = () => { removeEventListener('pointermove', to); removeEventListener('pointerup', up); }; addEventListener('pointermove', to); addEventListener('pointerup', up);
});

// ------------------------------------------------------------------ changing memories; each change shows on the globe
let undo = null, tt = 0, again = 0, line = Promise.resolve(); S.busy = 0;
function toast(text, back) { const el = $('#toast'); undo = back || null; el.innerHTML = `<span>${esc(text)}</span>${back ? '<button>Undo</button>' : ''}`; el.hidden = true; void el.offsetWidth; el.hidden = false; clearTimeout(tt); tt = setTimeout(() => { el.hidden = true; undo = null; }, back ? 9000 : Math.max(4200, text.length * 62)); }
const keepOf = r => ({ text: r.text, more: r.more, state: r.state, status: r.status, always: r.always, goneAt: r.goneAt, goneBy: r.goneBy, gone: r.gone, hay: null });
function restate(r, action, content) {
  r.hay = null; if (action === 'edit') { r.text = content.summary; if (content.text !== undefined) r.more = content.text; return; } if (action === 'erase') { Object.assign(r, { state: 'old', gone: true, text: '', more: '', why: '' }); return; }
  r.state = stateOf(r.rkind, r.status); r.always = (r.rkind === 'decision' || r.rkind === 'constraint') && r.state === 'ok'; if (action === 'delete') Object.assign(r, { goneAt: Date.now(), goneBy: 'delete' });
}
// a click goes to the memory first and shows on the page and the globe after it was saved; clicks wait for each other
const change = (...a) => { const p = line.then(() => change_(...a)); line = p.catch(() => {}); return p; };
async function change_(rs, action, how = {}) {
  rs = rs.filter(r => r && r.P.writable && !r.gone); if (!rs.length) return false; S.busy++; busyBody(); const before = new Map(rs.map(r => [r, how.back ? how.back.get(r) : keepOf(r)])), by = new Map(), changed = [], refused = []; for (const r of rs) by.set(r.P, [...(by.get(r.P) || []), r]);
  let failed = null; try { for (const [, list] of by) { const out = await send(list, action, how.content); changed.push(...out.changed); refused.push(...out.refused); } } catch (e) { failed = e; } S.busy--; busyBody();
  if (failed && !changed.length) { if (failed.code !== 'CLOSED') toast(failed.message); refresh([...by.keys()]); return false; } if (failed) refused.push({ message: failed.message });
  if (S.open && changed.some(r => r.id === S.open) && !how.stay) { S.open = null; S.near = []; } S.lead = S.sure = null; EVENTS = null; drawn = '';
  for (const r of changed) { if (action === 'undo') Object.assign(r, before.get(r)); else restate(r, action, how.content); const g = sky.get(r.P.id); sky.flash(g, r, r.state === 'deleted' || r.state === 'old'); if (how.leave && !(S.view === 'pins')) { const el = rowOf(r.id); if (el) el.classList.add('gone'); } }
  for (const P of by.keys()) sky.redraw(sky.get(P.id)); for (const g of sky.globes) { g.hot = null; g.hold = false; } S.ticked.clear();
  const finish = () => { if (S.edit) return; draw(true); drawNames(); drawTopics(); if (how.show) for (const r of changed) { const el = rowOf(r.id); if (el) el.classList.add('new'); } }; how.leave && !RM ? setTimeout(finish, 400) : finish();
  const n = changed.length, words = n && how.say ? how.say(n) : '', back = action === 'undo' || action === 'erase' ? null : () => { if (how.onUndo) how.onUndo(); change(changed, 'undo', { back: before, say: () => 'Undone.' }); };
  if (refused.length) toast(`${words ? words + ' ' : ''}${refused.length === 1 ? 'One was' : num(refused.length) + ' were'} left alone: ${refused[0].message}`, n ? back : null); else if (words) toast(words, back);
  clearTimeout(again); again = setTimeout(() => refresh([...by.keys()]), 1500); return n > 0;
}
const drop = (rs, o = {}) => change(rs, 'delete', { leave: 1, say: n => n === 1 ? `Deleted. You can put it back for ${KEPT_DAYS} days.` : `${num(n)} deleted. You can put them back for ${KEPT_DAYS} days.`, ...o });
const ACT = {
  yes: async rs => { const cut = rs.filter(r => !r.versions); if (cut.length) { try { for (const r of cut) await full(r); } catch (e) { return toast(e.message); } if (cut.some(r => r.versions[0].summary !== r.text)) { cut.forEach(r => redrawRow(r.id)); return toast('There is more to it than was shown. Read it, then accept it.'); } } return change(rs, 'accept', { leave: S.view === 'review' || S.tab === 'over', show: 1, say: n => n === 1 ? 'Accepted. Every new chat gets it from now on.' : `${num(n)} accepted. Every new chat gets them from now on.` }); },
  no: rs => change(rs, 'decline', { leave: 1, say: n => n === 1 ? 'Declined. No chat will use it.' : `${num(n)} declined.` }),
  done: rs => change(rs.filter(r => typeOf(r) === 'task'), 'done', { leave: S.view === 'list', say: n => n === 1 ? 'Done.' : `${num(n)} marked as done.` }), undone: rs => change(rs, 'reopen', { say: () => 'Open again.' }), delete: rs => drop(rs),
  back: rs => change(rs, 'restore', { leave: 1, say: n => n === 1 ? 'It’s back.' : `${num(n)} are back.` }), erase: rs => change(rs, 'erase', { leave: 1, say: n => n === 1 ? 'Erased for good.' : `${num(n)} erased for good.` }),
};
// anything new in the projects is read every half minute, and right after a click; the place on the page stays
let reading = null, turn = 0; const settling = () => S.view === 'settings' || S.view === 'project' && S.tab === 'settings';
function refresh(list = []) {
  if (SESSION.closed || S.loading) return Promise.resolve(); if (reading) return list.length ? reading.then(() => refresh(list)) : reading; const known = new Map(PROJECTS.map(P => [P, P.ready && P.byRec.size ? new Set(P.byRec.keys()) : null]));
  reading = readAll(P => { if (!P) return; sky.refresh(sky.get(P.id)); const was = known.get(P); if (was) for (const r of P.records.filter(r => !was.has(r.id) && (r.state === 'ok' || r.state === 'waiting')).slice(0, 6)) if (RM) sky.flash(sky.get(P.id), r); else SHOTS.push({ P, id: r.id, t0: performance.now() + SHOTS.length * 380 }); }, list).then(fresh => {
    if (S.open && !find(S.open)) S.open = null; if (fresh.length) { EVENTS = null; drawNames(); if (S.view === 'map') drawRule(); if (S.P && fresh.includes(S.P)) { drawTopics(); if (S.tab === 'chats' && !S.cq) loadChats(S.P, '', true); if (S.P.catchUp && S.P.catchUp.run && S.P.catchUp.run.state === 'running') pollSort(S.P); } }
    if (S.view !== 'map' && quiet() && !settling() && (S.view === 'projects' || fresh.length && (S.view !== 'project' || fresh.includes(S.P)))) draw(true); else { if (S.view === 'map') drawNames(); frameParts(); lightUp(); }
  }).catch(e => { if (e.code !== 'CLOSED') console.warn(e.message); }).finally(() => { reading = null; });
  return reading;
}
setInterval(() => { if (document.hidden) return; turn++; refresh(); if ((S.view === 'watcher' || turn % 4 === 0) && !WAT.busy && !SESSION.closed) api('/api/watcher-board').then(out => { WAT.data = out; if ((S.view === 'watcher' || S.view === 'projects') && quiet()) draw(true); else frameParts(); }).catch(() => {}); }, 30000);

// ------------------------------------------------------------------ find anything: the words at once; a moment later what is alike in meaning, and what was said in kept chats
let hits = [], also = [], said = [], at = 0, asked = 0, askT = 0, finding = false;
const PLACES = [...MENU, ...LOW].map(([v, t]) => ({ go: v, t, words: { projects: 'dashboard buckets overview', map: 'globes sky time', review: 'accept decline waiting ok', watcher: 'warnings problems checks', log: 'events what happened', settings: 'sliders switches options controls preferences night day', updates: 'version what is new', help: 'words marks how' }[v] }));
function askFor(q) {
  const w = low(q.trim()), words = w.split(/\s+/).filter(Boolean); hits = []; also = []; said = []; finding = false; clearTimeout(askT); asked++;
  if (!w) for (const [P] of tree()) hits.push({ P, face: 1, t: P.name, s: many(total(P), 'memory', 'memories') });
  else {
    for (const x of PLACES) if (low(x.t).startsWith(w) || w.length > 3 && low(x.words).split(' ').some(y => y.startsWith(w))) hits.push({ go: x.go, t: x.t, s: 'Page', k: 98 });
    for (const P of PROJECTS) if (low(P.name).includes(w)) hits.push({ P, face: 1, t: P.name, s: 'Project', k: 99 }, ...(P.writable && P.ready ? [{ P, set: 1, t: `Settings of ${P.name}`, s: 'Settings', k: 97 }] : []));
    for (const r of ALL()) { if (r.state === 'deleted' || r.state === 'old') continue; const s = hay(r); if (words.every(x => s.includes(x))) hits.push({ r, P: r.P, t: r.text, s: r.P.name, k: (low(r.text).includes(w) ? 2 : 0) + (r.kind === 'decision' || r.kind === 'rule' ? 1 : 0) + r.at / 1e14 }); }
    hits.sort((a, b) => b.k - a.k); hits = hits.slice(0, 40); if (w.length > 3) { finding = true; askT = setTimeout(() => alike(q.trim(), asked), 600); }
  }
  at = 0; drawHits(q);
}
async function alike(q, token) {
  const left = PROJECTS.filter(P => !NO_PAGE.has(P.state) && P.ready), more = P => P.state === 'here' && (P.family || {}).sharing !== 'private';
  const ask = async P => {
    if (P.copy && P.copy.keeps) { const c = await api(`/api/chats?project=${P.id}&words=${encodeURIComponent(q)}`).catch(() => null); if (token !== asked) return; for (const x of ((c && c.chats) || []).slice(0, 3)) said.push({ c: x, P, t: x.line || x.title, s: P.name }); if (said.length) drawHits(q); }
    if (!more(P)) return; const out = await api('/api/search-project', { project: P.id, query: q }), data = (out.result && out.result.ok && out.result.data) || {}; if (token !== asked) return;
    for (const x of data.relevant || []) { const r = P.byRec.get(P.id + '/' + x.kind + '/' + x.id); if (r && (r.state === 'ok' || r.state === 'done' || r.state === 'waiting') && !hits.some(h => h.r === r) && !also.some(h => h.r === r)) also.push({ r, P, t: r.text, s: P.name }); } drawHits(q);
  };
  const work = async () => { while (left.length && token === asked) { try { await ask(left.shift()); } catch (e) { if (e.code === 'CLOSED') return; } } };
  await Promise.all([work(), work()]); if (token === asked) { finding = false; drawHits(q); }
}
const found = () => [...hits, ...said, ...also];
function drawHits(q) {
  const w = q.trim(), list = found(); at = clamp(at, 0, Math.max(0, list.length - 1)); let i = 0; const one = x => `<li><button type="button" data-hit="${i}" class="${i++ === at ? 'at' : ''}">${x.r ? gl(typeOf(x.r)) : x.go ? icon(x.go, 18) : x.set ? icon('settings', 18) : x.c ? icon('chat', 18) : face(x.P.id, 24)}<span>${w ? hit(x.t, x.t.toLowerCase().includes(w.toLowerCase()) ? w : w.split(/\s+/)[0]) : esc(x.t)}</span><small>${esc(x.s)}</small></button></li>`, set = (label, xs) => xs.length ? `<li class="lab">${label}</li>${xs.map(one).join('')}` : '';
  $('#ask ol').innerHTML = hits.map(one).join('') + set('Said in your chats', said) + set('Alike in meaning', also) + (finding ? '<li class="lab">Looking for what means the same…</li>' : '') || '<li class="none">Nothing in any project says that.</li>'; sky.adopt($$('canvas[data-globe]'));
}
let askBack = null;      // where the keyboard was: Escape gives it back
function openAsk() { drawer(false); shutPop(); hideTip(); if ($('#ask').hidden) askBack = document.activeElement; $('#ask').hidden = false; $('#askq').value = ''; askFor(''); $('#askq').focus(); }
function goHit(x) { if (!x) return; const q = $('#askq').value.trim(); closeAll(); if (x.go) return go(x.go); if (x.set) return go('settings', { set: x.P.id }); if (x.c) return go('project', { P: x.P, tab: 'chats', cq: q, chat: x.c.chat_key }); go('project', { P: x.P, open: x.r && x.r.id }); }

// ------------------------------------------------------------------ hands
// large, with the planet open unless the person closed it; back on the page the globe is whole again, unless one of its points was opened
function setWide(on, asIs) { S.wide = on; if (on) S.cut = S.cut || !S.shut; else if (!asIs) S.cut = false; S.from = ''; drawWhere(); address(); sky.zoom = 1; scrollTo(0, 0); drawHome(); frameUp(); drawTopics(); drawWhen(); point(on ? null : S.open, true); if (!on) draw(true); }
async function fam(P, body, say) { try { const out = await api('/api/family', { project: P.id, ...body }); P.family = out.family || P.family; S.link = null; toast(say); settingsNow(); refresh([P]); } catch (e) { toast(e.message); S.link = null; settingsNow(); } }
async function forget(P, body, say) {      // one message, one chat or all of a project's kept chats; "For all my projects" passes over a project that forgot them all
  S.sure = null; const one = body.scope === 'exchange', c = TALK.data;
  try {
    const out = await api('/api/chat-copy-forget', { project: P.id, confirm: true, ...body }); toast(out.forgotten ? say : 'There was nothing left to forget.');
    if (one && c && TALK.data === c) { c.items = c.items.filter(x => x.exchange !== body.exchange); c.exchanges -= out.forgotten; if (!c.items.length) { TALK.key = ''; if (!c.more) S.chat = null; } }
    else { S.chat = null; TALK.key = ''; } if (body.scope === 'everything') keep('broughtIn', P.id, true);
  } catch (e) { toast(e.message); }
  CH.key = ''; if (S.P === P) draw(!!S.chat); else settingsNow(); refresh([P]);
}
async function openSetup(page) { try { await api('/api/open-setup', { page }); toast('Project Memory Setup is opening.'); } catch (e) { toast(e.message); } }
async function askSort(P) { S.sort = { P, state: 'asking' }; chatsNow(); try { const out = (await api(`/api/catch-up-status?project=${P.id}&plan=1`)).catch_up; P.catchUp = out; if (S.sort && S.sort.P === P) S.sort = { P, state: 'plan', plan: out.plan || {}, app: (out.plan || {}).app }; } catch (e) { if (S.sort && S.sort.P === P) S.sort = { P, state: 'plan', plan: { can: false, reason: e.message } }; } chatsNow(); }
async function startSort(P) { const s = S.sort; if (!s || s.busy) return; s.busy = true; chatsNow(); try { P.catchUp = (await api('/api/catch-up-start', { project: P.id, confirm: true, app: s.app || undefined })).catch_up; S.sort = null; toast('Started. What it wants to keep as a rule waits for you in Review.'); pollSort(P); } catch (e) { S.sort = { P, state: 'plan', plan: { can: false, reason: e.message } }; } chatsNow(); }
function watchDo(d) {
  const all = d.i != null ? d.i.split(',').map(i => WAT.data.flags[+i]) : [], f = all[0], k = d.wat; WAT.said = '';
  if (k === 'check') loadWatcher('/api/watcher-check', {}); else if (k === 'reseal') loadWatcher('/api/watcher-reseal', {});
  else if (k === 'fine') (async () => { let o; for (const x of all) o = await loadWatcher('/api/watcher-false-alarm', { project: x.project, app: x.app, rule: x.rule, chat: x.chat || null }); if (o) toast('Fine. It won’t mention this one again.'); })();
  else if (k === 'undo') { const l = WAT.data.limits[+d.i]; loadWatcher('/api/watcher-undo', { project: l.project, limit: l.limit }); }
  else if (k === 'fix') { const P = byId(f.project); if (d.fix.startsWith('page:')) return openSetup(d.fix.slice(5)); if (d.fix.startsWith('to:')) return P && (d.fix === 'to:rules' ? go('project', { P, tab: 'rules' }) : go('settings', { set: P.id })); loadWatcher('/api/watcher-fix', { project: f.project, fix: d.fix }).then(o => { if (o) toast(o.fixed && o.fixed.started ? 'Started. It looks again within a minute.' : 'Not started: the work may be running already, or background work is switched off for this project.'); }); }
  else if (k === 'export') api('/api/watcher-export').then(o => { download(JSON.stringify(o.export, null, 2), 'application/json', 'project-memory-watcher-export.json'); toast('Saved where your browser puts downloads.'); }).catch(e => toast(e.message));
}
const copyText = (text, say) => { const no = () => toast('Your browser did not let it be copied.'); try { navigator.clipboard.writeText(text).then(() => toast(say), no); } catch (x) { no(); } };
const again_ = sel => { const b = $(sel, sheet); if (b) b.focus({ preventScroll: true }); };      // the button that was clicked keeps the keyboard after the page was drawn anew
const look = o => { Object.assign(S, { bin: false, open: null, shown: PAGE, ...o }); S.ticked.clear(); draw(true); };
// a bucket of one project, or of all of them: the list behind the number
function openBucket(key, P) {
  if (key === 'point') return go('log', { what: 'point', of: P ? P.id : '' }); if (key === 'ok') return go('review'); if (!P) return go('list', { bucket: key });
  if (S.view === 'project' && S.P === P) { S.tab = 'memories'; look({ kind: key === 'work' ? 'task' : 'perm', topic: null, by: null, q: '' }); drawTopics(); return again_('[data-tab="memories"]'); } go('project', { P, kind: key === 'work' ? 'task' : 'perm' });
}
// a layer of the open planet: the list behind its number
function openLayer(k, P) {
  if (k === 'point') return openBucket('point', P); go('project', { P, tab: k === 'core' ? 'rules' : k === 'haze' ? 'chats' : 'memories', kind: k === 'perm' ? 'perm' : null });
  if (k === 'haze') { const b = $('[data-act="sort"]', sheet); if (b) b.scrollIntoView({ block: 'center' }); }
}
// a checkpoint, told where it lies: how far the work was, and what came next. Clicked, it stays and leads to History
const pointHTML = (cp, more) => `<b>${esc((cp.title || 'The work was kept safe').slice(0, more ? 300 : 200))}</b>${more && cp.next ? `<p><i>Next:</i> ${esc(cp.next)}</p>` : ''}<small>Checkpoint, ${when(cp.created_ms)}${APPS[appOf(cp.app)] ? ', ' + APPS[appOf(cp.app)] : ''}</small>${more ? `<button class="b" data-cp="${esc(cp.id)}">See it in History</button>` : ''}`;
function toPoint(P, cp) {
  go('log', { what: 'point', of: P.id }); const i = logList().findIndex(e => e.at === cp.created_ms); if (i < 0) return; if (i >= S.more) { S.more = i + 20; draw(true); }
  const row = $$('.row', sheet)[i]; if (row) { row.scrollIntoView({ block: 'center' }); row.classList.add('here'); setTimeout(() => row.classList.remove('here'), 2600); }
}
function paperTo(on) { night(on); setLayer('day', !on); hideTip(); if (S.view === 'settings') settingsNow(); }
document.addEventListener('click', e => {
  const q = s => e.target.closest(s), el = q('button') || q('[data-p]'); if (popBy && !q('#pop') && !popBy.contains(e.target)) shutPop();
  if (e.target.id === 'scrim') return drawer(false); if (e.target.id === 'ask') { $('#ask').hidden = true; asked++; return; } if (e.target.id === 'hand') return closeHand(); if (!el || el.disabled) return;
  const d = el.dataset, row = q('.row'), r = row && row.dataset.id && find(row.dataset.id), P = d.of && byId(d.of) || here();
  if (d.pop) return openPop(el, POPS[d.pop](P)); if (q('#pop')) shutPop(); if (el.closest('#rail')) { hideTip(); drawer(false); }
  if (d.go) return go(d.go); if (d.hit) return goHit(found()[+d.hit]); if (d.log) return go('log', { what: 'all', of: d.log }); if (d.histo) return go('log', { what: d.histo }); if (d.hist) { S.of = S.of === d.hist ? '' : d.hist; S.more = 60; return draw(true); } if (d.kindby) { look({ by: d.kindby, kind: null, topic: null, q: '', tab: 'memories' }); return drawTopics(); } if (d.rules || d.before) return go('project', { P: byId(d.rules || d.before), tab: d.rules ? 'rules' : 'chats' }); if (d.setup) return openSetup(d.setup);
  if (d.set) return S.view === 'settings' ? openSet(d.set) : go('settings', { set: d.set }); if (d.bucket) return openBucket(d.bucket, P); if (d.pack) return openHand(byId(d.pack)); if (d.p) return go('project', { P: byId(d.p) });
  if (el.id === 'find') return openAsk(); if (el.id === 'more') return drawer(true); if (el.classList.contains('paper')) return paperTo(root.dataset.paper !== 'night');
  if (el.id === 'play') return play(); if (q('#toast')) { const back = undo; undo = null; $('#toast').hidden = true; if (back) back(); return; }
  if (d.topic) { const fromPage = !!q('#sheet'), t = sky.focused && sky.focused.topics.find(x => x.name === d.topic); if (!t || S.edit) return; Object.assign(S, { topic: S.topic === d.topic ? null : d.topic, tab: 'memories', bin: false, check: null, chat: null, shown: PAGE }); if (S.topic) { sky.focused.hold = true; sky.focused.faceTo(t.c, phone() ? 0 : .3, phone() ? .3 : .05); } else sky.focused.hold = false; S.ticked.clear(); if (S.wide) setWide(false); draw(fromPage); return drawTopics(); }
  if (d.near) { const x = find(d.near); if (!x) return; if (S.view !== 'project' || S.P !== x.P) return go('project', { P: x.P, open: x.id }); Object.assign(S, { open: x.id, near: nearOf(x), kind: x.state === 'old' ? 'old' : null, topic: null, by: null, q: '', bin: false, tab: 'memories' }); showRow(x); draw(true); drawTopics(); reveal(x.id); return deepen(x); }
  if (d.what) { S.what = d.what; S.more = 60; draw(true); return again_(`[data-what="${d.what}"]`); } if (d.lay) { setLayer('table', d.lay === 'table'); draw(true); return again_(`[data-lay="${d.lay}"]`); } if (d.order) { setOrder(d.order); return again_(`[data-order="${d.order}"]`); }
  if (el.id === 'wide') return setWide(!S.wide); if (el.id === 'cut') { S.cut = !S.cut; S.shut = !S.cut; frameUp(); drawHome(); return drawTopics(); }
  if (d.layer) return openLayer(d.layer, S.P); if (d.lead) { const a = sky.focused && sky.focused.cut && sky.focused.cut.aims[LAYER_OF[d.lead]], b = el.getBoundingClientRect(); return a && openStar(a.m, b.left + b.width / 2, b.bottom - 12); } if (d.cp) { const cp = S.P && S.P.points.find(x => x.id === d.cp); return cp && toPoint(S.P, cp); } if (d.net) { sky.web = d.net; uiSet('web', d.net); $$('[data-net]').forEach(b => b.setAttribute('aria-pressed', b.dataset.net === d.net)); return; } if (d.zoom) { sky.zoom = clamp(sky.zoom * +d.zoom, .7, 3.4); return; } if (el.id === 'music') return music(!AUD.on); if (d.paper) return paperTo(d.paper === 'night');
  if (d.kind) { look({ kind: S.kind === d.kind || d.kind === 'all' ? null : d.kind }); return again_(`[data-kind="${d.kind}"]`); }
  if (d.tab) { Object.assign(S, { tab: d.tab, kind: null, topic: null, by: null, q: '', cq: '', bin: false, open: null, near: [], edit: null, sure: null, sort: null, link: null, chat: null, shown: PAGE }); S.ticked.clear(); point(null); draw(true); drawTopics(); scroller().scrollTop = Math.min(scroller().scrollTop, phone() ? innerHeight * .4 : 96); return again_(`[role=tab][data-tab="${d.tab}"]`); }
  if (d.wipe) { S.sure = 'm' + d.wipe; draw(true); return again_('[data-act="forgetone"]'); } if (d.chat) { S.chat = d.chat; S.sure = null; return draw(); } if (d.sortapp) { S.sort.app = d.sortapp; return chatsNow(); }
  if (d.switch) return setTo(P, { [d.switch]: el.getAttribute('aria-checked') !== 'true' }); if (d.key) return setTo(P, { [d.key]: JSON.parse(d.val) });
  if (d.copy) { const on = !(P.copy && P.copy.keeps); return void answerCopy({ [P.id]: on }, on ? 'From the next message on, its chats are kept.' : 'Nothing new is kept. What was kept stays until you forget it, and no chat reads it.').then(() => { CH.key = ''; settling() ? settingsNow() : chatsNow(); }); }
  if (d.fam) return fam(P, { action: d.fam, other: d.other, mode: d.mode, link: d.link }, { allow: d.mode === 'once' ? 'Allowed once, within a day.' : 'Allowed for these two projects.', dismiss: 'Not allowed. Nothing was read.', revoke: 'Taken back. It asks first again.', unlink: 'Unlinked.', separate: 'It is kept separate now.', share: 'They can look things up in each other again.' }[d.fam]);
  if (d.wat) return watchDo(d); if (d.watch) { const on = el.getAttribute('aria-checked') !== 'true', [k, id] = d.watch.split(':'); return void loadWatcher('/api/watcher-settings', { changes: k === 'rule' ? { rules: { [id]: on } } : k === 'project' ? { projects: { [id]: on } } : { [k]: on } }); }
  if (d.eve) return eveTo({ [d.eve]: d.eve === 'on' ? el.getAttribute('aria-checked') !== 'true' : d.eve === 'app' ? d.val : +d.val }); if (d.away) { keep('later', d.away, true); return draw(true); }
  if (d.pair) { const x = S.pairs[+d.pair]; if (d.keep === 'both') { keep('pairsKept', pairKey(x.P, x.p), true); draw(true); return toast('Kept, both of them.'); } return void drop([d.keep === 'a' ? x.b : x.a], { say: () => 'Kept that one. The other is in Recently deleted.' }); }
  if (d.many) { if (d.many === 'none') { for (const id of [...S.ticked]) tickRow(find(id), false); return drawActs(); } if (d.many === 'all') { for (const x of tickable()) tickRow(x, true); return drawActs(); } return void ACT[d.many]([...S.ticked].map(find)); }
  if (el.classList.contains('tick') && r) { const on = !S.ticked.has(r.id); if (on && [...S.ticked].some(id => (find(id).state === 'waiting') !== (r.state === 'waiting') || find(id).P !== r.P && S.view === 'project')) for (const id of [...S.ticked]) tickRow(find(id), false); tickRow(r, on); return drawActs(); }
  if (row && row.classList.contains('ev')) return r ? go('project', { P: r.P, open: r.id }) : 0;
  if (el.classList.contains('words') && r) return r.state === 'waiting' || r.state === 'deleted' ? point(r.id, true) : openRow(r.id);
  if (d.do && r) {
    if (d.do === 'edit') return void full(r).then(() => { S.edit = r.id; redrawRow(r.id); }).catch(x => toast(x.message)); if (d.do === 'stop') { S.edit = null; return redrawRow(r.id); }
    if (d.do === 'save') { const v = $('#words').value.trim(), t = $('#longer') ? $('#longer').value.trim() : undefined, was = r.versions[0]; if (!v) return toast('It needs at least a few words.'); S.edit = null; if (v === was.summary.trim() && (t === undefined || t === (was.text || '').trim())) return redrawRow(r.id); el.disabled = true; return void change([r], 'edit', { content: { summary: v, ...(t === undefined ? {} : { text: t }) }, stay: 1, say: () => 'Corrected. Chats get the new words from now on.' }).then(ok => { if (ok && S.open === r.id) deepen(r); else redrawRow(r.id); }); }
    if (d.do === 'later') { keep('later', r.id, true); draw(true); return toast(S.view === 'review' ? 'Moved to the end of the list.' : 'It still waits for you, here and in Review.'); }
    if (d.do === 'pin') { const on = !kept('pins', r.id); keep('pins', r.id, on); S.view === 'pins' ? draw(true) : redrawRow(r.id); return toast(on ? 'Pinned. The project’s memories have a button that leads back to it.' : 'Not pinned any more.'); }
    if (d.do === 'ask') return copyText(`What do we know about this, and is it still true? “${r.text}”`, 'Question copied. Paste it into Claude Code or Codex.');
    if (d.do === 'sure') { S.sure = r.id; return redrawRow(r.id); } if (d.do === 'calm') { S.sure = null; return redrawRow(r.id); } return void ACT[d.do]([r]);
  }
  const act = d.act; if (!act) return;
  if (act === 'sound') return music(!AUD.on); if (act === 'biglog') { S.big = !S.big; return draw(true); } if (act === 'clear') { look({ kind: null, topic: null, by: null, q: '', only: '' }); if (sky.focused) sky.focused.hold = false; drawTopics(); } else if (act === 'bin') { S.bin = true; S.open = null; S.ticked.clear(); draw(); }
  else if (act === 'fold') { setLayer('fold', !folded()); hideTip(); frameUp(260); draw(true); if (S.view === 'map') drawRule(); } else if (act === 'folder') copyText(P.folder, 'Copied where its folder is.'); else if (act === 'tomap') { go('map'); sky.near = sky.get(P.id); setTimeout(() => { sky.near = null; }, 2600); }
  else if (act === 'check') { S.check = { list: givenTo(P).sort((a, b) => a.at - b.at), i: 0, said: {} }; draw(); step(); } else if (act === 'uncheck') { S.check = null; S.tab = 'rules'; point(null); draw(); } else if (act === 'unchat') { S.chat = null; S.sure = null; draw(); } else if (act === 'big') { S.big = !S.big; draw(true); }
  else if (['keep', 'drop', 'skip'].includes(act)) answer(act); else if (act === 'more') { S.more += 100; draw(true); } else if (act === 'savecopy') { const c = Object.fromEntries(askCopy().map(x => [x.id, COPY[x.id] !== false])); answerCopy(c, Object.values(c).some(Boolean) ? 'Saved. What is said from the next message on is kept.' : 'Saved. No project keeps a copy.').then(ok => { if (ok) go('projects'); }); }
  else if (act === 'older') { const c = TALK.data; api(`/api/chat?project=${P.id}&chat=${encodeURIComponent(S.chat)}&before=${c.items[0].exchange || c.items[0].n || ''}`).then(o => { const y = sheet.scrollHeight - sheet.scrollTop; TALK.data = { ...c, items: [...o.chat.items, ...c.items], more: o.chat.more }; draw(true); sheet.scrollTop = sheet.scrollHeight - y; }).catch(x => toast(x.message)); }
  else if (act === 'sureforget') { S.sure = 'chat'; draw(true); } else if (act === 'sureall') { S.sure = 'copy'; settingsNow(); } else if (act === 'calm') { S.sure = null; settling() ? settingsNow() : draw(true); } else if (act === 'forget') forget(P, { scope: 'chat', chat_key: S.chat }, 'Forgotten. The memories it led to stay.'); else if (act === 'forgetone') forget(P, { scope: 'exchange', exchange: +S.sure.slice(1) }, 'Forgotten. The memories it led to stay.'); else if (act === 'forgetall') forget(P, { scope: 'everything' }, 'Forgotten. The memories they led to stay.');
  else if (act === 'sort') askSort(P); else if (act === 'nosort') { S.sort = null; chatsNow(); } else if (act === 'dosort') startSort(P); else if (act === 'stopsort') { el.disabled = true; api('/api/catch-up-stop', { project: P.id }).then(o => { P.catchUp = o.catch_up; chatsNow(); }).catch(x => toast(x.message)); } else if (act === 'seenrun') { S.seenRun = P.catchUp.run.started_ms; chatsNow(); }
  else if (act === 'askearly') { EARLY[P.id].ask = true; chatsNow(); again_('[data-act="doearly"]'); } else if (act === 'noearly') { EARLY[P.id].ask = false; chatsNow(); } else if (act === 'doearly') bringEarlier(P); else if (act === 'allearly') bringEverywhere(P); else if (act === 'allseen') { EVERY.done = false; chatsNow(); }
  else if (act === 'stopearly') { const Q = EVERY.on ? EVERY.list[EVERY.i] : P; el.disabled = true; EVERY.halt = true; api('/api/earlier-chats-stop', { project: Q.id }).then(o => { EARLY[Q.id].run = o.earlier; chatsNow(); }).catch(x => toast(x.message)); }
  else if (act === 'seenearly') { const x = EARLY[P.id].run; EARLY[P.id].seen = x.started_ms; if (x.state === 'done') keep('broughtIn', P.id, true); chatsNow(); }
  else if (act === 'dolink') { const l = S.link; fam(P, { action: 'link', other: l.other, as: l.as }, `Linked: ${l.child} belongs to ${l.parent} now.`); } else if (act === 'nolink') { S.link = null; settingsNow(); }
  else if (act === 'resetset') api('/api/settings-reset', { confirm: true }).then(() => { SET.pid = ''; settingsNow(); toast('Started again with the normal values. The old file is kept beside it.'); }).catch(x => toast(x.message));
  else if (act === 'unhand') closeHand(); else if (act === 'savemd') saveHand(true); else if (act === 'savehtml') saveHand(false);
});
document.addEventListener('change', e => {
  const t = e.target, d = t.dataset || {}; if (d.choose) COPY[d.choose] = t.checked;
  if (d.part) { HAND.picked = HAND.picked || new Set(); t.checked ? HAND.picked.add(d.part) : HAND.picked.delete(d.part); makeHand(); } if (d.leave) { t.checked ? HAND.keep.delete(d.leave) : HAND.keep.add(d.leave); makeHand(); }
  if (d.pick) { t.blur(); if (d.pick === 'order') setOrder(t.value); else if (d.pick === 'topic') { look({ topic: t.value || null }); drawTopics(); } else if (d.pick === 'by') look({ by: t.value || null }); else if (d.pick.startsWith('eve-')) eveTo({ [d.pick.slice(4)]: +t.value }); else if (d.pick === 'only') look({ only: t.value }); else if (d.pick === 'of') { S.of = t.value; S.more = 60; draw(true); } }
  if (d.slide) setTo(here(), { [d.slide]: +t.value });
  if ((t.id === 'parent' || t.id === 'child') && t.value) { const P = here(), name = t.selectedOptions[0].textContent, as = t.id; S.link = { P, other: t.value, as, child: as === 'parent' ? P.name : name, parent: as === 'parent' ? name : P.name }; settingsNow(); again_('[data-act="dolink"]'); }
});
function closeHand() { HAND.P = null; HAND.pack = null; HAND.seq++; drawHand(); }
function music(on) { if (on && !audioStart()) return toast('This browser can’t play it.'); AUD.on = on; uiSet('mapSound', on); $('#music').setAttribute('aria-pressed', on); $('#vol').hidden = !on; if (S.view === 'settings') settingsNow(); }
function step() { const c = S.check, r = c && c.list[c.i]; point(r && r.id, true); if (r && !r.versions) full(r).then(() => { if (S.check === c && c.list[c.i] === r) draw(true); }).catch(() => {}); }
function answer(a) {
  const c = S.check, r = c && c.list[c.i]; if (!r || c.busy) return; const on = () => { c.busy = false; if (S.check !== c) return; c.said[r.id] = a === 'drop' ? 'd' : a === 'keep' ? 'k' : 'n'; c.i++; draw(); step(); };
  if (a !== 'drop') { sky.flash(sky.get(r.P.id), r); return on(); } c.busy = true; drop([r], { leave: 0, stay: 1, say: () => 'Dropped. No new chat gets it.', onUndo: () => { delete c.said[r.id]; if (S.check === c) c.i = Math.max(0, c.list.indexOf(r)); } }).then(ok => ok ? on() : c.busy = false);
}
let slow = 0;
document.addEventListener('input', e => {
  const t = e.target; if (t.id === 'askq') return askFor(t.value); if (t.id === 'vol' || t.id === 'loud') { uiSet('mapVolume', +t.value); $('#vol').value = t.value; if (t.id === 'loud') slideSays(t); if (AUD.ac && AUD.plays) AUD.master.gain.setTargetAtTime(loud(), AUD.ac.currentTime, .1); return; }
  if (t.dataset.slide) return slideSays(t); if (t.id !== 'look') return;
  const chats = S.view === 'project' && S.tab === 'chats', v = t.value; chats ? S.cq = v : S.q = v; clearTimeout(slow); slow = setTimeout(() => { if (!$('#body')) return; S.shown = PAGE; if (chats) return chatsNow(); S.ticked.clear(); drawn = ''; $('#body').innerHTML = S.view === 'list' ? listBody() : S.view === 'log' ? logBody() : memoriesHTML(S.P); watchRows(); drawWhen(); lightUp(); drawActs(); readWaiting(); }, chats ? 250 : 90);
});
let mx = -1, my = -1, rest = 0;
document.addEventListener('mousemove', e => {
  if (phone() || e.clientX === mx && e.clientY === my) return; const first = mx < 0; mx = e.clientX; my = e.clientY; if (e.target !== cv) tipAt(e.target); const card = e.target.closest && e.target.closest('.proj'); if (sky.offstage) sky.near = card ? sky.get(card.dataset.p) : null;
  if (first && !e.target.closest('.row')) return; const row = e.target.closest('.row'), id = row ? row.dataset.id || null : null; if (id === S.lead) return; S.lead = id; clearTimeout(rest); rest = setTimeout(() => { const r = S.lead && find(S.lead); if (S.check) return; r && r.state !== 'deleted' && r.state !== 'old' ? point(r.id, true) : point(S.open, true); }, id ? 90 : 400);
});
document.addEventListener('focusin', e => { if (e.target.dataset && e.target.dataset.tip && e.target.matches(':focus-visible')) tipAt(e.target); }); document.addEventListener('focusout', () => { if (tipFor) hideTip(); }); document.addEventListener('scroll', () => { if (tipFor) hideTip(); if (popBy && !$('#pop').matches(':hover')) shutPop(); }, true); document.addEventListener('mouseleave', () => { if (tipFor) hideTip(); });
$('#ask form').addEventListener('submit', e => { e.preventDefault(); goHit(found()[at]); });
$('#keys').textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘K' : 'Ctrl K';
document.addEventListener('keydown', e => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k' || e.key === '/' && !typing) { if (S.loading || HAND.P) return; e.preventDefault(); return openAsk(); }
  if (!$('#ask').hidden) { if (e.key === 'Escape') { $('#ask').hidden = true; asked++; $('#askq').blur(); if (askBack && askBack.isConnected && askBack !== document.body) askBack.focus({ preventScroll: true }); } if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); at = clamp(at + (e.key === 'ArrowDown' ? 1 : -1), 0, Math.max(0, found().length - 1)); $$('#ask li button').forEach((b, i) => { b.classList.toggle('at', i === at); if (i === at) b.scrollIntoView({ block: 'nearest' }); }); } return; }
  if (HAND.P) { if (e.key === 'Escape') closeHand(); if (e.key === 'Tab') { const all = $$('#hand button:not(:disabled),#hand input:not(:disabled)'), i = all.indexOf(document.activeElement); if (e.shiftKey && i <= 0) { e.preventDefault(); all[all.length - 1].focus(); } else if (!e.shiftKey && i === all.length - 1) { e.preventDefault(); all[0].focus(); } } return; }
  if (popBy) { const all = $$('#pop button'), i = all.indexOf(document.activeElement); if (e.key === 'Escape') { e.preventDefault(); return shutPop(true); } if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); return all[(i + (e.key === 'ArrowDown' ? 1 : all.length - 1)) % all.length].focus(); } if (e.key === 'Tab') return shutPop(true); return; }
  if (S.edit && (e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); const b = $('[data-do="save"]'); if (b) b.click(); return; }
  if (e.key === 'Escape') { if (S.edit) { const id = S.edit; S.edit = null; return redrawRow(id); } if (!$('#scrim').hidden) return drawer(false); if (typing && document.activeElement.id === 'look' && document.activeElement.value) return; if ($('#tip').classList.contains('held')) return hideTip(); if (S.wide) return S.from === 'map' ? go('map') : setWide(false); if (S.check) { S.check = null; point(null); return draw(); } if (S.chat) { S.chat = null; return draw(); } if (S.ticked.size) { for (const id of [...S.ticked]) tickRow(find(id), false); return drawActs(); } if (S.open) return openRow(S.open); if (S.T != null) return timeTo(0); if (S.view !== 'projects') return go('projects'); return; }
  if (typing) return; if (S.check) { if (e.key === 'ArrowRight') return answer('keep'); if (e.key === 'ArrowLeft') return answer('drop'); }
  if (document.activeElement.getAttribute('role') === 'tab' && (e.key === 'ArrowRight' || e.key === 'ArrowLeft')) { const all = $$('[role=tab]', sheet), i = all.indexOf(document.activeElement); return all[(i + (e.key === 'ArrowRight' ? 1 : all.length - 1)) % all.length].click(); }
  const own = document.activeElement.closest('.row');
  if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && own) { e.preventDefault(); const rows = $$('.row .words', sheet), i = rows.indexOf($('.words', own)) + (e.key === 'ArrowDown' ? 1 : -1); if (rows[i]) { rows[i].focus(); const id = rows[i].closest('.row').dataset.id; if (id) { point(id, true); S.lead = id; } } }
  if ((e.key === 'Delete' || e.key === 'Backspace') && own && own.dataset.id && document.activeElement.classList.contains('words') && ['ok', 'done'].includes((find(own.dataset.id) || {}).state) && S.view !== 'log') { e.preventDefault(); const next = own.nextElementSibling || own.previousElementSibling; drop([find(own.dataset.id)]).then(() => { const b = next && next.dataset.id && rowOf(next.dataset.id); if (b) setTimeout(() => { const w = rowOf(next.dataset.id); if (w) $('.words', w).focus(); }, 450); }); }
  if (document.activeElement.id === 'rule') { const d = S.T == null ? 0 : (Date.now() - S.T) / DAY, by = e.shiftKey ? 14 : 2; if (e.key === 'ArrowLeft') timeTo(Math.min(SPAN, d + by)); if (e.key === 'ArrowRight') timeTo(Math.max(0, d - by)); }
});

// the sky itself: turn a globe, pick a star, open a project
const cv = $('#sky'); let hold = null;
cv.addEventListener('pointerdown', e => { const g = sky.focused || sky.globeAt(e.clientX, e.clientY); hold = { g, x: e.clientX, y: e.clientY, t: e.timeStamp, far: 0 }; if (g) { g.held = true; g.goal = null; g.hold = false; g.vy = g.vp = 0; if (e.pointerType === 'mouse') cv.setPointerCapture(e.pointerId); } });
cv.addEventListener('pointermove', e => {
  if (hold && hold.g) { const dx = e.clientX - hold.x, dy = e.clientY - hold.y, g = hold.g, dt = Math.max(8, e.timeStamp - hold.t); hold.far += Math.abs(dx) + Math.abs(dy); if (hold.far > 5) { cv.classList.add('drag'); g.yaw += dx / g.R * .95; g.pitch = clamp(g.pitch + dy / g.R * .95, -1.2, 1.2); g.vy = dx / g.R / dt * .8; g.vp = dy / g.R / dt * .8; } hold.x = e.clientX; hold.y = e.clientY; hold.t = e.timeStamp; hideTip(); return; }
  if (e.pointerType !== 'mouse' || $('#tip').classList.contains('held')) return; const g = sky.focused, n = g && sky.starAt(g, e.clientX, e.clientY), under = g ? null : sky.globeAt(e.clientX, e.clientY); cv.classList.toggle('on', !!(g ? n : under)); sky.near = under; tipFor = null;
  if (g && S.P) { g.hot = n && n.rec ? n.rec.id : S.open; if (g.cut) { g.cut.hot = n && n.cp; g.cut.calm = Math.hypot(e.clientX - g.x, e.clientY - g.y) < g.R * 1.08; } g.dirty = true; g.still = !!n; } if (!n) return hideTip(); if (n.cp) return showTip(pointHTML(n.cp), e.clientX, e.clientY, true); showTip(`<b>${esc(n.rec.text.slice(0, 220))}</b><small>${A_[typeOf(n.rec)]}, ${esc(n.rec.topic.toLowerCase())}, ${when(n.rec.at)}</small>`, e.clientX, e.clientY, true);
});
// a star or a spark was clicked: a checkpoint says what it is where it lies, a memory opens beside its globe with all its buttons
function openStar(n, x, y) {
  if (n.cp) { showTip(pointHTML(n.cp, true), x, y, true); return $('#tip').classList.add('held'); } const r = n.rec || n.n.rec, on = r.state !== 'waiting'; hideTip(); Object.assign(S, { tab: 'memories', kind: null, topic: null, by: null, q: '', bin: false, check: null, chat: null, open: on ? r.id : null, near: on ? nearOf(r) : [] }); S.ticked.clear(); showRow(r); chime(r); if (S.wide) { S.wide = false; S.from = ''; drawWhere(); drawHome(); frameUp(); address(); } draw(true); drawTopics(); reveal(r.id); if (on) deepen(r);
}
const letGo = e => {
  if (!hold) return; const { g, far } = hold; hold = null; cv.classList.remove('drag'); if (g) g.held = false; if (e.type === 'pointercancel' || far > 5) return;
  const held = $('#tip').classList.contains('held'); if (held) hideTip();
  if (sky.focused && S.P) { const n = sky.starAt(sky.focused, e.clientX, e.clientY, e.pointerType === 'mouse' ? 14 : 24); if (!n || S.edit) return; openStar(n, e.clientX, e.clientY); }
  else if (!sky.focused) { const h = sky.globeAt(e.clientX, e.clientY); if (h) go('project', { P: h.P, wide: h.P.ready && !NO_PAGE.has(h.P.state) && total(h.P) + h.P.checkpoints > 0, from: 'map' }); }
};
cv.addEventListener('wheel', e => { if (!sky.focused) return; e.preventDefault(); sky.zoom = clamp(sky.zoom * Math.exp(-e.deltaY * .0022), .7, 3.4); hideTip(); }, { passive: false });
cv.addEventListener('pointerup', letGo); cv.addEventListener('pointercancel', letGo); $('#names').addEventListener('pointerover', e => { const b = e.target.closest('button'); sky.near = b ? sky.get(b.dataset.p) : null; }); $('#names').addEventListener('pointerout', () => { sky.near = null; });
cv.addEventListener('pointerleave', () => { sky.near = null; hideTip(); const g = sky.focused; if (g) { g.still = false; if (g.cut) g.cut.calm = false; } });
// a layer's name lights its layer in the globe; the others step back
const lightLayer = e => { const b = e.target.closest && e.target.closest('[data-layer],[data-lead]'), c = sky.focused && sky.focused.cut; if (c) { c.only = b && e.type !== 'focusout' ? LAYER_OF[b.dataset.layer || b.dataset.lead] : null; sky.focused.dirty = true; } }; for (const t of ['pointerover', 'focusin', 'focusout']) $('#layers').addEventListener(t, lightLayer); $('#layers').addEventListener('pointerleave', () => { const c = sky.focused && sky.focused.cut; if (c) { c.only = null; sky.focused.dirty = true; } });
$('#rule').addEventListener('pointerdown', e => { e.preventDefault(); stop(); const el = $('#rule'), to = ev => { const b = el.getBoundingClientRect(); timeTo(clamp(1 - (ev.clientX - b.left - 2) / (b.width - 4)) * SPAN); }; to(e); const up = () => { removeEventListener('pointermove', to); removeEventListener('pointerup', up); }; addEventListener('pointermove', to); addEventListener('pointerup', up); });
let run = 0; function stop() { cancelAnimationFrame(run); run = 0; }
function play() { if (run) { stop(); return timeTo(0); } const t0 = performance.now(), go_ = now => { const k = Math.min(1, (now - t0) / 9000); timeTo((1 - k) * SPAN); run = k < 1 ? requestAnimationFrame(go_) : 0; }; run = requestAnimationFrame(go_); }
const VIEWS = ['map', 'review', 'watcher', 'updates', 'help', 'log', 'copy', 'pins', 'settings'];
function route() {
  if (S.loading) return; const h = location.hash.slice(1), P = byId(h); if (h === nameOf() && (h || S.view === 'projects')) return; if (P) return go('project', { P }); if (h.startsWith('in-') && byId(h.slice(3))) return go('project', { P: byId(h.slice(3)), wide: true, from: 'map' });
  const [v, ...more] = h.split('-'), x = more.join('-'); if (v === 'set' || v === 'settings') return go('settings', { set: ['panel', 'watcher', 'evening'].includes(x) || byId(x) ? x : null }); if (v === 'list' && (x === 'perm' || x === 'work')) return go('list', { bucket: x }); go(VIEWS.includes(h) ? h : 'projects');
}
addEventListener('popstate', route); addEventListener('hashchange', route);
addEventListener('scroll', () => { sky.pan = S.view === 'map' ? scrollY : 0; root.classList.toggle('moved', scrollY > 6); root.classList.toggle('past', phone() && S.view === 'project' && scrollY > innerHeight * .4 - 70); }, { passive: true });
let rz = 0; addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(() => { hideTip(); shutPop(); dust(); frameUp(0); draw(true); drawRule(); drawTopics(); }, 80); });
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });

// ------------------------------------------------------------------ start: the session, the person's own choices, then project after project
async function start() {
  $('#more').innerHTML = icon('menu'); $('#find').insertAdjacentHTML('afterbegin', icon('find', 18)); $('#wide').insertAdjacentHTML('afterbegin', icon('wide', 18)); $('#cut').insertAdjacentHTML('afterbegin', icon('inside', 18)); $('#ask .top').insertAdjacentHTML('afterbegin', icon('find')); $('#bar [data-go="review"]').insertAdjacentHTML('afterbegin', icon('review'));
  night(true); frameUp(0); dust(); draw(); if (document.fonts) document.fonts.ready.then(() => { sky.homeKey = null; drawTopics(); if (!S.loading) frameUp(0); });
  await openSession(); Object.assign(UI, (await api('/api/ui')).ui || {}); night(!layer('day', false)); if (UI.web) { sky.web = UI.web; $$('[data-net]').forEach(b => b.setAttribute('aria-pressed', b.dataset.net === UI.web)); } $('#vol').value = volume();
  if (UI.mapSound) { const go_ = () => { removeEventListener('pointerdown', go_, true); removeEventListener('keydown', go_, true); music(true); }; addEventListener('pointerdown', go_, true); addEventListener('keydown', go_, true); }     // browsers play nothing before the first click
  await readAll(P => {
    if (!P) { S.loading = false; sky.take(PROJECTS); drawNames(); frameUp(0); draw(); if (location.hash.length > 1) route(); return; }
    sky.refresh(sky.get(P.id)); drawNames(); if (S.P === P) { draw(true); drawTopics(); } else if (S.view !== 'map' && S.view !== 'project' && quiet()) draw(true); else frameParts(); if (P.catchUp && P.catchUp.run && P.catchUp.run.state === 'running') pollSort(P);
  });
  if (S.view === 'map') { frameUp(0); drawRule(); } loadWatcher(); document.body.dataset.ready = 'yes';
}
start().catch(e => { S.loading = false; if (e.code !== 'CLOSED') closed(e.code === 'NO_SESSION' || e.code === 'LINK_USED' ? 'Open the panel from Project Memory Setup' : 'The panel can’t be shown', e.message); });
window.__pm = { S, sky, go, byId, PROJECTS, find, refresh, api, UI, HAND, WAT, SHOTS, AUD, draw, total, change, notesHTML, buckets, notesLeft, givenTo };
