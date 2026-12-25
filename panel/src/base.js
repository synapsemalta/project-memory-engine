// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// ------------------------------------------------------------------ what every page uses: words, dates, icons, and where the person is
const $ = (s, el = document) => el.querySelector(s), $$ = (s, el = document) => [...el.querySelectorAll(s)], root = document.documentElement;
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const num = x => Math.round(x).toLocaleString('en-GB'), many = (k, a, b) => `${num(k)} ${k === 1 ? a : b}`;
const PATHS = {
  projects: '<rect x="3.5" y="3.5" width="7" height="7" rx="1.8"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.8"/><rect x="3.5" y="13.5" width="7" height="7" rx="1.8"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.8"/>',
  map: '<circle cx="12" cy="12" r="5"/><ellipse cx="12" cy="12" rx="10" ry="3.6" transform="rotate(-24 12 12)"/>', review: '<path d="M4 12.5V6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-6"/><path d="M3.5 17.5 6 20l5-5.5M9 9h6.5M12.5 12.5h3"/>',
  watcher: '<path d="M3 12h4l2.4-6.5 4.6 13L16.6 12H21"/>', log: '<path d="M3.6 12a8.4 8.4 0 1 0 2.6-6.1L3.5 8.5"/><path d="M3.5 4v4.5H8M12 7.5V12l3.2 2"/>', settings: '<path d="M4 7h9M18 7h2M4 17h2M11 17h9"/><circle cx="15.5" cy="7" r="2.5"/><circle cx="8.5" cy="17" r="2.5"/>',
  updates: '<path d="M12 15.5V4M7.5 8.5 12 4l4.5 4.5M4.5 15v3.5A1.5 1.5 0 0 0 6 20h12a1.5 1.5 0 0 0 1.5-1.5V15"/>', help: '<circle cx="12" cy="12" r="8.5"/><path d="M9.7 9.5a2.4 2.4 0 1 1 3.3 2.2c-.6.3-1 .8-1 1.5v.5M12 16.7v.1"/>',
  fold: '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M9.5 4.5v15"/>', find: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.2 4.2"/>', menu: '<path d="M4 7h16M4 12h16M4 17h16"/>', shut: '<path d="M6 6l12 12M18 6 6 18"/>', back: '<path d="m14.5 5-7 7 7 7"/>', down: '<path d="m6 9.5 6 6 6-6"/>', right: '<path d="m9.5 6 6 6-6 6"/>',
  dots: '<g fill="currentColor" stroke="none"><circle cx="12" cy="5" r="1.7"/><circle cx="12" cy="12" r="1.7"/><circle cx="12" cy="19" r="1.7"/></g>', moon: '<path d="M19.7 14.4A8.2 8.2 0 0 1 9.6 4.3a8.2 8.2 0 1 0 10.1 10.1z"/>', sun: '<circle cx="12" cy="12" r="4"/><path d="M12 3v1.8M12 19.2V21M3 12h1.8M19.2 12H21M5.6 5.6l1.3 1.3M17.1 17.1l1.3 1.3M18.4 5.6l-1.3 1.3M6.9 17.1l-1.3 1.3"/>',
  perm: '<path d="m12 3.5 8.5 4.4L12 12.3 3.5 7.9z"/><path d="m3.5 12.2 8.5 4.4 8.5-4.4M3.5 16.4l8.5 4.1 8.5-4.1"/>', work: '<path d="M10.5 6.5h10M10.5 12h10M10.5 17.5h10"/><path d="m3.5 6.3 1.4 1.4 2.6-3M3.5 11.8l1.4 1.4 2.6-3"/><circle cx="5.3" cy="17.6" r="1.6"/>', point: '<path d="M5.5 21V4M5.5 4.8c4-2.2 7 1.6 13 0v9c-6 1.6-9-2.2-13 0"/>', ok: '<circle cx="12" cy="12" r="8.5"/><path d="m8 12.3 2.8 2.8L16 9.6"/>',
  tick: '<path d="m5 12.5 4.5 4.5L19 7.5"/>', warn: '<path d="M12 4 2.8 19.5h18.4z"/><path d="M12 10v4.2M12 16.9v.1"/>', folder: '<path d="M3.5 7a1.5 1.5 0 0 1 1.5-1.5h4L11 8h8a1.5 1.5 0 0 1 1.5 1.5v7.5A1.5 1.5 0 0 1 19 18.5H5A1.5 1.5 0 0 1 3.5 17z"/>', hand: '<path d="M14 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8z"/><path d="M14 3.5V8h4.5M12 17.5v-6M9.3 14.8l2.7 2.7 2.7-2.7"/>', plus: '<path d="M12 5v14M5 12h14"/>',
  inside: '<circle cx="12" cy="12" r="8.6"/><path d="M12 3.4V12h8.6M12 8.2a3.8 3.8 0 0 1 3.8 3.8"/>', wide: '<path d="M9 4H4v5M15 4h5v5M9 20H4v-5M15 20h5v-5"/>', cards: '<rect x="4" y="4.5" width="16" height="6" rx="1.8"/><rect x="4" y="13.5" width="16" height="6" rx="1.8"/>', table: '<path d="M4 6h16M4 12h16M4 18h16"/>', chat: '<path d="M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-6.5L7 20v-4H6a2 2 0 0 1-2-2z"/>', rules: '<path d="M12 3.5 5 6v5.5c0 4.3 2.9 7.5 7 9 4.1-1.5 7-4.7 7-9V6z"/><path d="m9 12 2.2 2.2L15.2 10"/>', open: '<path d="M5 12h14M13 6l6 6-6 6"/>', panel: '<rect x="3.5" y="4.5" width="17" height="12" rx="2"/><path d="M9 20h6M12 16.5V20"/>', key: '<path d="M4 8.5h12.5M4 8.5 7.5 5M4 8.5 7.5 12M20 15.5H7.5M20 15.5 16.5 12M20 15.5 16.5 19"/>', tidy: '<path d="M12 4v3M12 17v3M4 12h3M17 12h3M6.3 6.3l2.1 2.1M15.6 15.6l2.1 2.1M17.7 6.3l-2.1 2.1M8.4 15.6l-2.1 2.1"/>', lock: '<rect x="5" y="10.5" width="14" height="9.5" rx="2"/><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>', pin: '<path d="M9 4h6l-1 6 3 3.5H7L10 10zM12 13.5V20"/>', edit: '<path d="M4.5 19.5 5.5 15 16 4.5l3.5 3.5L9 18.5z"/>',
};
const icon = (name, s = 20) => `<svg class="ic" width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${PATHS[name]}</svg>`;
const LOGO = '<svg class="logo" viewBox="0 0 48 48" aria-hidden="true"><g stroke="currentColor" stroke-width="2.8" fill="currentColor" stroke-linejoin="round"><path d="M12 8 32 21 12 40V8L36 32 12 40" fill="none"/><circle cx="12" cy="8" r="4.6"/><circle cx="32" cy="21" r="4.6"/><circle cx="12" cy="40" r="4.6"/><circle cx="36" cy="32" r="3.8"/></g></svg>';
// a page with nothing on it yet says so, and what will put something there
const emptyHTML = (mark, title, text, more = '') => `<section class="box start"><i>${icon(mark, 26)}</i><h2>${title}</h2><p>${text}</p>${more}</section>`;
// a memory's mark: the same on the globe and on every page
const DRAW = { decision: '<circle cx="8" cy="8" r="5"/>', rule: '<circle cx="8" cy="8" r="3"/><circle class="o" cx="8" cy="8" r="6"/>', note: '<circle cx="8" cy="8" r="3.4"/>', task: '<circle class="o" cx="8" cy="8" r="4.6"/>',
  done: '<circle cx="8" cy="8" r="3"/>', source: '<circle class="o" cx="8" cy="8" r="3.9"/>', waiting: '<circle cx="8" cy="8" r="3.8"/><circle class="k" cx="8" cy="8" r="6.6"/>' };
