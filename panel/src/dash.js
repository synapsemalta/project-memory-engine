// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// ------------------------------------------------------------------ the dashboard: what every project remembers, in four numbers, and what matters now
const hueOf = P => `--h:${HUES[P.index % HUES.length]}`;
const SORTS = [['saved', 'Last saved first'], ['name', 'By name'], ['most', 'Most memories first'], ['ok', 'Waiting for you first']];
const orderNow = () => S.order || SORTS.map(x => x[0]).find(k => layer('sort' + k, false)) || 'saved';
function setOrder(k) { S.order = k; if (SORTS.some(x => x[0] === k)) uiSet('layers', { ...(UI.layers || {}), ...Object.fromEntries(SORTS.map(([x]) => ['sort' + x, x === k])) }); draw(true); }
function inOrder() {
  const by = orderNow(), n = new Map(PROJECTS.map(P => [P, buckets(P)])), late = (a, b) => b.savedAt - a.savedAt;
  return PROJECTS.slice().sort((a, b) => (by === 'name' ? a.name.localeCompare(b.name) : by === 'most' ? total(b) - total(a) : by === 'rules' ? b.ruleBytes - a.ruleBytes : by === 'saved' ? 0 : n.get(b)[by] - n.get(a)[by]) || late(a, b));
}
const daysOf = (list, days = 30) => perDay(list, days), isPerm = r => !['task', 'waiting'].includes(typeOf(r));
// a project's newest 400 checkpoints are known one by one: a graph shows only the days they cover
const pointDays = Ps => Math.max(1, Math.min(30, ...Ps.filter(P => P.points.length && P.points.length < P.checkpoints).map(P => daysBack(P.points[P.points.length - 1].created_ms)))), pointsPerDay = Ps => perDay(Ps.flatMap(P => P.points.map(c => ({ at: c.created_ms }))));
const moreThis = n => n ? `<b>+${num(n)}</b> this week` : 'Nothing new this week';

