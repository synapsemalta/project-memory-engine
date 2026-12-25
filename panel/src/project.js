// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// ------------------------------------------------------------------ one memory
const hit = (s, q) => { const t = low(s), w = low(q || ''), i = w && t.length === s.length ? t.indexOf(w) : -1; return i < 0 ? esc(s) : esc(s.slice(0, i)) + '<mark>' + esc(s.slice(i, i + w.length)) + '</mark>' + esc(s.slice(i + w.length)); };
const mark = text => { const q = S.q.trim(); return q.length < 2 ? esc(text) : hit(text, low(text).includes(low(q)) ? q : q.split(/\s+/)[0]); };
function rowHTML(r) {
  const t = typeOf(r), open = S.open === r.id, on = S.ticked.has(r.id), wait = r.state === 'waiting', bin = r.state === 'deleted', left = bin && r.goneBy === 'delete' ? Math.max(0, KEPT_DAYS - daysBack(r.goneAt)) : 0, words = wait && r.versions ? r.versions[0].summary : r.text;
  return `<li class="row${open ? ' open' : ''}${on ? ' on' : ''}${t === 'done' || r.state === 'old' ? ' done' : ''}" data-id="${esc(r.id)}">${r.P.writable && r.state !== 'old' ? `<button class="tick" role="checkbox" aria-checked="${on}" aria-label="Tick: ${esc(r.text.slice(0, 90))}">${gl(t)}<span class="box_"></span></button>` : `<span class="tick still">${gl(t)}</span>`}
<div><button class="words" aria-expanded="${open}"><span class="t${wait ? ' all' : ''}">${mark(words)}</span><span class="m">${S.view === 'list' ? esc(r.P.name) + ', ' : ''}${left ? many(left, 'day left', 'days left') : when(bin ? r.goneAt || r.at : r.at)}</span></button></div>${open || wait || bin ? fullHTML(r) : ''}</li>`;
}
function fullHTML(r) {
  const can = r.P.writable, t = typeOf(r), now = (r.versions && r.versions[0]) || { summary: r.text, text: r.more, why: r.why }, longer = r.rkind !== 'artifact' && (now.text || r.kind === 'decision' || r.kind === 'rule');
  if (S.edit === r.id) return `<div class="full_"><textarea id="words" aria-label="The words of this memory">${esc(now.summary)}</textarea>${longer ? `<label class="lab" for="longer">More about it, if there is more to say</label><textarea id="longer">${esc(now.text || '')}</textarea>` : ''}<div class="do"><button class="b p" data-do="save">Save the new words</button><button class="b w" data-do="stop">Cancel</button></div></div>`;
  const text = now.text && now.text.trim() !== now.summary.trim() ? now.text : '', more = text ? `<p class="more">${mark(text)}</p>` : '', why = now.why && now.why !== text ? `<p class="more">${mark(now.why)}</p>` : '';
  if (r.state === 'deleted') return !can ? '' : `<div class="full_"><div class="do">${S.sure === r.id ? '<span>Erase it for good? It can’t come back.</span><button class="b stop" data-do="erase">Erase for good</button><button class="b w" data-do="calm">Cancel</button>' : '<button class="b" data-do="back">Put back</button><button class="b x" data-do="sure">Erase now</button>'}</div></div>`;
  if (r.state === 'waiting') return `<div class="full_">${more}${why}${can ? '<div class="do"><button class="b p" data-do="yes">Accept</button><button class="b" data-do="no">Decline</button><button class="b w" data-do="later">Later</button></div>' : ''}</div>`;
  if (S.open !== r.id) return '';
  const all = r.versions || [], before = all.slice(1).filter((v, i) => !v.erased && (v.summary !== all[i].summary || v.text !== all[i].text)), until = v => (all.find(x => x.version === v.version + 1) || v).at_ms, by = r.by && r.P.byRec.get(r.P.id + '/' + r.rkind + '/' + (r.by.id || r.by));
  const facts = `${A_[t]} under ${esc(r.topic)}${S.view === 'project' ? '' : ` in ${esc(r.P.name)}`}, ${savedBy(r.app)} ${daysBack(r.at) === 0 ? 'today at ' + clock(r.at) : 'on ' + long(r.at)}.${r.always && r.state === 'ok' ? ' Every new chat gets it.' : ''}${r.state === 'old' ? ` It is not in use any more: ${r.status === 'rejected' ? 'you declined it.' : by ? `a newer one replaced it. <button class="lnk" data-near="${esc(by.id)}">Read that one</button>` : 'a newer memory replaced it.'}` : ''}${r.path && r.path !== r.text ? ` <span class="path">${esc(r.path)}</span>` : ''}`;
  const tech = [`${r.rkind} ${r.rid}`, 'version ' + r.version, r.status, r.app !== 'other' && r.app !== 'panel' ? 'from ' + APPS[r.app] : '', r.chat && 'chat ' + r.chat, r.task && 'task ' + r.task, r.tags.length && 'tags ' + r.tags.join(', ')].filter(Boolean).join(', ');
  return `<div class="full_">${more}${why}<p class="facts">${facts}</p>${before.slice(0, 5).map(v => `<p class="was">Before ${long(until(v))}: ${esc(v.summary)}${v.text && v.text !== v.summary ? ' ' + esc(v.text.slice(0, 600)) : ''}</p>`).join('')}${S.near.length ? `<div class="near"><small>Close to it</small>${S.near.map(find).filter(Boolean).map(x => `<button data-near="${esc(x.id)}">${gl(typeOf(x))}<span>${esc(x.text)}</span></button>`).join('')}</div>` : ''}<div class="do">${!can || r.state === 'old' ? '' : (t === 'task' ? '<button class="b p" data-do="done">Mark as done</button>' : t === 'done' ? '<button class="b" data-do="undone">Open it again</button>' : '') + '<button class="b" data-do="edit">Edit</button>'}<button class="b w" data-do="ask">Ask about it</button><button class="b w" data-do="pin">${kept('pins', r.id) ? 'Unpin' : 'Pin'}</button>${can && !(r.state === 'old' && r.gone) ? '<button class="b x far" data-do="delete">Delete</button>' : ''}</div><details class="tech"><summary>Details for support</summary><p>${esc(tech)}</p></details></div>`;
}
const rowsHTML = list => `<ul class="list">${list.map(rowHTML).join('')}</ul>`;
// a list under its days: Today, Yesterday, This week, then month by month
function byDay(list, extra = '') { let now = null; const sets = []; for (const r of list) { const g = part(r.at); if (g !== now) { sets.push([g, []]); now = g; } sets[sets.length - 1][1].push(r); } return sets.map(([g, rs], i) => `<h2 class="grp">${g}${i === 0 ? extra : ''}</h2>${rowsHTML(rs)}`).join(''); }

