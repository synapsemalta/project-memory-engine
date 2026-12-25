// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// ------------------------------------------------------------------ small pictures of numbers
// One row of numbers, one colour (--c): the last seven days in full, the days before paler. Every bar says its own number
// when the mouse is on it (data-tip), and every picture says in words what it shows.
const dayAt = back => midnight(Date.now()) - back * DAY + DAY / 2, dayName = back => back === 0 ? 'Today' : back === 1 ? 'Yesterday' : new Date(dayAt(back)).toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long' });
const tip = (a, b) => `data-tip="${esc(a + (b ? '|' + b : ''))}"`, share = (x, of) => of > 0 ? Math.min(100, x / of * 100) : 0;
// thirty small bars. from: how many of these days are known at all (the older ones are left open, not shown as nothing)
function spark(list, what, colour, from = list.length) {
  const n = list.length, top = Math.max(1, ...list), sum = list.reduce((s, x) => s + x, 0);
  return `<span class="spark" style="--c:var(--${colour})" role="img" aria-label="${esc(`${many(sum, ...what)} in the last ${Math.min(n, from)} days`)}">${list.map((x, i) => { const back = n - 1 - i; return back >= from ? '<span class="no"></span>' : `<span${back < 7 ? ' class="new"' : ''} ${tip(many(x, ...what), dayName(back))}>${x ? `<i style="height:${Math.max(9, x / top * 100).toFixed(1)}%"></i>` : ''}</span>`; }).join('')}</span>`;
}
const ROUND = [2, 4, 6, 8, 10, 12, 16, 20, 30, 40, 50, 60, 80, 100, 120, 150], roundTop = most => { let k = 1; while (most > 100 * k) k *= 10; return ROUND.map(x => x * k).find(x => x >= most); };
// the last twelve months, for a project that was quiet lately
const perMonth = list => { const now = new Date(), out = Array(12).fill(0); for (const r of list) { const d = new Date(r.at), back = (now.getFullYear() - d.getFullYear()) * 12 + now.getMonth() - d.getMonth(); if (back >= 0 && back < 12) out[11 - back]++; } return out; };
const monthAt = back => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth() - back, 1); }, monthName = back => monthAt(back).toLocaleDateString('en-GB', { month: 'long', year: 'numeric' });
// the same thirty days, large: three quiet lines, a date now and then; or twelve months
function dayChart(list, what, colour, months) {
  const name = months ? monthName : dayName, n = list.length, top = roundTop(Math.max(...list, 1)), sum = list.reduce((s, x) => s + x, 0), at = [n - 1, Math.round((n - 1) * .66), Math.round((n - 1) * .33), 0];
  return `<div class="chart" style="--c:var(--${colour})"><div class="plot" aria-hidden="true">${[0, .5, 1].map(k => `<u style="bottom:${k * 100}%"><b>${num(top * k)}</b></u>`).join('')}<div class="bars">${list.map((x, i) => { const back = n - 1 - i; return `<span${months || back < 7 ? ' class="new"' : ''} ${tip(many(x, ...what), name(back))}>${x ? `<i style="height:${Math.max(2, x / top * 100).toFixed(1)}%"></i>` : ''}</span>`; }).join('')}</div></div>
<div class="days" aria-hidden="true">${at.map(back => `<b style="left:${((n - 1 - back + (back ? .5 : 1)) / n * 100).toFixed(1)}%">${months ? monthAt(back).toLocaleDateString('en-GB', { month: 'short' }) : back ? short(dayAt(back)) : 'Today'}</b>`).join('')}</div>
<table class="hide"><caption>${esc(`${many(sum, ...what)} in ${n} ${months ? 'months' : 'days'}`)}</caption>${list.map((x, i) => x ? `<tr><th>${name(n - 1 - i)}</th><td>${num(x)}</td></tr>` : '').join('')}</table></div>`;
}
const meter = (part_, of, says, colour, cls = '') => `<div class="meter${cls ? ' ' + cls : ''}"${colour ? ` style="--c:var(--${colour})"` : ''} role="img" aria-label="${esc(says)}">${part_ > 0 ? `<i style="width:${share(part_, of).toFixed(1)}%"></i>` : ''}</div>`;
// how much more or less than the week before, in words
const against = (a, b) => a === b ? (a ? 'as many as the week before' : 'nothing the week before either') : a > b ? `${num(a - b)} more than the week before` : `${num(b - a)} fewer than the week before`;

// ---- the small window with words beside the mouse: for a bar, for a star of a globe, for a button of the folded menu
let tipFor = null;
function showTip(html, x, y, below) {
  const el = $('#tip'); el.innerHTML = html; el.hidden = false; const w = el.offsetWidth, h = el.offsetHeight, up = !below && y - h - 14 > 6;
  el.style.transform = `translate(${Math.round(clamp(x - w / 2, 8, innerWidth - w - 8))}px,${Math.round(up ? y - h - 12 : Math.min(innerHeight - h - 8, y + 20))}px)`;
}
function hideTip() { tipFor = null; $('#tip').hidden = true; $('#tip').classList.remove('held'); }
// a name that does not fit is said in full
const cutName = target => { const el = target.closest('.it'), name = el && $('span', el); return name && name.scrollWidth > name.clientWidth + 1 ? name : null; };
const tipWords = el => { const [a, b] = (el.dataset.tip || el.textContent).split('|'); return `<b>${esc(a)}</b>${b ? `<small>${esc(b)}</small>` : ''}`; };
// a bar says its number above itself; true when there was something to say
function tipAt(target) {
  const el = target && target.closest && (target.closest('[data-tip]') || cutName(target)); if (!el) { if (tipFor) hideTip(); return false; } if (el === tipFor) return true;
  const b = el.getBoundingClientRect(); tipFor = el; if (el.closest('#rail')) { showTip(tipWords(el), 0, 0); const t = $('#tip'); t.style.transform = `translate(${Math.round(b.right + 12)}px,${Math.round(b.top + b.height / 2 - t.offsetHeight / 2)}px)`; return true; }
  const bar = $('i', el), top = bar ? bar.getBoundingClientRect().top : b.top; showTip(tipWords(el), b.left + b.width / 2, top); return true;
}