function tilesHTML() {
  const all = PROJECTS.flatMap(alive), wk = midnight(Date.now()) - 6 * DAY, last = Math.max(0, ...PROJECTS.map(P => (P.points[0] || {}).created_ms || 0)), who = PROJECTS.filter(P => waitN(P)), ok = sumOf('ok'), perm = all.filter(isPerm), work = all.filter(r => typeOf(r) === 'task');
  const tile = (k, side, sub) => `<button class="tile" data-bucket="${k}" style="--c:var(--${k})"><span class="what">${icon(k)}<span class="whole">${BUCKETS.find(b => b[0] === k)[1]}</span><span class="brief">${BUCKETS.find(b => b[0] === k)[2]}</span>${icon('right', 18)}</span><span class="big">${num(sumOf(k))}</span>${side}<span class="sub">${sub}</span></button>`;
  return `<div class="tiles">${tile('perm', spark(daysOf(perm), ['memory', 'memories'], 'perm'), moreThis(perm.filter(r => r.at >= wk).length))}${tile('work', spark(daysOf(work), ['open task', 'open tasks'], 'work'), work.length || sumOf('work') ? moreThis(work.filter(r => r.at >= wk).length) : 'No open tasks')}
${tile('point', spark(pointsPerDay(PROJECTS), ['checkpoint', 'checkpoints'], 'point', pointDays(PROJECTS)), last ? `Last one ${ago(last)}` : 'None yet')}${tile('ok', `<span class="faces">${who.slice(0, 4).map(P => face(P.id, 30)).join('')}${who.length > 4 ? `<small>+${who.length - 4}</small>` : ''}</span>`, ok ? `In ${who.length === 1 ? esc(who[0].name) : num(who.length) + ' projects'}` : 'Nothing waits for you')}</div>`;
}
const SHORT = { perm: 'Permanent', work: 'Working', point: 'Checkpoints', ok: 'Your OK' };
const fourHTML = P => { const b = buckets(P); return `<div class="four">${BUCKETS.map(([k]) => `<button data-bucket="${k}" data-of="${esc(P.id)}" class="${b[k] ? k === 'ok' ? 'yes' : '' : 'zero'}" style="--c:var(--${k})"><b>${k === 'work' && !P.ready ? '…' : num(b[k])}</b><span>${SHORT[k]}</span></button>`).join('')}</div>`; };
function cardHTML(P) {
  const live = P.live[0], k = waitN(P), up = P.parent && byId(P.parent), wk = P.ready ? freshIn(P, 7) : 0, lost = NO_PAGE.has(P.state), chip = live ? `<span class="chip"><i class="dot now"></i>${APPS[appOf(live.app)]} is working</span>` : lost ? '' : P.whyNot ? '<span class="chip">Read only</span>' : '';
  return `<article class="proj${P.pale ? ' pale' : ''}" data-p="${esc(P.id)}" style="${hueOf(P)}"><div class="cover"><canvas data-globe="${esc(P.id)}" data-live="cover" aria-hidden="true"></canvas><div class="say">${chip}${up ? `<small>Part of ${esc(up.name)}</small>` : ''}<h3><button data-p="${esc(P.id)}">${esc(P.name)}</button></h3><p>${lost || P.whyNot ? esc(savedSay(P)) : P.savedAt ? `Saved ${esc(ago(P.savedAt))}` : 'Nothing saved yet'}</p></div><button class="ib" data-pop="project" data-of="${esc(P.id)}" aria-haspopup="menu" aria-expanded="false" aria-label="More for ${esc(P.name)}">${icon('dots')}</button></div>
${lost ? `<div class="four"></div><p class="none" style="padding:4px 18px 18px">Project Memory Setup can move it along with its folder, or forget it.</p>` : `${fourHTML(P)}<div class="base"><p><span>Rules every new chat gets</span><b>${P.ready ? P.ruleBytes ? KB(P.ruleBytes) : 'None yet' : '…'}</b></p>${meter(P.ruleBytes || 0, CHAT_START, `${rulesShare(P)} of what a new chat can take in`, 'perm', P.ruleBytes > CHAT_START * .6 ? 'see' : '')}</div>
<div class="endrow">${spark(P.ready ? daysOf(alive(P)) : Array(30).fill(0), ['memory', 'memories'], 'perm')}${k ? `<button class="b gold" data-go="review">Review ${num(k)}</button>` : `<small>${wk ? `<b>${num(wk)}</b> new this week` : 'Nothing new this week'}</small>`}</div>`}</article>`;
}
function tableHTML(list) {
  const by = orderNow(), th = (k, t) => `<th${by === k ? ' aria-sort="descending"' : ''}><button data-order="${k}">${t}</button></th>`;
  return `<div class="scroll"><table class="table"><thead><tr>${th('name', 'Project')}${th('perm', 'Permanent')}${th('work', 'Working')}${th('point', 'Checkpoints')}${th('ok', 'Your OK')}${th('rules', 'Rules')}<th>Last 30 days</th>${th('saved', 'Saved')}</tr></thead><tbody>${list.map(P => { const b = buckets(P); return `<tr data-p="${esc(P.id)}"><th><button data-p="${esc(P.id)}">${face(P.id, 30)}<span>${esc(P.name)}</span>${P.live.length ? '<i class="dot now"></i>' : ''}</button></th><td data-l="Permanent">${num(b.perm)}</td><td data-l="Working">${num(b.work)}</td><td data-l="Checkpoints">${num(b.point)}</td><td data-l="Your OK">${b.ok ? `<span class="num">${num(b.ok)}</span>` : '0'}</td><td data-l="Rules">${P.ruleBytes ? KB(P.ruleBytes) : 'None'}${meter(P.ruleBytes || 0, CHAT_START, rulesShare(P), 'perm')}</td><td data-l="Last 30 days">${spark(P.ready ? daysOf(alive(P)) : Array(30).fill(0), ['memory', 'memories'], 'perm')}</td><td data-l="Saved">${P.savedAt ? brief(P.savedAt) : 'Never'}</td></tr>`; }).join('')}</tbody></table></div>`;
}