// ------------------------------------------------------------------ a project
const TABS = [['over', 'Overview'], ['memories', 'Memories'], ['rules', 'Rules'], ['chats', 'Chats'], ['settings', 'Settings']];
const olds = P => P.records.filter(r => r.state === 'old' && !r.gone), pinned = P => P.records.filter(r => kept('pins', r.id) && !r.gone), savedSay = P => P.whyNot ? P.whyNot : P.savedAt ? `Saved ${ago(P.savedAt)}${P.savedBy && P.savedBy !== 'other' ? ' by ' + APPS[P.savedBy] : ''}` : 'Nothing saved yet';
const ofKind = r => !S.kind || (S.kind === 'perm' ? typeOf(r) !== 'task' : typeOf(r) === S.kind);
function listOf(P, above) {      // what the page lists now; above: what of it waits for an OK and stands on top, also of a search
  if (above && (S.kind || S.bin)) return []; const words = low(S.q.trim()).split(/\s+/).filter(Boolean), base = S.bin ? binOf(P) : S.kind === 'old' ? olds(P) : S.kind === 'pin' ? pinned(P) : above || S.kind === 'waiting' ? waits(P) : P.records.filter(r => (r.state === 'ok' || r.state === 'done') && ofKind(r));
  return base.filter(r => (!S.topic || r.topic === S.topic) && (!S.by || r.app === S.by) && words.every(w => hay(r).includes(w)));
}
function projectHTML(P) {
  const kid = PROJECTS.filter(x => x.parent === P.id), up = P.parent && byId(P.parent), k = waitN(P), live = P.live[0];
  const head = `<div class="top_"><div><h2>${esc(P.name)}</h2><p>${live ? `<span class="chip good"><i class="dot now"></i>${APPS[appOf(live.app)]} is working</span>` : ''}${esc(savedSay(P))}${up ? `<button class="chip" data-p="${esc(up.id)}">Inside ${esc(up.name)}</button>` : ''}${kid.map(x => `<button class="chip" data-p="${esc(x.id)}">Holds ${esc(x.name)}</button>`).join('')}</p></div>${k ? `<button class="b gold" data-go="review">Review ${num(k)}</button>` : ''}<button class="ib" data-pop="project" data-of="${esc(P.id)}" aria-haspopup="menu" aria-expanded="false" aria-label="More for ${esc(P.name)}">${icon('dots')}</button></div>`;
  if (!P.ready) return `<div class="in">${head}<p class="none">Reading its memories…</p></div>`;
  if (NO_PAGE.has(P.state)) return `<div class="in">${head}<p class="none">Nothing of it can be shown here. If you moved or deleted the folder, Project Memory Setup can move the project along with it or forget it.</p><div class="do"><button class="b p" data-setup="${P.state === 'unreadable' ? 'diagnostics' : 'move'}">Open Setup</button></div></div>`;
  if (S.check || S.chat) return `<div class="in"><div id="body">${S.check ? checkHTML() : talkHTML(P)}</div></div>`;
  const n = { memories: total(P), rules: givenTo(P).length };
  return `<div class="in">${head}<div class="tabs" role="tablist">${TABS.map(([k_, t]) => `<button role="tab" data-tab="${k_}" aria-selected="${S.tab === k_}">${t}${n[k_] ? `<small>${num(n[k_])}</small>` : ''}</button>`).join('')}</div>${S.tab === 'memories' ? toolsHTML(P) : ''}<div id="body">${bodyHTML(P)}</div></div>`;
}
const bodyHTML = P => ({ over: overHTML, memories: memoriesHTML, rules: rulesHTML, chats: chatsHTML, settings: settingsHTML })[S.tab](P);

