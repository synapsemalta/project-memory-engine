// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// ------------------------------------------------------------------ 8.1: the panel's data
// The panel's server (panel.py) reads each project's memory on this computer and hands it over as JSON. This file asks for
// it, keeps one object per project (P) and one per memory (r), and sends the person's clicks back. Nothing here writes a
// memory by itself: the server does, through the engine, in the person's name.
const DAY = 864e5, KEPT_DAYS = 30;
const rng = seed => () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
const hash = s => { let h = 2166136261; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } return h >>> 0; };
const APPS = { code: 'Claude Code', codex: 'Codex', cowork: 'Claude Cowork', openclaw: 'OpenClaw', panel: 'you', other: 'another app' };
const HOSTS = { 'claude-code': 'code', codex: 'codex', cowork: 'cowork', openclaw: 'openclaw' };
const appOf = a => APPS[a] ? a : 'other', hostApp = key => appOf(HOSTS[String(key || '').split(':')[0]]);
const KIND = { decision: 'decision', constraint: 'rule', step: 'note', task: 'task', artifact: 'source' };
const DONE = new Set(['done', 'completed', 'complete', 'closed', 'finished', 'resolved']), OLD = new Set(['superseded', 'rejected', 'retired']);
const CHAT_START = 262144;            // what a new chat can be handed at most: the measure for the rules it always gets
const TOPICS = 11, REST = 'Everything else';

// ---- the session: Setup opens the page with a one-time code after the #, which the page trades for a key kept in this tab
const SESSION = { key: '', closed: '' };
try { SESSION.key = sessionStorage.getItem('pm-session') || ''; } catch (e) { /* kept in memory */ }
class Trouble extends Error { constructor(message, code) { super(message); this.code = code; } }
async function api(path, body) {
  let res, out;
  try {
    res = await fetch(path, { method: body === undefined ? 'GET' : 'POST', credentials: 'omit', headers: { 'X-PM-Session': SESSION.key, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) }, body: body === undefined ? undefined : JSON.stringify(body) });
    out = await res.json();
  } catch (e) { closed('This panel has closed'); throw new Trouble('This panel has closed. Open it again from Project Memory Setup.', 'CLOSED'); }
  if (!res.ok || out.ok === false) { if (res.status === 401 || out.code === 'OTHER_SETUP_OPEN') { closed('This panel has closed', out.message); throw new Trouble(out.message, 'CLOSED'); } throw new Trouble(out.message || 'Something went wrong. Nothing was changed.', out.code); }
  return out;
}
async function openSession() {
  const m = /^#launch=([A-Za-z0-9_-]{20,100})$/.exec(location.hash || '');
  if (m) {
    history.replaceState(null, '', '/'); let res = null, out = {};
    try { res = await fetch('/api/session', { method: 'POST', credentials: 'omit', headers: { 'Content-Type': 'application/json', 'X-PM-Launch': m[1] }, body: '{}' }); out = await res.json(); } catch (e) { /* said below */ }
    if (!res || !res.ok || !out.session) throw new Trouble(out.message || 'This link was already used. In Project Memory Setup, click Control panel for a new one.', 'LINK_USED');
    SESSION.key = out.session; try { sessionStorage.setItem('pm-session', out.session); } catch (e) { /* kept in memory */ }
  }
  if (!SESSION.key) throw new Trouble('This page needs a fresh link. In Project Memory Setup, click Control panel.', 'NO_SESSION');
}
// what the person chose about the page itself (put off, pairs kept, dark pages): kept by the panel, not by the browser
const UI = {}; let uiTimer = 0;
const uiSave = keep => { clearTimeout(uiTimer); uiTimer = 0; fetch('/api/ui', { method: 'POST', credentials: 'omit', keepalive: !!keep, headers: { 'Content-Type': 'application/json', 'X-PM-Session': SESSION.key }, body: JSON.stringify({ ui: UI }) }).catch(() => {}); };
function uiSet(key, value) { UI[key] = value; clearTimeout(uiTimer); uiTimer = setTimeout(uiSave, 400); }
addEventListener('pagehide', () => { if (uiTimer) uiSave(true); });