const gl = t => `<svg class="gl g-${t === 'waiting' ? 'wait' : t}" viewBox="0 0 16 16" aria-hidden="true">${DRAW[t]}</svg>`;
// a project's face: its live globe, small in a list or large on a card
const face = (id, size = 24) => `<canvas class="face" data-globe="${esc(id)}" style="width:${size}px;height:${size}px" aria-hidden="true"></canvas>`;
const NAMES = { decision: ['decision', 'decisions'], rule: ['rule', 'rules'], note: ['note', 'notes'], task: ['open task', 'open tasks'], done: ['finished task', 'finished tasks'], source: ['source', 'sources'], waiting: ['that waits for your OK', 'that wait for your OK'] };
const LABELS = { decision: 'Decisions', rule: 'Rules', note: 'Notes', task: 'Open tasks', done: 'Finished', source: 'Sources', waiting: 'Waiting' };
const savedBy = a => a === 'other' ? 'saved' : `saved by ${APPS[a]}`;      // memories from before 7.0 do not say which app it was
const A_ = { decision: 'A decision', rule: 'A rule', note: 'A note', task: 'An open task', done: 'A finished task', source: 'A source', waiting: 'A proposal' };
const year = t => new Date(t).getFullYear() === new Date().getFullYear() ? {} : { year: 'numeric' };
const short = t => new Date(t).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', ...year(t) }), long = t => new Date(t).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', ...year(t) });
const clock = t => new Date(t).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }), midnight = t => new Date(t).setHours(0, 0, 0, 0), daysBack = t => Math.round((midnight(Date.now()) - midnight(t)) / DAY);
const ago = t => { const m = Math.round((Date.now() - t) / 6e4); return m < 2 ? 'just now' : m < 60 ? m + ' minutes ago' : m < 1440 && daysBack(t) === 0 ? many(Math.round(m / 60), 'hour', 'hours') + ' ago' : daysBack(t) === 1 ? 'yesterday' : 'on ' + long(t); };
const brief = t => { const m = Math.round((Date.now() - t) / 6e4); return m < 2 ? 'now' : m < 60 ? m + ' min' : daysBack(t) === 0 ? Math.round(m / 60) + ' h' : daysBack(t) === 1 ? 'Yesterday' : short(t); };
const when = t => daysBack(t) === 0 ? clock(t) : daysBack(t) === 1 ? 'Yesterday' : short(t);
const part = t => { const d = daysBack(t); return d === 0 ? 'Today' : d === 1 ? 'Yesterday' : d < 7 ? 'This week' : new Date(t).toLocaleDateString('en-GB', { month: 'long', ...year(t) }); };
const KB = v => v ? (v / 1024 < 10 && v % 1024 ? (v / 1024).toFixed(1) : num(v / 1024)) + ' KB' : 'None', MB = b => Math.abs(b) >= 1073741824 ? (b / 1073741824).toFixed(1) + ' GB' : Math.abs(b) >= 1048576 ? (b / 1048576).toFixed(1) + ' MB' : num((b || 0) / 1024) + ' KB';
const TOKENS = b => 'about ' + num(Math.max(1, Math.round(b / 4 / 100)) * 100) + ' tokens';      // four bytes a token: a rough measure, said as one