// ---- the first page of a project: its four buckets, what waits, how full its chats are, what it is about
const fourTiles = P => { const b = buckets(P), wk = freshIn(P, 7), last = P.points[0]; return `<div class="tiles">${BUCKETS.map(([k, name, s]) => `<button class="tile" style="--c:var(--${k})" data-bucket="${k}" data-of="${esc(P.id)}"><span class="what">${icon(k, 17)}${s}</span><span class="big">${num(b[k])}</span><span class="sub">${k === 'perm' ? (wk ? `<b>+${num(wk)}</b> this week` : 'none new this week') : k === 'work' ? (b.work === 1 ? 'open task' : 'open tasks') : k === 'point' ? (last ? ago(last.created_ms) : 'none yet') : b.ok ? 'not in use yet' : 'nothing waits'}</span></button>`).join('')}</div>`; };
function liveHTML(P) {
  const last = P.points[0]; return P.live.map(c => { const known = c.window_known && c.window_tokens > 0, pc = known ? Math.min(100, Math.round(c.used_tokens / c.window_tokens * 100)) : 0; return `<div class="flag"><b>${APPS[appOf(c.app)]} is working here now</b><p>${known ? `Its room is ${pc}% full.` : c.used_tokens ? `It holds about ${num(c.used_tokens / 1000)},000 tokens.` : 'How full its room is can’t be measured.'}${last ? ` The last checkpoint was ${ago(last.created_ms)}.` : ''}</p>${known ? meter(pc, 100, pc + '% full', pc > 79 ? 'work' : 'point') : ''}</div>`; }).join('');
}
const box = (title, body, more = '', at_ = '') => `<section class="box"><header>${at_ ? icon(at_, 18) : ''}<h3>${title}</h3>${more}</header>${body}</section>`, goTo = (attrs, words) => `<button class="go" ${attrs}>${words}${icon('right', 17)}</button>`;
// a month: the week in one number, then the thirty days. After a quiet month the year is shown instead
const monthHTML = (days, what, colour, none) => days.some(Boolean) ? weekHTML(days) + dayChart(days, what, colour) : none;
function quietHTML(list) { const year = perMonth(list), n = year.reduce((s, x) => s + x, 0), at = list.reduce((m, r) => Math.max(m, r.at || 0), 0); return `<p>Nothing new in the last 30 days.${at ? ` The newest is from ${long(at)}.` : ''}</p>${n ? dayChart(year, ['memory', 'memories'], 'perm', true) : ''}`; }
function weekHTML(list) { const a = list.slice(-7).reduce((s, x) => s + x, 0), b = list.slice(-14, -7).reduce((s, x) => s + x, 0); return `<p class="fact"><b>${num(a)}</b><span>in the last seven days, ${against(a, b)}</span></p>`; }
const rulesShare = P => { const pc = P.ruleBytes / CHAT_START * 100; return pc < 1 ? 'under 1%' : Math.round(pc) + '%'; };
function overHTML(P) {
  if (!total(P) && !P.checkpoints) return `${liveHTML(P)}${emptyHTML('perm', 'Nothing is saved here yet', 'Open a chat in this project’s folder and work as usual. What lasts is saved by itself, and shows up here as stars on its globe.')}`;
  const w = waits(P), days = perDay(alive(P)), g = sky.get(P.id), rest = n => n === REST ? 2 : n === 'General' ? 1 : 0, topics = (g ? g.topics : []).map(t => [t.name, t.list.filter(r => r.state !== 'deleted').length]).filter(x => x[1]).sort((a, b) => rest(a[0]) - rest(b[0]) || b[1] - a[1]).slice(0, 7), most = Math.max(1, ...topics.map(x => x[1]));
  const by = {}; for (const r of alive(P)) if (r.app !== 'other') by[r.app] = (by[r.app] || 0) + 1; const apps = Object.keys(by).sort((a, b) => by[b] - by[a]), top = by[apps[0]] || 1, known = apps.reduce((s, a) => s + by[a], 0), rules = givenTo(P), newest = P.records.filter(r => r.state === 'ok' || r.state === 'done').slice(0, 5);
  return `${fourTiles(P)}${liveHTML(P)}${w.length ? `<div class="row2" style="margin-top:22px"><h2>Waiting for your OK</h2><span>Chats use these only after you accept them</span></div><div class="wait_"><ul>${w.slice(0, 3).map(rowHTML).join('')}</ul></div>${w.length > 3 ? `<p class="tiny">${goTo('data-go="review"', `All ${num(w.length)} in Review`)}</p>` : ''}<div style="height:16px"></div>` : ''}
<div class="duo">${box('Memories saved', monthHTML(days, ['memory', 'memories'], 'perm', quietHTML(alive(P))), '', 'perm')}${topics.length ? box('What it is about', topics.map(([t, n]) => `<button class="topic" data-topic="${esc(t)}"><span>${esc(t)}</span><b>${num(n)}</b>${meter(n, most, `${n} memories`, 'perm')}</button>`).join(''), '', 'map') : ''}
${box('What a new chat gets', rules.length ? `<p class="fact"><b>${KB(P.ruleBytes)}</b><span>of 256 KB, ${TOKENS(P.ruleBytes)}</span></p>${meter(P.ruleBytes, CHAT_START, rulesShare(P) + ' of the room', 'perm', P.ruleBytes > CHAT_START * .6 ? 'see' : '')}<p class="tiny">${many(rules.length, 'decision or rule', 'decisions and rules')}, in full, before it does anything. ${rulesShare(P)} of what a new chat can take in.</p>` : '<p>No decision or rule applies here yet. When you accept one, every new chat gets it.</p>', rules.length ? goTo('data-tab="rules"', 'Rules') : '', 'rules')}${apps.length ? box('Who saved it', apps.map(a => `<button class="topic" data-kindby="${a}"><span>${a === 'panel' ? 'You, in this panel' : APPS[a]}</span><b>${num(by[a])}</b>${meter(by[a], top, `${by[a]} memories`, 'point')}</button>`).join('') + (known < total(P) ? `<p class="tiny">${num(total(P) - known)} more are from before this was noted.</p>` : ''), '', 'chat') : ''}</div>
${newest.length ? `<div class="row2"><h2>Newest</h2><div class="gap"></div>${goTo('data-tab="memories"', `All ${num(total(P))}`)}</div>${rowsHTML(newest)}` : ''}<div id="acts" hidden></div>`;
}