// ---- projects and memories
const PROJECTS = [], byId = id => PROJECTS.find(p => p.id === id);
const ALL = () => PROJECTS.flatMap(p => p.records), alive = P => P.records.filter(r => r.state !== 'deleted' && r.state !== 'old'), waits = P => P.records.filter(r => r.state === 'waiting');
const typeOf = r => r.state === 'waiting' ? 'waiting' : r.kind === 'task' && r.state === 'done' ? 'done' : r.kind;
const givenTo = P => alive(P).filter(r => r.always && r.state === 'ok'), binOf = P => P.records.filter(r => r.state === 'deleted').sort((a, b) => b.goneAt - a.goneAt), waitN = P => P.ready ? waits(P).length : (P.card.waiting || []).length;
const total = P => P.ready ? alive(P).length + P.more.reduce((s, g) => s + g.n, 0) : P.card.memories || 0;
const find = id => { for (const p of PROJECTS) { const r = p.byRec.get(id); if (r) return r; } return null; };
const human = k => { const s = String(k).replace(/[-_]+/g, ' ').trim(); return s ? s[0].toUpperCase() + s.slice(1) : 'General'; };
const WHY_NOT = { missing: 'Its folder is not where it was', not_set_up: 'Project Memory is not set up in its folder any more', unreadable: 'It can’t be read here. Open Diagnostics in Setup', copied: 'A copy: it can only be read here', other_computer: 'It lives on another computer: it can only be read here', moved_out: 'Moved to another computer: it can only be read here' }, NO_PAGE = new Set(['missing', 'not_set_up', 'unreadable']);
function applyCard(P, item) {
  const card = item.card || {}; Object.assign(P, { name: item.name, folder: item.folder, writable: !!item.writable, card, family: item.family || null, parent: item.family && item.family.parent && byId(item.family.parent) ? item.family.parent : null, copy: item.chat_copy || null, grants: item.grants || {}, hosts: item.hosts || [], state: card.state || 'here', live: card.chats_now || [],
    apps: [...new Set((item.hosts || []).map(h => appOf(HOSTS[h])).filter(a => a !== 'other'))], checkpoints: card.checkpoints || 0, savedAt: P.ready && P.savedAt || card.last_activity_ms || 0, tidy: card.tidy_up || P.tidy || null });
  P.pale = !P.writable; P.whyNot = P.writable ? '' : WHY_NOT[P.state] || 'Read-only until you update it in Setup';
  P.sign = [card.memories, (card.waiting || []).length, card.checkpoints, card.last_activity_ms, card.always_count].join();
}
const stateOf = (kind, status) => status === 'deleted' ? 'deleted' : OLD.has(status) ? 'old' : status === 'proposed' ? 'waiting' : kind === 'task' && DONE.has(status) ? 'done' : 'ok';
function recordOf(P, x, always) {
  const uid = P.id + '/' + x.kind + '/' + x.id, r = P.byRec.get(uid) || { P, id: uid, versions: null }, status = String(x.status || '').toLowerCase(), body = String(x.body || '');
  if (r.sha !== x.payload_sha256) r.versions = null;
  return Object.assign(r, { rkind: x.kind, rid: x.id, version: x.version, sha: x.payload_sha256, kind: KIND[x.kind] || 'note', status, text: x.summary || x.path || x.id, more: body.trim() === String(x.summary || '').trim() ? '' : body, why: x.rationale || '', path: x.path || '', app: appOf(x.app),
    at: x.created_ms || x.updated_ms || 0, goneAt: x.deleted_ms || x.ended_ms || 0, always: always.has(x.kind + ':' + x.id), key: (x.topic_keys && x.topic_keys[0]) || (x.tags && x.tags[0]) || '', by: x.superseded_by || null,
    gone: !!x.erased, goneBy: x.deleted_by || '', chat: x.chat || '', task: x.task_id || '', tags: x.tags || [], after: x.supersedes || null,
    state: x.erased ? 'old' : stateOf(x.kind, status), hay: null });
}
function applyPage(P, out) {
  const page = out.page || {}, always = page.always || { items: [] }, given = new Set(always.items.map(i => i.kind + ':' + i.id)), records = (page.records || []).filter(x => !x.request).map(x => recordOf(P, x, given));
  records.sort((a, b) => b.at - a.at); P.records = records; P.byRec = new Map(records.map(r => [r.id, r]));
  // what belongs together: a memory's topic, else its first tag; the ten largest, and one for the rest
  const groups = {}; for (const r of records) if (r.state !== 'old') (groups[r.key] = groups[r.key] || []).push(r);
  const keys = Object.keys(groups).sort((a, b) => groups[b].length - groups[a].length || a.localeCompare(b)), names = new Map();
  keys.forEach((k, i) => names.set(k, keys.length > TOPICS && i >= TOPICS - 1 ? REST : k ? human(k) : 'General'));
  for (const r of records) r.topic = names.get(r.key) || REST;
  P.topics = [...new Set(keys.map(k => names.get(k)))];
  P.more = ((page.counts && page.counts.omitted) || []).filter(g => !OLD.has(g.status) && g.status !== 'deleted').map(g => ({ n: g.n, type: g.kind === 'task' && DONE.has(g.status) ? 'done' : KIND[g.kind] || 'note' }));
  Object.assign(P, { ready: true, bytes: new Map(always.items.map(i => [P.id + '/' + i.kind + '/' + i.id, i.bytes])), ruleBytes: always.total_bytes || 0, checkpoints: page.checkpoints ? page.checkpoints.total : P.checkpoints, points: (page.checkpoints && page.checkpoints.items) || [], events: (page.events && page.events.items) || [], jobs: (page.events && page.events.jobs) || {},
    store: page.store || {}, tidy: page.tidy_up || P.tidy, catchUp: out.catch_up || null, looks: page.checkpoint_search || null, copyInfo: out.chat_copy || null, access: out.access || null, watches: page.watches || [], writable: !!out.writable, problems: page.problems || [] });
  // who saved last: an app with a memory or a checkpoint (the person's own clicks are not a save)
  const own = r => r.app !== 'panel', last = records.find(own), point = P.points[0], late = point && (!last || point.created_ms > last.at); P.savedBy = late ? appOf(point.app) : last ? last.app : 'other'; P.savedAt = late ? point.created_ms : last ? last.at : P.savedAt;
}
const DATA = { version: '', user: '' };
async function readAll(each, again = []) {
  const out = await api('/api/workspace'); DATA.version = out.version; DATA.user = out.user;
  const ids = out.projects.map(p => p.id); if (PROJECTS.length && (ids.length !== PROJECTS.length || ids.some(id => !byId(id)))) { location.reload(); return []; }
  if (!PROJECTS.length) for (const item of out.projects) PROJECTS.push({ id: item.id, index: PROJECTS.length, records: [], byRec: new Map(), topics: [], more: [], points: [], events: [], jobs: {}, bytes: new Map(), store: {}, ready: false, card: {}, live: [], apps: [], sign: '' });
  const fresh = []; for (const item of out.projects) { const P = byId(item.id), was = P.sign; applyCard(P, item); if (was !== P.sign || !P.ready || again.includes(P)) fresh.push(P); }
  each(null); for (const P of fresh) { if (!NO_PAGE.has(P.state)) await readOne(P).catch(e => { if (e.code === 'CLOSED') throw e; P.whyNot = P.whyNot || 'It can’t be read just now'; }); P.ready = true; each(P); }
  return fresh;
}
async function readOne(P) { applyPage(P, await api('/api/project?project=' + P.id)); return P; }
// one memory in full, with the words it had before; an Accept is only taken for words that were read this way
async function full(r) {
  if (r.versions) return r; const { record } = await api(`/api/record?project=${r.P.id}&kind=${r.rkind}&id=${encodeURIComponent(r.rid)}`);
  if (!record.found) throw new Trouble('That memory is not in this project any more.', 'NOT_FOUND');
  // it changed since the page was read: the row shows, and a click changes, what it says now
  if (record.version !== r.version) { const v = (record.versions || [])[0] || {}; Object.assign(r, { text: v.summary || r.text, more: v.text && v.text !== v.summary ? v.text : '', why: v.why || '', status: String(record.status || r.status).toLowerCase(), hay: null }); r.state = stateOf(r.rkind, r.status); }
  r.versions = record.versions || []; r.version = record.version; r.sha = record.payload_sha256; return r;
}
// the person's click on one memory or on many: the server answers with each one's new version, and names those it left alone
async function send(rs, action, content) {
  const P = rs[0].P, changed = [], refused = []; if (action === 'accept') for (const r of rs) await full(r);
  for (let i = 0; i < rs.length; i += 200) {
    const part = rs.slice(i, i + 200), out = await api('/api/change', { project: P.id, project_id: P.store.pm_project_id, store_epoch: P.store.pm_store_epoch, action, content, items: part.map(r => ({ kind: r.rkind, id: r.rid, version: r.version, sha: r.sha, operation_id: crypto.randomUUID() })) });
    for (const c of out.changed) { const r = P.byRec.get(P.id + '/' + c.kind + '/' + c.id); if (r) { if (c.version) Object.assign(r, { version: c.version, sha: c.sha, status: c.status, versions: null }); changed.push(r); } } refused.push(...out.refused);
  }
  return { changed, refused };
}