// ---- beside the projects: what waits, who is working, how the month went, whether everything is fine
function waitBox() {
  const all = PROJECTS.flatMap(waits).sort((a, b) => b.at - a.at), n = waitAll(); if (!n) return box('Needs your OK', '<p>Nothing waits for you.</p>', '', 'review');
  return box('Needs your OK', `<div class="mini">${all.slice(0, 3).map(r => `<button data-go="review">${gl('waiting')}<span class="t">${esc(r.text)}</span><time>${brief(r.at)}</time><small>${esc(r.P.name)}</small></button>`).join('')}</div>`, goTo('data-go="review"', n > 3 ? `All ${num(n)}` : 'Review'), 'review');
}
function liveBox() {
  const on = PROJECTS.flatMap(P => P.live.map(c => [P, c])), late = PROJECTS.filter(P => P.savedAt).sort((a, b) => b.savedAt - a.savedAt)[0];
  if (!on.length) return box('Working now', `<p>No chat is working at this moment.${late ? ` The last one saved in ${esc(late.name)}, ${ago(late.savedAt)}.` : ''}</p>`, '', 'chat');
  return box('Working now', on.slice(0, 5).map(([P, c]) => { const known = c.window_known && c.window_tokens > 0, pc = known ? Math.min(100, Math.round(c.used_tokens / c.window_tokens * 100)) : 0, pt = P.points[0]; return `<div class="here"><p><i class="dot now"></i>${APPS[appOf(c.app)]}<small>${esc(P.name)}</small></p>${known ? meter(pc, 100, `Its room is ${pc}% full`, pc > 79 ? 'work' : 'point') : ''}<small>${known ? `Its room is ${pc}% full` : 'How full its room is can’t be measured'}${pt ? `, checkpoint ${ago(pt.created_ms)}` : ''}</small></div>`; }).join(''), '', 'chat');
}
function watchBox() {
  const d = WAT.data; if (!d) return box('Watcher', `<p>${esc(WAT.error || 'Looking at your projects…')}</p>`, '', 'watcher'); const flags = notices(d), rank = { off: 0, unknown: 0, clear: 1, amber: 2, red: 3 }, areas = (d.board || []).flatMap(p => p.areas || []), n = Math.max(0, ...areas.map(a => (a.strip || []).length)), all = [];
  for (let i = 0; i < n; i++) all.push(areas.reduce((m, a) => { const x = (a.strip || [])[(a.strip || []).length - n + i] || 'off'; return (rank[x] || 0) > (rank[m] || 0) ? x : m; }, 'off'));
  return `<section class="box">${stateHTML(d, flags)}${flags.length ? `<div class="mini">${flags.slice(0, 2).map(n => `<button data-go="watcher">${icon('warn', 17)}<span class="t">${esc(n.title)}</span><time></time><small>${esc(placesSay(n))}</small></button>`).join('')}</div>` : d.settings.enabled && n ? stripHTML({ strip: all, title: 'The last 24 hours', level: 'clear' }) + '<p class="tiny">The last 24 hours, in every project</p>' : ''}<p class="tiny">${goTo('data-go="watcher"', 'Open the Watcher')}</p></section>`;
}
function lateBox() {
  const list = events().filter(e => e.k !== 'bad').slice(0, 6); if (!list.length) return '';
  return box('Lately', `<div class="mini">${list.map(e => { const on = e.r && !e.r.gone; return `<button ${on ? `data-near="${esc(e.r.id)}"` : `data-log="${esc(e.P.id)}"`}>${markOf(e)}<span class="t">${esc(e.text)}</span><time>${brief(e.at)}</time><small>${esc(e.P.name)}</small></button>`; }).join('')}</div>`, goTo('data-go="log"', 'History'), 'log');
}
// while the projects are read: the shape of what is coming
const bone = (w, h) => `<i class="bone" style="width:${w};height:${h}px"></i>`;
const comingHTML = () => `<div class="in" aria-busy="true"><p class="hide" role="status">Reading your projects…</p><div class="tiles" aria-hidden="true">${BUCKETS.map(([k, name, s]) => `<div class="tile" style="--c:var(--${k})"><span class="what">${icon(k)}<span class="whole">${name}</span><span class="brief">${s}</span></span><span class="big">${bone('78px', 35)}</span><span class="spark"></span><span class="sub">${bone('112px', 14)}</span></div>`).join('')}</div>
<div class="split" aria-hidden="true"><div><div class="row2" style="margin-top:0"><h2>Your projects</h2><div class="gap"></div>${bone('186px', 38)}</div><div class="cards">${`<div class="proj bare"><div class="cover"><div class="say">${bone('38%', 20)}${bone('26%', 13)}</div></div><div class="bones">${bone('100%', 40)}${bone('100%', 7)}${bone('72%', 26)}</div></div>`.repeat(4)}</div></div><aside class="side">${`<div class="box">${bone('46%', 17)}${bone('100%', 13)}${bone('82%', 13)}${bone('58%', 13)}</div>`.repeat(2)}</aside></div></div>`;
function dashHTML() {
  if (S.loading) return comingHTML();
  if (!PROJECTS.length) return `<div class="in" style="--max:576px"><div class="lead" style="margin-top:9vh"><h2>No projects yet</h2><p>Set one up in Project Memory Setup, and it shows up here. From then on Claude Code, Codex, Claude Cowork and OpenClaw remember what you work on in it.</p></div><button class="b p" data-setup="setup">Open Setup</button></div>`;
  const list = inOrder(), table = layer('table', false), days = daysOf(PROJECTS.flatMap(alive)), asks = askCopy(), by = orderNow();
  return `<div class="in">${asks.length ? `<div class="hey">${icon('chat')}<p><b style="font-weight:600">Keep a copy of your chats?</b> So you can look up exactly what was said. Nothing is kept until you choose.</p><button class="b" data-go="copy">Choose</button></div>` : ''}${eveLine()}${tilesHTML()}
<div class="split${table ? ' across' : ''}"><div><div class="row2" style="margin-top:0"><h2>Your projects</h2><span>${num(PROJECTS.length)}</span><div class="gap"></div>${PROJECTS.length > 1 ? `<span class="sel"><select data-pick="order" aria-label="Order">${SORTS.map(([k, t]) => `<option value="${k}"${by === k ? ' selected' : ''}>${t}</option>`).join('')}${SORTS.some(x => x[0] === by) ? '' : '<option selected>As in the table</option>'}</select></span>` : ''}<div class="seg" role="group" aria-label="Show as"><button data-lay="cards" aria-pressed="${!table}" aria-label="Cards" ${tip('Cards')}>${icon('cards')}</button><button data-lay="table" aria-pressed="${table}" aria-label="Table" ${tip('Table')}>${icon('table')}</button></div></div>
${table ? tableHTML(list) : `<div class="cards">${list.map(cardHTML).join('')}</div>`}</div><aside class="side">${waitBox()}${liveBox()}${watchBox()}${box('Memories saved', monthHTML(days, ['memory', 'memories'], 'perm', quietHTML(PROJECTS.flatMap(alive))), '', 'perm')}${lateBox()}</aside></div></div>`;
}