// ---- its memories: which kinds, about what, saved by whom, and the words to look for
function toolsHTML(P) {
  const c = {}; for (const r of alive(P)) { const t = typeOf(r); c[t] = (c[t] || 0) + 1; } for (const g of P.more) c[g.type] = (c[g.type] || 0) + g.n; const old = olds(P).length, pins = pinned(P).length, bin = binOf(P).length;
  const chip = (k, name, n, mark_ = '') => `<button data-kind="${k}" aria-pressed="${S.kind === k || k === 'all' && !S.kind && !S.bin}">${mark_}${name}<b>${num(n)}</b></button>`, opt = (v, t, on) => `<option value="${esc(v)}"${on ? ' selected' : ''}>${esc(t)}</option>`;
  const g = sky.get(P.id), rest = n => n === REST ? 2 : n === 'General' ? 1 : 0, topics = (g ? g.topics : []).filter(t => t.list.some(r => r.state !== 'deleted')).map(t => t.name).sort((a, b) => rest(a) - rest(b) || a.localeCompare(b)), by = [...new Set(alive(P).map(r => r.app))].filter(a => a !== 'other');
  return `<div class="kinds" role="group" aria-label="Kinds of memory">${chip('all', 'Everything', total(P))}${S.kind === 'perm' ? chip('perm', 'Permanent', buckets(P).perm) : ''}${['decision', 'rule', 'note', 'task', 'done', 'source', 'waiting'].filter(t => c[t]).map(t => chip(t, LABELS[t], c[t], gl(t))).join('')}${old ? chip('old', 'Replaced', old) : ''}${pins ? chip('pin', 'Pinned', pins, icon('pin', 15)) : ''}</div>
<div class="tools_" style="margin-top:12px"><label class="look">${icon('find')}<input id="look" type="search" placeholder="Search here" value="${esc(S.q)}" aria-label="Search in this project"></label>${topics.length > 1 ? `<span class="sel"><select data-pick="topic" aria-label="Topic">${opt('', 'Every topic', !S.topic)}${topics.map(t => opt(t, t, S.topic === t)).join('')}</select></span>` : ''}${by.length > 1 ? `<span class="sel"><select data-pick="by" aria-label="Saved by">${opt('', 'Saved by any app', !S.by)}${by.map(a => opt(a, a === 'panel' ? 'By you' : 'By ' + APPS[a], S.by === a)).join('')}</select></span>` : ''}${bin ? `<button class="b w" data-act="bin" aria-pressed="${S.bin}">Recently deleted ${num(bin)}</button>` : ''}</div>`;
}
function matchHTML(k) {
  const what = S.kind === 'old' ? many(k, 'memory that was replaced', 'memories that were replaced') : S.kind === 'pin' ? many(k, 'pinned memory', 'pinned memories') : S.kind === 'perm' ? many(k, 'permanent memory', 'permanent memories') : S.kind ? many(k, ...NAMES[S.kind]) : S.topic || S.by || S.q ? many(k, 'memory', 'memories') : '';
  return what + (S.topic ? ' about ' + esc(S.topic.toLowerCase()) : '') + (S.by ? ', ' + savedBy(S.by) : '') + (S.q.trim() ? ` ${k === 1 ? 'says' : 'say'} “${esc(S.q.trim())}”` : '');
}
function memoriesHTML(P) {
  const w = listOf(P, true), list = listOf(P), all = !S.kind && !S.topic && !S.by && !S.q.trim() && !S.bin, more = P.more.reduce((s, g) => s + g.n, 0); let out = '';
  if (!all) out += `<h2 class="grp">${S.bin ? 'Recently deleted' : matchHTML(w.length + list.length)}<span>${S.bin ? `No chat gets these any more. After ${KEPT_DAYS} days they are erased for good` : ''}</span><button data-act="clear">${S.bin ? 'Back to its memories' : 'Show all'}</button></h2>`;
  if (w.length) out += `<h2 class="grp">Waiting for your OK <span>Chats use these only after you accept them</span></h2>${rowsHTML(w)}`;
  if (!list.length && !w.length) out += `<p class="none">${S.bin && !S.q.trim() ? `Nothing was deleted in the last ${KEPT_DAYS} days.` : S.bin ? 'None of the deleted ones says that.' : all ? 'Nothing is saved here yet. The next chat that works in this project starts its memory.' : 'Nothing here says that. Try another word, or look in every project with Find anything.'}</p>`;
  out += S.bin ? list.length ? rowsHTML(list.slice(0, S.shown)) : '' : byDay(list.slice(0, S.shown));
  return out + (list.length > S.shown ? '<p id="tail" class="foot">More follow…</p>' : `<p class="foot">${all && list.length ? 'That is everything it remembers.' : ''}${more && all ? ` ${num(more)} of the oldest are not in this list. Find anything still finds them.` : ''}</p>`) + '<div id="acts" hidden></div>';
}
function rulesHTML(P) {
  const list = givenTo(P).sort((a, b) => S.big ? (P.bytes.get(b.id) || 0) - (P.bytes.get(a.id) || 0) : b.at - a.at);
  if (!list.length) return '<p class="none">No decision or rule applies here yet. When you accept one, every new chat gets it.</p>';
  return `${box(list.length === 1 ? 'Every new chat gets this one in full' : `Every new chat gets these ${num(list.length)} in full`, `<p class="fact"><b>${KB(P.ruleBytes)}</b><span>of 256 KB, ${rulesShare(P)} of what a new chat can take in, ${TOKENS(P.ruleBytes)}</span></p>${meter(P.ruleBytes, CHAT_START, rulesShare(P) + ' used', 'perm', P.ruleBytes > CHAT_START * .6 ? 'see' : '')}${P.writable && list.length > 1 ? '<div class="do"><button class="b p" data-act="check">Go through them one by one</button></div>' : ''}`, '', 'rules')}
<div class="row2"><h2>${list.length === 1 ? 'The rule' : 'Decisions and rules'}</h2><div class="gap"></div>${list.length > 2 ? `<div class="seg" role="group" aria-label="Order"><button data-act="${S.big ? 'big' : ''}" aria-pressed="${!S.big}">Newest first</button><button data-act="${S.big ? '' : 'big'}" aria-pressed="${S.big}">Longest first</button></div>` : ''}</div>${rowsHTML(list)}<div id="acts" hidden></div>`;
}
function checkHTML() {
  const c = S.check, r = c.list[c.i], top = `<button class="crumb" data-act="uncheck">${icon('back')}Rules</button><div class="pips" aria-hidden="true">${c.list.map((x, i) => `<i class="${c.said[x.id] || (i === c.i ? 'n' : '')}"></i>`).join('')}</div>`;
  if (!r) { const d = Object.values(c.said).filter(x => x === 'd').length; return `${top}<div class="ask"><p class="big">Done. You kept ${num(c.list.length - d)} and dropped ${num(d)}.</p><div class="do"><button class="b p" data-act="uncheck">Back to the rules</button></div></div>`; }
  const v = (r.versions && r.versions[0]) || { summary: r.text, text: r.more }, more = v.text && v.text !== v.summary ? v.text : '';
  return `${top}<div class="ask"><div class="big${v.summary.length > 200 ? ' long' : ''}">${esc(v.summary)}</div><div class="also">${more ? `<p class="more">${esc(more)}</p>` : ''}<p>${A_[r.kind]} since ${long(r.at)}${r.app === 'other' ? '' : ', ' + savedBy(r.app)}.</p></div>
<div class="do"><button class="b p" data-act="keep">Keep it</button><button class="b" data-act="drop">Drop it</button><button class="b w" data-act="skip">Not sure</button><span class="far" style="color:var(--ink2)">${c.i + 1} of ${c.list.length}</span></div></div>`;
}