const S = { view: 'projects', P: null, tab: 'over', kind: null, topic: null, by: null, q: '', bin: false, open: null, near: [], edit: null, sure: null, ticked: new Set(), lead: null, check: null, chat: null, cq: '', T: null, wide: false, cut: false, shut: false, from: '', what: 'all', more: 60, shown: 150, big: false, sort: null, link: null, set: null, loading: true, pairs: [] };
const PAGE = 150, sheet = $('#sheet'), phone = () => innerWidth < 900, rowOf = id => $(`.row[data-id="${CSS.escape(id)}"]`, sheet), kept = (key, id) => (UI[key] || []).includes(id);
const keep = (key, id, on) => uiSet(key, on ? [...(UI[key] || []).filter(x => x !== id), id] : (UI[key] || []).filter(x => x !== id));
const low = s => s.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').normalize('NFC');      // a word is found with or without its accents
const hay = r => r.hay || (r.hay = low(r.text + ' ' + r.more + ' ' + r.why + ' ' + r.topic + ' ' + r.path));
const sky = new Sky($('#sky'));

// ---- the four buckets of a project, and of all of them
// Permanent: every memory in use that is no open task and waits for nothing. Working: what is still to be done. Checkpoints:
// how often a chat's work was kept safe. The three memory numbers together are the project's total.
const BUCKETS = [['perm', 'Permanent memory', 'Permanent'], ['work', 'Working memory', 'Working'], ['point', 'Checkpoints', 'Checkpoints'], ['ok', 'Need your OK', 'Need your OK']];
function buckets(P) {
  const wait = waitN(P), open = P.ready ? P.records.filter(r => r.kind === 'task' && r.state === 'ok').length + P.more.reduce((s, g) => s + (g.type === 'task' ? g.n : 0), 0) : 0;
  return { perm: Math.max(0, total(P) - open - wait), work: open, point: P.checkpoints, ok: wait };
}
const sumOf = key => PROJECTS.reduce((s, P) => s + buckets(P)[key], 0), notesLeft = P => { const w = (P.tidy && P.tidy.waiting) || {}; return w.ready ? w.notes_waiting || 0 : 0; };
const freshIn = (P, days, from = 0) => { const t = midnight(Date.now()) - (days + from - 1) * DAY, to = from ? midnight(Date.now()) - (from - 1) * DAY : Infinity; return alive(P).filter(r => r.at >= t && r.at < to).length; };
// what was saved on each of the last days, the oldest first
function perDay(list, days = 30) { const out = Array(days).fill(0); for (const r of list) { const d = daysBack(r.at); if (d >= 0 && d < days) out[days - 1 - d]++; } return out; }

// the panel stops by itself when nobody uses it: then the page says so, and nothing on it pretends to work
function closed(title, text) {
  if (SESSION.closed) return; SESSION.closed = title; const el = $('#closed'); $('h2', el).textContent = title;
  $('p', el).textContent = text || 'It stops by itself when it isn’t used for a while. In Project Memory Setup, click Control panel to open it again.'; el.hidden = false;
}