// ------------------------------------------------------------------ the list behind a number of the dashboard: one bucket, over all projects
const listRows = () => { const words = low(S.q.trim()).split(/\s+/).filter(Boolean), task = S.bucket === 'work'; return PROJECTS.filter(P => !S.only || P.id === S.only).flatMap(P => P.records.filter(r => (r.state === 'ok' || r.state === 'done') && (typeOf(r) === 'task') === task)).filter(r => words.every(w => hay(r).includes(w))).sort((a, b) => b.at - a.at); };
function listBody() {
  const list = listRows(), task = S.bucket === 'work', all = PROJECTS.filter(P => !S.only || P.id === S.only).reduce((s, P) => s + buckets(P)[S.bucket], 0), left = S.q.trim() ? 0 : Math.max(0, all - list.length);
  if (!list.length) return `<p class="none">${S.q.trim() ? 'None of them says that. Try another word, or Find anything.' : task ? 'No task is open.' : 'Nothing is saved yet.'}</p><div id="acts" hidden></div>`;
  return `${byDay(list.slice(0, S.shown))}${list.length > S.shown ? '<p id="tail" class="foot">More follow…</p>' : `<p class="foot">That is all.${left ? ` ${num(left)} of the oldest are not in this list. Find anything still finds them.` : ''}</p>`}<div id="acts" hidden></div>`;
}
function listHTML() {
  if (S.loading) return dashHTML(); const task = S.bucket === 'work', n = sumOf(S.bucket);
  return `<div class="in" style="--max:1056px"><div class="lead"><h2>${task ? many(n, 'open task', 'open tasks') : many(n, 'permanent memory', 'permanent memories')}</h2><p>${task ? 'What is still to be done, in every project. Mark a task as done here, and every chat knows it.' : 'Everything your projects remember for good: decisions, rules, notes, sources and finished tasks.'}</p></div><div class="tools_"><label class="look">${icon('find')}<input id="look" type="search" placeholder="Search these" value="${esc(S.q)}" aria-label="Search these"></label>${PROJECTS.length > 1 ? `<span class="sel"><select data-pick="only" aria-label="Project"><option value="">Every project</option>${tree().map(([P]) => `<option value="${esc(P.id)}"${S.only === P.id ? ' selected' : ''}>${esc(P.name)}</option>`).join('')}</select></span>` : ''}</div><div id="body">${listBody()}</div></div>`;
}