// ---- chats: who works here now, the kept ones to read and search, and the notes that still have to be sorted
const CH = { key: '', data: null, error: '' }, TALK = { key: '', data: null, error: '' };
// a line of a chat without the marks of its formatting (bold, headings, tables, links): the page shows it as words
const noMarks = t => String(t || '').replace(/!?\[([^\]]*)\]\((?:<[^>]*>|[^)\s]*)\)?/g, '$1').replace(/(^|\s)#{1,6}\s/g, '$1').replace(/\*\*|__|`+|(^|\s)\|[\s|:-]*/g, '$1').replace(/\s+/g, ' ').trim();
const chatsNow = () => { if (S.view !== 'project' || S.tab !== 'chats' || S.chat || !$('#body')) return; const html = chatsHTML(S.P), a = document.activeElement, at_ = a && a.id === 'look' ? a.selectionStart : null; drawn = ''; fill($('#body'), html); if (at_ !== null) { const el = $('#look'); if (el) { el.focus({ preventScroll: true }); el.setSelectionRange(at_, at_); } } };
function loadChats(P, q, again) {
  const key = P.id + '|' + q; if (CH.key === key && !again) return; if (CH.key !== key) Object.assign(CH, { key, error: '', data: q && CH.key.startsWith(P.id) ? CH.data : null });
  api(`/api/chats?project=${P.id}&words=${encodeURIComponent(q)}`).then(out => { if (CH.key === key) CH.data = out; }).catch(e => { if (CH.key === key) CH.error = e.message; }).finally(() => { if (CH.key === key && S.P === P) chatsNow(); });
}
function chatsHTML(P) {
  const q = S.cq.trim(); loadChats(P, q); const d = CH.data, list = (d && d.chats) || [], keeps = P.copy && P.copy.keeps, w1 = q.split(/\s+/)[0];
  const chats = CH.error ? `<p class="none">${esc(CH.error)}</p>` : !d ? '<p class="none">Reading the kept chats…</p>' : list.length ? `<h2 class="grp">${q ? many(d.total, 'chat says that', 'chats say that') : 'Kept word for word, on this computer only'}</h2><div class="list">${list.map(c => `<button class="chat" data-chat="${esc(c.chat_key)}"><b>${esc(noMarks(c.title) || 'A chat')}</b><span>${when(c.to_ms)}</span><q>${q ? hit(noMarks(c.line), w1) : esc(noMarks(c.line))}</q><span>${APPS[hostApp(c.chat_key)]}, ${many(c.exchanges, 'message', 'messages')}</span></button>`).join('')}</div>`
    : q ? '<p class="none">No kept chat says that.</p>' : `<h2 class="grp">Kept chats</h2><p class="none">${keeps ? 'None yet. From the next message on, what you and the AI say here is kept, on this computer only.' : 'This project keeps no copy of its chats. With a copy, you and your AI can look up what was said. It stays on this computer.'}</p>${!keeps && P.writable && P.copy ? '<div class="do"><button class="b" data-copy="1">Keep a copy from now on</button></div>' : ''}`;
  const early = q ? '' : earlierHTML(P), quiet = early.startsWith('<p');       // an offer, its progress and its result come first; done once, only a way to look again is left
  return `<div class="tools_"><label class="look">${icon('find')}<input id="look" type="search" placeholder="Search in chats" value="${esc(S.cq)}" aria-label="Search in this project’s chats"></label></div>` + (q ? '' : liveHTML(P)) + (quiet ? '' : early) + chats + (q ? '' : (quiet ? early : '') + sortHTML(P) + othersHTML(P, new Set(list.map(c => c.chat_key))));
}
// chats from before the copy began: they are still in the apps' own logs, and one click brings this project's in
const EARLY = {};
async function readEarlier(P, first) {
  const e = EARLY[P.id] = EARLY[P.id] || { run: null, ask: false, busy: false }; if (first && e.known) return; e.known = true;
  try { e.run = (await api('/api/earlier-chats?project=' + P.id)).earlier; } catch (x) { return; }
  if (S.P === P) chatsNow(); if (e.run && ['running', 'stopping'].includes(e.run.state)) watchEarlier(P);
}
async function watchEarlier(P) {
  const e = EARLY[P.id]; if (e.watching) return; e.watching = true;
  while (e.run && ['running', 'stopping'].includes(e.run.state) && !SESSION.closed) { await new Promise(r => setTimeout(r, 1200)); if (document.hidden) continue; try { e.run = (await api('/api/earlier-chats?project=' + P.id)).earlier; } catch (x) { break; } if (S.P === P) chatsNow(); }
  e.watching = false; CH.key = ''; if (S.P === P) chatsNow(); refresh([P]);
}
// the same for every project that keeps a copy and never had it done, one after the other, while this page is open
const EVERY = { on: false, list: [], i: 0, kept: 0, chats: 0, projects: 0, halt: false };
const without = P => PROJECTS.filter(Q => Q !== P && Q.copy && Q.copy.keeps && Q.writable && !kept('broughtIn', Q.id));
async function bringEverywhere(P) {
  if (EVERY.on) return; Object.assign(EVERY, { on: true, list: [P, ...without(P)], i: 0, kept: 0, chats: 0, projects: 0, halt: false }); EARLY[P.id].ask = false;
  for (EVERY.i = 0; EVERY.i < EVERY.list.length && !EVERY.halt; EVERY.i++) {
    const Q = EVERY.list[EVERY.i], e = EARLY[Q.id] = EARLY[Q.id] || { run: null, ask: false, busy: false, known: true };
    try {
      e.run = (await api('/api/earlier-chats-start', { project: Q.id, confirm: true })).earlier; chatsNow();
      while (['running', 'stopping'].includes(e.run.state) && !SESSION.closed) { await new Promise(r => setTimeout(r, 900)); e.run = (await api('/api/earlier-chats?project=' + Q.id)).earlier; chatsNow(); }
    } catch (x) { toast(`${Q.name}: ${x.message}`); if (SESSION.closed) break; continue; }
    e.seen = e.run.started_ms; EVERY.kept += e.run.kept; EVERY.chats += e.run.kept ? e.run.read : 0; EVERY.projects += e.run.kept ? 1 : 0; if (e.run.state === 'done') keep('broughtIn', Q.id, true); refresh([Q]);
  }
  EVERY.on = false; EVERY.done = true; CH.key = ''; chatsNow();
}
async function bringEarlier(P) {
  const e = EARLY[P.id]; if (e.busy) return; e.busy = true; chatsNow();
  try { e.run = (await api('/api/earlier-chats-start', { project: P.id, confirm: true })).earlier; e.ask = false; watchEarlier(P); } catch (x) { toast(x.message); }
  e.busy = false; chatsNow();
}
function earlierHTML(P) {
  if (!(P.copy && P.copy.keeps && P.writable)) return '';
  const e = EARLY[P.id]; if (!e || !e.known) { readEarlier(P, true); return ''; }
  const r = EVERY.on ? (EARLY[(EVERY.list[EVERY.i] || P).id] || {}).run : e.run, box = (b, p, d = '') => `<div class="flag" style="margin:6px 0 30px" id="earlier"><b>${b}</b>${p ? `<p>${p}</p>` : ''}${d}</div>`, say = a => a.filter(Boolean).join(' ');
  if (EVERY.done) return box(EVERY.kept ? 'Earlier chats are in' : 'Nothing new', EVERY.kept ? `${many(EVERY.kept, 'message', 'messages')} from ${many(EVERY.chats, 'chat', 'chats')} in ${many(EVERY.projects, 'project', 'projects')}. Your chats can look them up now.` : 'No earlier chats were found on this computer.', '<div class="do"><button class="b w" data-act="allseen">OK</button></div>');
  if (EVERY.on || r && ['running', 'stopping'].includes(r.state)) {
    if (!r) return box('Bringing in earlier chats', 'Starting…');
    const pc = r.chats || r.looked_at >= r.logs && r.logs ? 30 + 70 * (r.chats ? r.read / r.chats : 1) : r.logs ? 30 * r.looked_at / r.logs : 0;
    const Q = EVERY.on ? EVERY.list[EVERY.i] : null, stay = Q ? 'Keep the control panel open until it is done.' : 'You can leave this page.';
    return box(Q ? `Bringing in earlier chats: ${esc(Q.name)}, ${EVERY.i + 1} of ${EVERY.list.length}` : 'Bringing in earlier chats', r.chats ? `Reading chat ${num(Math.min(r.read + 1, r.chats))} of ${num(r.chats)}. ${many(EVERY.on ? EVERY.kept + r.kept : r.kept, 'message', 'messages')} so far. ${stay}` : `Looking for ${Q ? 'its' : 'this project’s'} chats: ${num(r.looked_at)} of ${num(r.logs)} logs. ${Q ? stay : ''}`,
      `<div class="meter" role="img" aria-label="${Math.round(pc)}% done"><i style="width:${Math.max(1, Math.min(100, pc))}%"></i></div><div class="do"><button class="b" data-act="stopearly"${r.state === 'stopping' ? ' disabled' : ''}>${r.state === 'stopping' ? 'Stopping…' : 'Stop'}</button></div>`);
  }
  if (r && r.state !== 'running' && e.seen !== r.started_ms) {
    const more = say([r.already ? `${many(r.already, 'message was', 'messages were')} here already.` : '', r.forgotten ? `${many(r.forgotten, 'message you forgot stays', 'messages you forgot stay')} forgotten.` : '', r.left ? `The copy is full: ${many(r.left, 'message', 'messages')} did not fit.` : '',
      r.packed ? `${many(r.packed, 'older Codex log is', 'older Codex logs are')} packed, and nothing on this computer can unpack ${r.packed === 1 ? 'it' : 'them'}.` : '', r.unreadable ? `${many(r.unreadable, 'log', 'logs')} could not be read.` : '']);
    const got = r.kept ? `${many(r.kept, 'message', 'messages')} from ${many(r.read, 'chat', 'chats')}${r.from_ms ? `, ${when(r.from_ms)} to ${when(r.to_ms)}` : ''}. Your chats can look them up now.` : r.chats ? '' : 'No earlier chat of this project was found on this computer.';
    return box(r.state === 'failed' ? 'It ended early' : r.state === 'stopped' ? 'Stopped. What was brought in stays' : r.kept ? 'Earlier chats are in' : 'Nothing new', say([got, more]), '<div class="do"><button class="b w" data-act="seenearly">OK</button></div>');
  }
  if (e.ask) return box('Bring in what was said before?', 'Claude Code and Codex keep their own record of your chats on this computer. This reads the ones of this project, and keeps what you wrote and the final answers, like it does with new chats. Passwords and keys are blanked. Nothing leaves this computer, and you can forget any of it later. A chat or a message you forgot stays forgotten.', `<div class="do"><button class="b p" data-act="doearly"${e.busy ? ' disabled' : ''}>${e.busy ? 'Starting…' : 'Bring them in'}</button>${without(P).length ? `<button class="b" data-act="allearly">For all my ${num(without(P).length + 1)} projects</button>` : ''}<button class="b w" data-act="noearly">Not now</button></div>`);
  return kept('broughtIn', P.id) ? '<p class="do" style="margin:14px 0 22px"><button class="b" data-act="askearly">Look for earlier chats again</button></p>' : box('Chats from before', 'This copy starts on the day you turned it on. What was said here before that can be brought in too.', '<div class="do"><button class="b" data-act="askearly">Bring in earlier chats</button></div>');
}
// chats of which no copy is kept: when, with which app, how full their room got and how often they were kept safe
function othersHTML(P, known) {
  const live = Date.now() - 15 * 6e4, all = (P.watches || []).filter(w => w.updated_ms && w.updated_ms < live && !known.has(w.chat)).sort((a, b) => b.updated_ms - a.updated_ms), saved = {}; for (const c of P.points) if (c.chat) saved[c.chat] = (saved[c.chat] || 0) + 1;
  return all.length ? `<details class="others" data-fold="others"><summary>${many(all.length, 'other chat was', 'other chats were')} here, without a copy</summary><ul>${all.slice(0, 40).map(w => { const pc = w.window_known && w.window_tokens > 0 && w.used_tokens ? Math.min(100, Math.round(w.used_tokens / w.window_tokens * 100)) : 0, n = saved[w.chat], c = (w.compactions || []).length; return `<li>${APPS[appOf(w.app)]}, ${ago(w.updated_ms)}${pc ? `, its room was ${pc}% full` : ''}${n ? `, ${many(n, 'checkpoint', 'checkpoints')}` : ''}${c ? `, cleared up ${c === 1 ? 'once' : c + ' times'}` : ''}</li>`; }).join('')}</ul></details>` : '';
}
// notes of earlier chats that never became memories: one chat, started from here with the person's yes, sorts them
const ENDED = { done: 'All sorted', stopped: 'Stopped', timed_out: 'Stopped: its half hour was over', failed: 'It ended early', setup_started: 'Stopped, because Project Memory Setup started changing things', panel_closed: 'Stopped when the panel closed' };
const SIGN_IN = { 'claude-code': 'claude auth login', codex: 'codex login' };       // a chat that ends within a minute never got as far as the notes
function sortHTML(P) {
  const t = P.tidy || {}, w = t.waiting || {}, n = w.notes_waiting || 0, run = P.catchUp && P.catchUp.run, busy = run && (run.state === 'running' || run.state === 'stopping'), pr = (run && run.progress) || {}, s = S.sort && S.sort.P === P ? S.sort : null, box = (b, p, d = '') => `<div class="flag" style="margin-top:34px"><b>${b}</b>${p ? `<p>${p}</p>` : ''}${d ? `<div class="do">${d}</div>` : ''}</div>`;
  const got = [pr.notes_waiting != null ? many(pr.notes_waiting, 'note is left', 'notes are left') : '', pr.saved ? many(pr.saved, 'memory was saved', 'memories were saved') : '', pr.proposed ? `${many(pr.proposed, 'proposal waits', 'proposals wait')} for your OK` : ''].filter(Boolean).join(', ');
  if (busy) return box(`${esc(run.app_name || 'An app')} is sorting the notes of earlier chats`, `${got ? got[0].toUpperCase() + got.slice(1) + '. ' : ''}It stops by itself, and you can leave this page.`, `<button class="b" data-act="stopsort"${run.state === 'stopping' ? ' disabled' : ''}>${run.state === 'stopping' ? 'Stopping…' : 'Stop'}</button>`);
  const end = run && ENDED[run.state] && S.seenRun !== run.started_ms ? box(ENDED[run.state], `${got ? got[0].toUpperCase() + got.slice(1) + '.' : ''}${run.state !== 'failed' ? '' : run.seconds < 60 && SIGN_IN[run.app] ? ` Most likely ${esc(run.app_name)} has to be signed in again. Open Terminal, type <code>${SIGN_IN[run.app]}</code>, press Return and sign in. Then start it here again.` : ` Open a chat with ${esc(run.app_name || 'that app')} in this project to see why.`}`, '<button class="b w" data-act="seenrun">OK</button>') : '';
  if (s && s.state === 'plan') {
    const apps = (s.plan.apps || []).filter(a => a.ready), app = apps.find(a => a.app === s.app) || apps[0];
    if (!s.plan.can || !app) return end + box('It can’t start from here now', esc(s.plan.reason || 'No app of this project can run it from here.'), '<button class="b" data-act="nosort">OK</button>');
    return end + box(`Let ${esc(app.name)} sort them?`, `It starts one chat without a window. It keeps what lasts as memories and drops the rest; what sounds like a rule waits for your OK. It changes none of your files. It uses your own ${esc(app.name)} plan, for at most ${num(s.plan.minutes || 30)} minutes.`,
      (apps.length > 1 ? `<div class="seg" role="group" aria-label="Run it with">${apps.map(a => `<button data-sortapp="${esc(a.app)}" aria-pressed="${a === app}">${esc(a.name)}</button>`).join('')}</div>` : '') + `<button class="b p" data-act="dosort"${s.busy ? ' disabled' : ''}>${s.busy ? 'Starting…' : 'Start'}</button><button class="b w" data-act="nosort">Not now</button>`);
  }
  if (!w.ready || !n) return end; const full_ = t.proposals_max > 0 && t.proposals_waiting >= t.proposals_max;
  return end + box(many(n, 'note from an earlier chat is', 'notes from earlier chats are') + ' not sorted yet', `Sorting keeps what lasts as memories and drops the rest. Chats do it a few at a time.${full_ ? ' Review is full: new rules wait until you answered some.' : ''}`, P.writable ? `<button class="b" data-act="sort"${s ? ' disabled' : ''}>${s ? 'Looking…' : 'Sort them now'}</button>` : '');
}
async function pollSort(P) {
  if (P.polling) return; P.polling = true;
  while (P.catchUp && P.catchUp.run && ['running', 'stopping'].includes(P.catchUp.run.state) && !SESSION.closed) { await new Promise(r => setTimeout(r, 5000)); if (document.hidden) continue; try { P.catchUp = (await api('/api/catch-up-status?project=' + P.id)).catch_up; } catch (e) { break; } if (S.P === P) chatsNow(); }
  P.polling = false; refresh([P]);
}
const wipe = x => `<button class="wipe" data-wipe="${x.exchange}" aria-label="Forget this message">Forget</button>`, sureOne = x => S.sure === 'm' + x.exchange ? '<li class="do"><span>Forget this message? Its words are gone for good.</span><button class="b stop" data-act="forgetone">Forget it</button><button class="b w" data-act="calm">Cancel</button></li>' : '';
function talkHTML(P) {
  const key = P.id + '|' + S.chat, back = `<button class="crumb" data-act="unchat">${icon('back')}Chats</button>`;
  if (TALK.key !== key) { Object.assign(TALK, { key, data: null, error: '' }); api(`/api/chat?project=${P.id}&chat=${encodeURIComponent(S.chat)}`).then(out => { if (TALK.key === key) TALK.data = out.chat; }).catch(e => { if (TALK.key === key) TALK.error = e.message; }).finally(() => { if (TALK.key === key && S.chat) { draw(); const m = $('.talk mark'); if (m) m.scrollIntoView({ block: 'center' }); } }); }
  const c = TALK.data, q = S.cq.trim().split(/\s+/)[0]; if (!c) return `${back}<p class="none">${esc(TALK.error || 'Opening the chat…')}</p>`;
  const first = c.items.find(x => x.who === 'person' && !x.notice), app = APPS[hostApp(c.chat_key)];
  return `${back}<div class="lead" style="margin-top:14px"><h2>${esc(first ? first.text.split('\n')[0].slice(0, 110) : 'A chat')}</h2><p>${app}, ${daysBack(c.to_ms) === 0 ? 'today' : long(c.to_ms)}, ${many(c.exchanges, 'message', 'messages')}</p></div>${c.more ? '<div class="do"><button class="b" data-act="older">Show the messages before these</button></div>' : ''}<ul class="talk">${c.items.map(x => x.notice ? `<li class="notice"><details><summary>A notice from the app</summary><span>${esc(x.text.slice(0, 4000))}</span>${wipe(x)}</details></li>${sureOne(x)}` : `<li class="${x.who === 'person' ? 'you' : 'ai'}"><small>${x.who === 'person' ? 'You' : app}</small><span>${q && q.length > 1 ? hit(x.text, q) : esc(x.text)}${x.cut_at ? ' <em>(the rest was too long to keep)</em>' : ''}</span>${wipe(x)}</li>${sureOne(x)}`).join('')}</ul><div class="do" style="margin-top:34px">${S.sure === 'chat' ? '<span>Forget this chat? Its words are gone for good. The memories it led to stay.</span><button class="b stop" data-act="forget">Forget it</button><button class="b w" data-act="calm">Cancel</button>' : '<button class="b x" data-act="sureforget" style="margin-left:-10px">Forget this chat</button>'}</div>`;
}
