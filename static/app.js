/* FIELD CRM PROTOTYPE v1 - plain JS, no libraries, no external requests. */
'use strict';
const $ = (s) => document.querySelector(s);
const esc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const S = { user: null, meta: null, users: [] };
const pad = (n) => String(n).padStart(2, '0');
const iso = (d) => d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
const today = () => iso(new Date());
const addDays = (s, n) => { const d = new Date(s + 'T12:00:00'); d.setDate(d.getDate() + n); return iso(d); };
const mondayOf = (s) => { const d = new Date(s + 'T12:00:00'); return addDays(s, -((d.getDay() + 6) % 7)); };
const fmtD = (s) => (s ? new Date(String(s).slice(0, 10) + 'T12:00:00').toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }) : '');
const fmtT = (s) => { const h = Number(String(s).slice(11, 13)), m = String(s).slice(14, 16); return ((h + 11) % 12 + 1) + ':' + m + (h < 12 ? ' AM' : ' PM'); };
const fmtDT = (s) => (s ? fmtD(s) + ', ' + fmtT(s) : '');
const pct = (n, d) => (d ? Math.round(100 * n / d) : 0);

async function api(path, body) {
  const opt = { headers: { 'X-User-Id': S.user ? S.user.id : '' } };
  if (body !== undefined) { opt.method = 'POST'; opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  const j = await r.json();
  if (!r.ok) { const e = new Error(j.message || r.statusText); e.code = j.error; throw e; }
  return j;
}
let sayTimer = null;
function say(text, ok) {
  clearTimeout(sayTimer);
  $('#msg').innerHTML = text ? `<div class="${ok ? 'ok' : 'err'}" title="Click to dismiss">${ok ? 'Done: ' : 'Problem: '}${esc(text)}</div>` : '';
  if (text && ok) sayTimer = setTimeout(() => say(''), 6000);
}
// Tier is ALWAYS shown as literal text; the colour is only an extra cue.
function tier(o) {
  const t = o.tier_label || o.tier;
  if (!t) return '<span class="pill">no account</span>';
  const word = ['A', 'B', 'C', 'O'].includes(t) ? 'Tier ' + t : t;
  const letter = ['A', 'B', 'C', 'O'].includes(t) ? `<span class="tier" style="background:${esc(o.tier_colour_hex || '#555')}" title="${esc(word)} (${esc(o.tier_colour || '')})">${esc(t)}</span>`
    : `<span class="tier" style="background:${esc(o.tier_colour_hex || '#555')}" title="${esc(word)}">${esc(t.slice(0, 1))}</span>`;
  return `<span class="tierwrap">${letter}<span class="tierword">${esc(word)}</span></span>`;
}
const demo = (o) => (o.is_demo ? '<span class="demo" title="Sample row, not ACT history">DEMO</span>' : '');
const isMgr = () => S.user && S.user.role === 'manager';
const ownerSelect = (id, sel) => `<select id="${id}" name="${id}">${S.meta.users.map((u) => `<option value="${u.id}" ${u.id == sel ? 'selected' : ''}>${esc(u.name)} (${u.role})</option>`).join('')}</select>`;
const tierHex = (state) => (S.meta.tiers.find((t) => t.state === state) || {}).colour_hex || '#555';
const tierObj = (state) => { const t = S.meta.tiers.find((x) => x.state === state) || {}; return { tier: state, tier_label: t.label, tier_colour: t.colour_name, tier_colour_hex: t.colour_hex }; };
const flag = (text, kind) => `<span class="flag ${kind || 'info'}">${esc(text)}</span>`;

// ------------------------------------------------------------------ small chart helpers (every series carries a text label)
function meter(n, d, title) {
  const p = pct(n, d), cls = !d ? '' : p < 34 ? 'low' : p < 67 ? 'mid' : 'high';
  return `<div class="meter ${cls}" title="${esc(title || '')}"><div class="track"><i style="width:${p}%"></i></div><b>${d ? p + '%' : 'n/a'}</b></div><div class="muted">${n} of ${d}</div>`;
}
function stack(parts, max) {
  const tot = parts.reduce((s, p) => s + p[1], 0), base = max || tot || 1;
  return `<div class="stack" style="width:${Math.max(4, Math.round(100 * tot / base))}%" title="${esc(parts.map((p) => p[0] + ' ' + p[1]).join(', '))}">${parts.filter((p) => p[1] > 0).map((p) => `<i style="flex:${p[1]};background:${esc(tierHex(p[0]))}">${esc(p[0])} ${p[1]}</i>`).join('')}</div>`;
}
function donut(rows) {
  const tot = rows.reduce((s, r) => s + r.n, 0) || 1, R = 54, C = 2 * Math.PI * R;
  let off = 0;
  const segs = rows.filter((r) => r.n > 0).map((r) => { const len = C * r.n / tot; const s = `<circle r="${R}" cx="70" cy="70" fill="none" stroke="${esc(r.colour_hex)}" stroke-width="26" stroke-dasharray="${len.toFixed(2)} ${(C - len).toFixed(2)}" stroke-dashoffset="${(-off).toFixed(2)}" transform="rotate(-90 70 70)"><title>${esc(r.label)}: ${r.n}</title></circle>`; off += len; return s; }).join('');
  return `<svg width="140" height="140" viewBox="0 0 140 140" role="img" aria-label="Accounts by tier">${segs}<text x="70" y="66" text-anchor="middle" font-size="22" font-weight="700">${tot}</text><text x="70" y="84" text-anchor="middle" font-size="11" fill="#5c5c5c">accounts</text></svg>`;
}
function trendChart(days, todayIso) {
  const W = 640, H = 190, L = 8, B = 44, T = 18, n = days.length, slot = (W - 2 * L) / n, bw = Math.min(16, slot / 2 - 3);
  const max = Math.max(1, ...days.map((d) => Math.max(d.completed, d.scheduled)));
  const y = (v) => T + (H - T - B) * (1 - v / max);
  let out = `<line x1="${L}" y1="${H - B}" x2="${W - L}" y2="${H - B}" stroke="#939393"/>`;
  days.forEach((d, i) => {
    const cx = L + slot * i + slot / 2, isT = d.date === todayIso;
    if (isT) out += `<rect x="${cx - slot / 2 + 1}" y="${T - 14}" width="${slot - 2}" height="${H - T + 12}" fill="#eaf3fc"/><text x="${cx}" y="${H - 4}" text-anchor="middle" font-size="10.5" font-weight="700" fill="#014486">TODAY</text>`;
    if (d.completed) out += `<rect x="${cx - bw - 1}" y="${y(d.completed)}" width="${bw}" height="${H - B - y(d.completed)}" fill="#2e844a"><title>${esc(d.date)}: ${d.completed} completed</title></rect><text x="${cx - bw / 2 - 1}" y="${y(d.completed) - 3}" text-anchor="middle" font-size="11" font-weight="700" fill="#2e844a">${d.completed}</text>`;
    if (d.scheduled) out += `<rect x="${cx + 1}" y="${y(d.scheduled)}" width="${bw}" height="${H - B - y(d.scheduled)}" fill="#fff" stroke="#0b5cab" stroke-width="2"><title>${esc(d.date)}: ${d.scheduled} scheduled, still open</title></rect><text x="${cx + bw / 2 + 1}" y="${y(d.scheduled) - 4}" text-anchor="middle" font-size="11" font-weight="700" fill="#0b5cab">${d.scheduled}</text>`;
    out += `<text x="${cx}" y="${H - B + 14}" text-anchor="middle" font-size="11" fill="#444">${esc(d.weekday)}</text><text x="${cx}" y="${H - B + 27}" text-anchor="middle" font-size="10.5" fill="#5c5c5c">${esc(d.date.slice(5).replace('-', '/'))}</text>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Activities per day: completed and scheduled">${out}</svg>
    <div class="muted"><svg width="12" height="12"><rect width="12" height="12" fill="#2e844a"/></svg> Solid = completed that day &nbsp; <svg width="12" height="12"><rect x="1" y="1" width="10" height="10" fill="#fff" stroke="#0b5cab" stroke-width="2"/></svg> Outline = scheduled that day and still open (before today = overdue)</div>`;
}

// ------------------------------------------------------------------ shell: nav, page header, modal, global search
const TABS = [['home', 'Home'], ['accounts', 'Accounts'], ['calendar', 'Calendar'], ['callboard', 'Call Board'], ['map', 'Map'], ['report', 'Reports', 1], ['review', 'Review Queue', 1], ['audit', 'Audit / Undo', 1]];
function nav(cur) {
  $('#nav').innerHTML = TABS.filter((t) => !t[2] || isMgr()).map((t) => `<a href="#/${t[0]}" class="${cur === t[0] ? 'on' : ''}${t[2] ? ' mgr' : ''}">${t[1]}</a>`).join('');
}
function ph(ico, cls, kicker, title, sub, actions, extra) {
  return `<div class="ph"><div class="ico ${cls}">${esc(ico)}</div><div class="ttl"><div class="kicker">${esc(kicker)}</div><h1>${title}</h1>${sub ? `<div class="sub">${sub}</div>` : ''}</div><div class="acts">${actions || ''}</div>${extra || ''}</div>`;
}
function modal(title, html, okLabel) {
  return new Promise((res) => {
    const m = $('#modal');
    m.innerHTML = `<div class="mbox" role="dialog" aria-modal="true" aria-label="${esc(title)}"><h2>${esc(title)}</h2><form id="mform">${html}<div class="mbtns"><button type="button" class="sec" id="mcancel">Cancel</button><button type="submit" id="mok">${esc(okLabel || 'Save')}</button></div></form></div>`;
    m.hidden = false;
    const done = (v) => { m.hidden = true; m.innerHTML = ''; res(v); };
    $('#mcancel').onclick = () => done(null);
    m.onkeydown = (e) => { if (e.key === 'Escape') done(null); };
    $('#mform').onsubmit = (e) => { e.preventDefault(); done(Object.fromEntries(new FormData(e.target))); };
    const f = m.querySelector('input,select,textarea'); if (f) f.focus();
  });
}
let gsTimer = null, gsSeq = 0;
function gsClose() { $('#gsres').hidden = true; }
async function gsRun() {
  const q = $('#gs').value.trim(), seq = ++gsSeq, box = $('#gsres');
  if (q.length < 2) return gsClose();
  const r = await api('/api/search?q=' + encodeURIComponent(q));
  if (seq !== gsSeq) return;
  box.innerHTML = (r.accounts.length ? `<h3>Accounts (${r.accounts_total})</h3>` + r.accounts.map((a) => `<a href="#/account/${esc(a.id)}">${tier(a)}<span><b>${esc(a.name)}</b><div class="muted">${esc(a.city)} ${esc(a.state)} ${a.buyer ? ' - buyer ' + esc(a.buyer) : ''}</div></span></a>`).join('') : '')
    + (r.accounts_total > r.accounts.length ? `<a href="#/accounts" data-q="${esc(q)}"><span class="muted">See all ${r.accounts_total} matching accounts</span></a>` : '')
    + (r.contacts.length ? '<h3>Buyers</h3>' + r.contacts.map((c) => `<a href="#/account/${esc(c.account_id)}">${tier(c)}<span><b>${esc(c.full_name)}</b> <span class="muted">${esc(c.job_title)}</span><div class="muted">${esc(c.account_name)} - ${esc(c.city)} ${esc(c.state)} ${esc(c.mobile_phone || c.business_phone)}</div></span></a>`).join('') : '')
    || `<div class="none">Nothing matches "${esc(q)}"${isMgr() ? '' : ' in your book'}.</div>`;
  box.hidden = false;
}

// ------------------------------------------------------------------ home
async function vHome() {
  const d = await api('/api/dashboard'), k = d.kpi, mgr = isMgr();
  const h = new Date().getHours(), hello = h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
  const kp = (lab, val, hint, cls, href, attrs) => `<${href ? `a href="${href}" ${attrs || ''}` : 'div'} class="kpi ${cls || ''}"><div class="lab">${esc(lab)}</div><div class="val">${val}</div><div class="hint">${hint}</div></${href ? 'a' : 'div'}>`;
  const kpis = [
    kp('Buying accounts (A, B, C)', k.buying, `of ${k.accounts} accounts ${mgr ? 'company-wide' : 'in your book'}`, '', '#/accounts', 'data-view="buying"'),
    kp('A and B with no next step', k.ab_no_next, 'no open call or meeting scheduled', k.ab_no_next ? 'bad' : 'good', '#/accounts', 'data-view="nonext"'),
    kp('Open activities', k.open_activities, `${k.due_this_week} dated this week`, '', '#/calendar'),
    kp('Overdue', k.overdue, 'open and dated before today', k.overdue ? 'bad' : 'good', '#/calendar'),
    kp('Completed, last 7 days', k.done_7d, 'calls and meetings marked done', k.done_7d ? 'good' : 'warn', mgr ? '#/report' : null),
    kp('Notes, last 7 days', k.notes_7d, 'visit and call notes entered', k.notes_7d ? 'good' : 'warn', mgr ? '#/report' : null),
  ];
  if (mgr) kpis.push(kp('Review queue', d.review_queue, 'source rows not yet matched to an account', 'warn', '#/review'));
  const abc = d.tier_mix.filter((t) => ['A', 'B', 'C'].includes(t.state));
  const maxBuy = Math.max(1, ...d.by_state.map((s) => s.a + s.b + s.c));
  const bookRow = (b) => `<tr><td><b>${esc(b.name)}</b><div class="muted">${esc(b.region || (b.role === 'manager' ? 'manager' : 'rep'))}</div></td><td class="num">${b.accounts}</td>
    <td style="min-width:190px">${b.buying ? stack([['A', b.a], ['B', b.b], ['C', b.c]]) : '<span class="muted">none</span>'}</td>
    <td>${meter(b.buying_with_next, b.buying, 'Buying accounts with an open call or meeting')}</td><td>${meter(b.buying_touched_30d, b.buying, 'Buying accounts with a completed activity or note in the last 30 days')}</td>
    <td class="num">${b.open}</td><td class="num">${b.overdue ? flag(b.overdue + ' overdue', 'bad') : '0'}</td><td class="num">${b.done_7d}</td><td class="num">${b.notes_7d}</td></tr>`;
  const q = d.quality;
  $('#main').innerHTML = ph('FC', 'home', mgr ? 'Company overview' : 'My book', `${hello}, ${esc(S.user.name)}`, `${esc(fmtD(d.today))} &middot; ${mgr ? 'All accounts, every territory' : 'Only the accounts in your book'} &middot; counts only, no sales figures`,
    `<a href="#/callboard"><button class="sec">Open Call Board</button></a><a href="#/map"><button class="sec">Open Map</button></a>`)
    + `<div class="kpis">${kpis.join('')}</div>
  <div class="grid2">
    <div class="card"><h2>Accounts by tier <small>${k.accounts} accounts</small></h2><div class="donutrow">${donut(d.tier_mix.filter((t) => t.state !== 'Excluded'))}
      <table class="legend">${d.tier_mix.filter((t) => t.state !== 'Excluded' && t.n > 0).map((t) => `<tr class="click" data-act="gotier" data-id="${esc(t.state)}"><td>${tier(tierObj(t.state))}</td><td class="num"><b>${t.n}</b></td><td class="num muted">${pct(t.n, k.accounts)}%</td></tr>`).join('')}</table></div>
      <h3 style="margin-top:12px">Buying accounts only</h3>${k.buying ? stack(abc.map((t) => [t.state, t.n])) : '<div class="empty">No buying accounts in scope.</div>'}</div>
    <div class="card"><h2>Activity, 14 days <small>last 7 days and next 7 days</small></h2>${trendChart(d.trend, d.today)}
      ${d.has_demo ? `<div class="muted" style="margin-top:6px">${demo({ is_demo: 1 })} Activity counts are sample rows until the ACT history export is loaded.</div>` : ''}</div>
  </div>
  <div class="card"><h2>${mgr ? 'Team scorecard' : 'My scorecard'} <small>coverage = share of buying accounts (A, B, C)</small></h2><div class="scroll"><table>
    <tr><th>${mgr ? 'Person' : 'Book'}</th><th class="num">Accounts</th><th>Buying mix</th><th>Next step scheduled</th><th>Touched in 30 days</th><th class="num">Open</th><th class="num">Overdue</th><th class="num">Done 7d</th><th class="num">Notes 7d</th></tr>
    ${d.books.map(bookRow).join('')}</table></div></div>
  <div class="grid2">
    <div class="card"><h2>Needs a next step <small>A and B accounts with nothing scheduled</small></h2>
      ${d.attention.length ? `<table>${d.attention.map((a) => `<tr class="click" data-act="open" data-id="${esc(a.id)}"><td>${tier(a)}</td><td><b>${esc(a.name)}</b><div class="muted">${esc(a.city)} ${esc(a.state)}${a.buyer ? ' - ' + esc(a.buyer) : ''}</div></td><td class="muted">${a.last_touch ? 'last touch ' + esc(fmtD(a.last_touch)) : 'no touch on record'}</td></tr>`).join('')}</table>
      <p><a href="#/accounts" data-view="nonext">See all ${k.buying_no_next} buying accounts with no next step</a></p>` : '<div class="empty">Every A and B account has a next step. Good.</div>'}</div>
    <div class="card"><h2>My open activities <small>next ${d.my_open.length}</small></h2>${d.my_open.map(actCard).join('') || '<div class="empty">Nothing open in your name.</div>'}</div>
  </div>
  <div class="grid2">
    <div class="card"><h2>Top states by buying accounts <small>bar = A, B, C; O listed beside</small></h2><table>
      <tr><th>State</th><th>Buying accounts</th><th class="num">A+B+C</th><th class="num">O</th><th class="num">Dormant</th></tr>
      ${d.by_state.map((s) => `<tr class="click" data-act="gostate" data-id="${esc(s.state)}"><td><b>${esc(s.state)}</b></td><td style="width:55%">${s.a + s.b + s.c ? stack([['A', s.a], ['B', s.b], ['C', s.c]], maxBuy) : ''}</td><td class="num">${s.a + s.b + s.c}</td><td class="num">${s.o}</td><td class="num">${s.dormant}</td></tr>`).join('')}</table></div>
    <div class="card"><h2>Record quality <small>buying accounts, from the ACT cache</small></h2><table>
      <tr><td>Phone on file</td><td>${meter(q.buying - q.buying_no_phone, q.buying)}</td></tr>
      <tr><td>Buyer on file</td><td>${meter(q.buying - q.buying_no_buyer, q.buying)}</td></tr>
      <tr><td>Map pin (coordinates)</td><td>${meter(q.buying - q.buying_no_coords, q.buying)}</td></tr>
      ${mgr ? `<tr><td>Buying accounts with no rep or assigned territory</td><td><b>${d.unassigned_buying}</b> <span class="muted">of ${q.buying}</span></td></tr>` : ''}</table>
      <p class="muted">Low numbers here are a data gap, not a rep problem: phones, buyers and pins come from one ACT cache dated ${esc((S.meta.load.loaded_from.match(/ACT cache (\S+)/) || [])[1] || 'earlier')}. The full ACT export closes it.</p>
      <p><a href="#/accounts" data-view="nobuyer">List buying accounts with no buyer on file</a></p></div>
  </div>`;
}

// ------------------------------------------------------------------ accounts list
const VIEWS = [['', 'All accounts'], ['mine', 'My accounts'], ['ab', 'A and B accounts'], ['buying', 'Buying accounts (A, B, C)'], ['nonext', 'Buying accounts with no next step'], ['nobuyer', 'Buying accounts with no buyer on file'], ['prospects', 'Opportunities (O)'], ['dormant', 'Dormant']];
const F = { q: '', city: '', state: '', tier: '', territory: '', view: '', sort: 'tier', offset: 0 };
const resetF = () => Object.assign(F, { q: '', city: '', state: '', tier: '', territory: '', view: '', sort: 'tier', offset: 0 });
let searchTimer = null;
async function vAccounts() {
  $('#main').innerHTML = ph('A', 'acct', 'Accounts', `<select id="f_view" aria-label="List view" style="font-size:18px;font-weight:700;border-color:transparent;padding-left:0">${VIEWS.map((v) => `<option value="${v[0]}" ${F.view === v[0] ? 'selected' : ''}>${v[1]}</option>`).join('')}</select>`,
    '<span id="acctcount">Loading...</span>', '<button class="sec" data-act="clearf">Clear filters</button>')
    + `<div class="card"><div class="bar">
    <label>Search name / address<input id="f_q" value="${esc(F.q)}" placeholder="type to search"></label>
    <label>City<input id="f_city" value="${esc(F.city)}" size="12"></label>
    <label>State<input id="f_state" value="${esc(F.state)}" size="3" maxlength="2"></label>
    <label>Tier<select id="f_tier"><option value="">All</option>${S.meta.tiers.map((t) => `<option ${F.tier === t.state ? 'selected' : ''} value="${esc(t.state)}">${esc(t.label)}</option>`).join('')}</select></label>
    <label>Territory<select id="f_territory"><option value="">All</option>${S.meta.territories.filter((t) => t.accounts > 0).map((t) => `<option ${F.territory == t.id ? 'selected' : ''} value="${t.id}">${esc(t.name)} (${t.accounts})</option>`).join('')}</select></label>
    </div><div id="acctlist"></div></div>`;
  ['q', 'city', 'state'].forEach((k) => $('#f_' + k).addEventListener('input', (e) => { F[k] = e.target.value; F.offset = 0; clearTimeout(searchTimer); searchTimer = setTimeout(() => loadAccounts().catch((x) => say(x.message)), 150); }));
  ['tier', 'territory', 'view'].forEach((k) => $('#f_' + k).addEventListener('change', (e) => { F[k] = e.target.value; F.offset = 0; loadAccounts().catch((x) => say(x.message)); }));
  await loadAccounts();
}
async function loadAccounts() {
  const r = await api('/api/accounts?' + new URLSearchParams({ ...F, limit: 50 }));
  const box = $('#acctlist'); if (!box) return;
  const th = (key, label) => `<th class="sort" data-act="sort" data-id="${key}" title="Sort by ${esc(label)}">${esc(label)}${F.sort === key ? ' &#9650;' : ''}</th>`;
  $('#acctcount').textContent = `${r.total} account(s)${isMgr() ? '' : ' in your book'} - showing ${r.rows.length ? r.offset + 1 : 0} to ${r.offset + r.rows.length}, sorted by ${F.sort === 'touch' ? 'last touch' : F.sort === 'next' ? 'next activity' : F.sort}`;
  box.innerHTML = `<div class="scroll"><table><tr>${th('tier', 'Tier')}${th('name', 'Account')}${th('city', 'City')}${th('state', 'ST')}<th>Buyer</th><th>Phone</th>${th('next', 'Next activity')}${th('touch', 'Last touch')}${isMgr() ? '<th>Territory</th>' : ''}</tr>
    ${r.rows.map((a) => `<tr class="click" data-act="open" data-id="${esc(a.id)}"><td>${tier(a)}</td><td><b>${esc(a.name)}</b><div class="muted">${esc(a.address_line1)}</div></td><td>${esc(a.city)}</td><td>${esc(a.state)}</td><td>${esc(a.buyer) || '<span class="muted">-</span>'}</td><td style="white-space:nowrap">${esc(a.phone) || '<span class="muted">-</span>'}</td>
      <td>${a.next_activity ? esc(fmtD(a.next_activity)) + (a.next_activity.slice(0, 10) < today() ? ' ' + flag('overdue', 'bad') : '') : (['A', 'B', 'C'].includes(a.tier) ? flag('none', 'warn') : '<span class="muted">-</span>')}</td>
      <td>${a.last_touch ? esc(fmtD(a.last_touch)) : '<span class="muted">-</span>'}</td>${isMgr() ? `<td class="muted">${esc(a.territories)}</td>` : ''}</tr>`).join('') || `<tr><td colspan="9" class="empty">No accounts match these filters.</td></tr>`}
    </table></div><div class="bar" style="margin-top:10px">${r.offset > 0 ? '<button class="small sec" data-act="pg" data-n="-50">Previous 50</button>' : ''} ${r.offset + r.rows.length < r.total ? '<button class="small sec" data-act="pg" data-n="50">Next 50</button>' : ''}</div>`;
}

// ------------------------------------------------------------------ account record
const AV = { tab: 'activity', mode: 'note' };
async function vAccount(id) {
  const d = await api('/api/accounts/' + encodeURIComponent(id));
  const a = d.account, mgr = isMgr();
  const open = d.activities.filter((x) => x.status === 'open').sort((x, y) => x.starts_at.localeCompare(y.starts_at));
  const past = [].concat(
    d.activities.filter((x) => x.status !== 'open').map((x) => ({ at: x.starts_at, html: `<div class="it">${actCard(x)}</div>` })),
    d.notes.map((n) => ({ at: n.describes_at, html: `<div class="it note"><div class="kind">Note ${demo(n)}</div><b>${esc(fmtDT(n.describes_at))}</b> <span class="muted">by ${esc(n.author_name)}</span><div>${esc(n.text)}</div><div class="muted">entered ${esc(fmtDT(n.entered_at))}</div></div>` })),
    d.legacy_act_activities.map((l) => ({ at: l.starts_at || '', html: `<div class="it legacy"><div class="kind">ACT legacy snapshot (imported, read-only)</div><b>${esc(l.type_name)}</b> ${esc((l.starts_at || '').slice(0, 16).replace('T', ' '))} UTC - ${esc(l.subject)}<div class="muted">ACT login: ${esc(l.scheduled_for)}; read ${esc((l.snapshot_read_at || '').slice(0, 10))}; ${l.is_cleared ? 'cleared' : 'open at that time'}</div></div>` })),
  ).sort((x, y) => y.at.localeCompare(x.at));
  const buyer = d.contacts[0];
  const hl = `<div class="hl"><div><span>Tier</span>${tier(a)}</div><div><span>Phone</span><b>${esc(a.phone) || 'none on file'}</b></div><div><span>Buyer</span><b>${buyer ? esc(buyer.full_name) : 'none on file'}</b></div>
    <div><span>Location</span><b>${esc(a.city)}${a.state ? ', ' + esc(a.state) : ''}</b></div><div><span>Owner</span><b>${esc(a.owner_name) || 'unassigned'}</b></div>
    <div><span>Next activity</span><b>${open.length ? esc(fmtDT(open[0].starts_at)) + (open[0].starts_at.slice(0, 10) < today() ? ' ' + flag('overdue', 'bad') : '') : flag('none scheduled', ['A', 'B', 'C'].includes(a.tier) ? 'warn' : 'info')}</b></div>
    <div><span>Last touch</span><b>${a.last_touch ? esc(fmtD(a.last_touch)) : 'none on record'}</b></div></div>`;
  const tabs = [['activity', `Activity (${open.length + past.length})`], ['details', 'Details'], ['related', `Related (${d.contacts.length + d.identities.length})`]];
  let body = '';
  if (AV.tab === 'details') {
    body = `<dl class="dl"><dt>Account name</dt><dd>${esc(a.name)}</dd><dt>Address</dt><dd>${esc(a.address_line1)} ${esc(a.address_line2)}<br>${esc(a.city)}, ${esc(a.state)} ${esc(a.zip)}</dd>
      <dt>Phone</dt><dd>${esc(a.phone) || '<span class="muted">none cached</span>'}</dd><dt>Territory</dt><dd>${d.territories.map((t) => esc(t.name)).join(' | ') || '<span class="muted">none</span>'}</dd>
      <dt>Owner</dt><dd>${esc(a.owner_name) || '<span class="muted">unassigned</span>'}</dd>
      ${a.other_names ? `<dt>Also known as</dt><dd>${esc(a.other_names)}</dd>` : ''}${a.latitude ? `<dt>Coordinates</dt><dd>${esc(a.latitude)}, ${esc(a.longitude)} <span class="muted">(${esc(a.coord_source)}, not re-verified)</span></dd>` : ''}
      ${mgr ? `<dt>Tier basis</dt><dd>${esc(a.tier_basis)}</dd><dt>Sources</dt><dd>${esc(a.source_mix)} / ${esc(a.match_classes)}</dd>${a.act_record_manager ? `<dt>ACT record manager</dt><dd>${esc(a.act_record_manager)} <span class="muted">(legacy login text)</span></dd>` : ''}` : ''}
      <dt>Account id</dt><dd class="muted">${esc(a.id)}</dd></dl>`;
  } else if (AV.tab === 'related') {
    body = `<h3>Buyers / contacts (${d.contacts.length})</h3>${d.contacts.length ? `<table><tr><th>Name</th><th>Title</th><th>Business</th><th>Mobile</th></tr>${d.contacts.map((c) => `<tr><td><b>${esc(c.full_name)}</b></td><td>${esc(c.job_title)}</td><td>${esc(c.business_phone)}</td><td>${esc(c.mobile_phone)}</td></tr>`).join('')}</table>` : '<div class="empty">No buyer in the local ACT cache.</div>'}
      <h3 style="margin-top:16px">Tier history</h3><table>${d.tier_history.map((h) => `<tr><td>${tier(tierObj(h.tier))}</td><td>${esc(fmtD(h.effective_from))}</td><td class="muted">${esc(h.basis)}</td></tr>`).join('')}</table>
      <h3 style="margin-top:16px">Identities (${d.identities.length})</h3><table>${d.identities.map((i) => `<tr><td class="muted">${esc(i.kind)}</td><td>${esc(i.value)}</td></tr>`).join('')}</table>`;
  } else {
    body = `<h3>Upcoming and open (${open.length})</h3>${open.map(actCard).join('') || '<div class="empty">Nothing scheduled.</div>'}
      <h3 style="margin-top:16px">History (${past.length})</h3>${past.length ? `<div class="tl">${past.map((p) => p.html).join('')}</div>` : '<div class="empty">No history yet. ACT note history is not in any local cache.</div>'}`;
  }
  const composer = AV.mode === 'note'
    ? `<textarea id="note_text" placeholder="What happened? Who did you see, what did they need?"></textarea>
       <div class="bar" style="margin-top:8px"><label>When it happened<input id="note_when" type="datetime-local" value="${today()}T${pad(new Date().getHours())}:00"></label><button data-act="mknote" data-id="${esc(a.id)}">Save note</button></div>`
    : `<div class="bar"><label>Type<select id="n_kind"><option>Call</option><option ${AV.kind === 'Meeting' ? 'selected' : ''}>Meeting</option><option>Event</option></select></label>
       <label>When<input id="n_when" type="datetime-local" value="${addDays(today(), 1)}T10:00"></label><label>Minutes<input id="n_dur" type="number" value="30" min="5" style="width:80px"></label></div>
       <div class="bar">${mgr ? `<label>Owner${ownerSelect('n_owner', a.owner_user_id || S.user.id)}</label>` : ''}<label>Status<select id="n_conf"><option value="0">Unconfirmed</option><option value="1">Confirmed</option></select></label></div>
       <label class="fld">Subject<input id="n_subj"></label>
       <label class="fld" style="margin-top:8px">Reason for a second open activity (only if one is already open)<select id="n_ovr"><option value="">none</option>${S.meta.override_reasons.map((o) => `<option value="${esc(o.code)}">${esc(o.label)}</option>`).join('')}</select></label>
       <div class="bar" style="margin-top:10px"><button data-act="mkact" data-id="${esc(a.id)}">Schedule</button></div>
       <div class="muted">Internal only. No invitation or message ever goes to the customer.</div>`;
  $('#main').innerHTML = `<p style="margin:0 0 8px"><a href="#/accounts">&larr; Back to accounts</a></p>`
    + ph('A', 'acct', 'Account', esc(a.name), `${esc(a.address_line1)} ${esc(a.city)}${a.state ? ', ' + esc(a.state) : ''} ${esc(a.zip)}`,
      `<button data-act="amode" data-id="note">Log a note</button><button class="sec" data-act="amode" data-id="Call">Schedule call</button><button class="sec" data-act="amode" data-id="Meeting">Schedule meeting</button>${mgr ? `<button class="sec" data-act="settier" data-id="${esc(a.id)}" data-tier="${esc(a.tier)}">Change tier</button>` : ''}`, hl)
    + `<div class="grid21"><div class="card"><div class="subtabs">${tabs.map((t) => `<button class="${AV.tab === t[0] ? 'on' : ''}" data-act="atab" data-id="${t[0]}">${t[1]}</button>`).join('')}</div>${body}</div>
    <div><div class="card" id="composer"><div class="subtabs"><button class="${AV.mode === 'note' ? 'on' : ''}" data-act="amode" data-id="note">Log a note</button><button class="${AV.mode !== 'note' ? 'on' : ''}" data-act="amode" data-id="Call">New activity</button></div>${composer}</div>
      <div class="card"><h2>Buyers <small>${d.contacts.length} on file</small></h2>${d.contacts.slice(0, 4).map((c) => `<div style="margin-bottom:8px"><b>${esc(c.full_name)}</b> <span class="muted">${esc(c.job_title)}</span><div>${esc(c.mobile_phone || c.business_phone) || '<span class="muted">no phone</span>'}</div></div>`).join('') || '<div class="empty">No buyer on file.</div>'}</div>
      <div class="card"><h2>Territory</h2>${d.territories.map((t) => `<div>${esc(t.name)} <span class="muted">${esc(t.kind.replace('_', ' '))}</span></div>`).join('') || '<div class="empty">Not on any territory.</div>'}</div></div></div>`;
}
function actCard(x) {
  const mine = isMgr() || x.owner_user_id === S.user.id;
  const b = [];
  if (mine && x.status === 'open') b.push(['complete', 'Complete'], ['move', 'Move'], ['cancel', 'Cancel'], ['delete', 'Remove']);
  if (mine && x.status !== 'open') b.push(['reopen', 'Reopen']);
  const late = x.status === 'open' && x.starts_at.slice(0, 10) < today();
  return `<div class="act ${esc(x.status)}" style="border-left-color:${esc(x.tier_colour_hex || '#999')}">
    <div><span class="when">${esc(fmtDT(x.starts_at))}</span> &middot; <b>${esc(x.kind)}</b> <span class="muted">${x.duration_min} min</span> ${demo(x)}</div>
    <div>${tier(x)} ${x.account_id ? `<a href="#/account/${esc(x.account_id)}"><b>${esc(x.account_name)}</b></a> <span class="muted">${esc(x.account_city)} ${esc(x.account_state)} ${esc(x.account_phone)}</span>` : '<span class="muted">(no account)</span>'}</div>
    <div class="what">${esc(x.subject)}</div>
    <div>${late ? '<span class="pill overdue">OVERDUE</span>' : ''}<span class="pill ${esc(x.status)}">${esc(x.status)}</span><span class="pill">${x.confirmed ? 'confirmed' : 'unconfirmed'}</span>${x.override_reason ? `<span class="pill">override: ${esc(x.override_reason)}</span>` : ''} <span class="muted">owner ${esc(x.owner_name)} &middot; id ${x.id}</span></div>
    ${b.length ? `<div class="btns">${b.map((p) => `<button class="small sec" data-act="${p[0]}" data-id="${x.id}" data-when="${esc(x.starts_at)}">${p[1]}</button>`).join('')}</div>` : ''}</div>`;
}

// ------------------------------------------------------------------ calendar / call board
const C = { owner: null, start: today(), days: 7 };
async function vCalendar() {
  C.owner = C.owner || S.user.id;
  const start = C.days === 7 ? mondayOf(C.start) : C.start;
  const d = await api(`/api/calendar?owner=${C.owner}&start=${start}&days=${C.days}`);
  const n = d.days.reduce((s, x) => s + x.activities.length, 0);
  $('#main').innerHTML = ph('C', 'cal', 'Calendar', C.days === 7 ? `Week of ${esc(fmtD(start))}` : esc(fmtD(start)), `${n} activit${n === 1 ? 'y' : 'ies'} &middot; tier letter and colour come from the account: A red, B orange, C pink, O blue`,
    `<button class="sec ${C.days === 1 ? 'on' : ''}" data-act="cview" data-n="1">Day</button><button class="sec ${C.days === 7 ? 'on' : ''}" data-act="cview" data-n="7">Week</button>
     <button class="sec" data-act="cstep" data-n="${-C.days}">&larr; Previous</button><button class="sec" data-act="ctoday">Today</button><button class="sec" data-act="cstep" data-n="${C.days}">Next &rarr;</button>`)
    + `<div class="bar">${isMgr() ? `<label>Whose calendar${ownerSelect('c_owner', C.owner)}</label>` : ''}<label>Jump to date<input id="c_date" type="date" value="${esc(C.start)}"></label></div>
    <div>${d.territory_weeks.map((w) => `<span class="tw"><b>Territory week</b> from ${esc(fmtD(w.week_start))}: ${esc(w.territory_name || '(no territory)')} - ${esc(w.owner_name)} ${esc(w.label)} ${demo(w)}</span>`).join('')}</div>
    <div class="${C.days === 7 ? 'week' : ''}">${d.days.map((day) => `<div class="day ${day.date === today() ? 'today' : ''}"><h3><span>${esc(fmtD(day.date))}${day.date === today() ? ' (today)' : ''}</span><span>${day.activities.length}</span></h3>${day.activities.map(actCard).join('') || '<div class="muted">nothing</div>'}</div>`).join('')}</div>`;
  if (isMgr()) $('#c_owner').addEventListener('change', (e) => { C.owner = e.target.value; vCalendar().catch((x) => say(x.message)); });
  $('#c_date').addEventListener('change', (e) => { C.start = e.target.value || today(); vCalendar().catch((x) => say(x.message)); });
}
const B = { owner: null, date: null };
async function vCallboard() {
  B.owner = B.owner || S.user.id; B.date = B.date || mondayOf(today());
  const d = await api(`/api/callboard?owner=${B.owner}&date=${B.date}`);
  const by = {}; d.calls.forEach((x) => { by[x.tier] = (by[x.tier] || 0) + 1; });
  $('#main').innerHTML = ph('B', 'call', 'Call Board', `${esc(d.weekday)}, ${esc(fmtD(d.date).split(', ')[1] || d.date)}`, `${d.calls.length} open call(s), in order A, B, C, O ${Object.keys(by).length ? '&middot; ' + Object.keys(by).map((t) => `${esc(t)}: ${by[t]}`).join(' &middot; ') : ''}`,
    `<button class="sec" data-act="bstep" data-n="-7">&larr; Previous week</button><button class="sec" data-act="bstep" data-n="7">Next week &rarr;</button>`)
    + `<div class="bar">${isMgr() ? `<label>Whose board${ownerSelect('b_owner', B.owner)}</label>` : ''}<label>Date<input id="b_date" type="date" value="${esc(B.date)}"></label></div>
    <div class="scroll"><table><tr><th>#</th><th>Tier</th><th>Account</th><th>Phone</th><th>Buyer</th><th>Time</th><th>Subject</th><th></th></tr>
    ${d.calls.map((x, i) => `<tr><td><b>${i + 1}</b></td><td>${tier(x)}</td><td><a href="#/account/${esc(x.account_id)}"><b>${esc(x.account_name)}</b></a> ${demo(x)}<div class="muted">${esc(x.account_city)} ${esc(x.account_state)}</div></td>
      <td style="white-space:nowrap;font-size:16px"><b>${esc(x.account_phone) || '<span class="muted">none</span>'}</b></td><td>${x.contacts.map((c) => `<div>${esc(c.full_name)} <span class="muted">${esc(c.mobile_phone || c.business_phone)}</span></div>`).join('') || '<span class="muted">-</span>'}</td><td style="white-space:nowrap">${esc(fmtT(x.starts_at))}</td><td>${esc(x.subject)}</td>
      <td style="white-space:nowrap"><button class="small" data-act="complete" data-id="${x.id}">Complete</button> <button class="small sec" data-act="move" data-id="${x.id}" data-when="${esc(x.starts_at)}">Move</button></td></tr>`).join('') || '<tr><td colspan="8" class="empty">No open calls on this date.</td></tr>'}
    </table></div>`;
  if (isMgr()) $('#b_owner').addEventListener('change', (e) => { B.owner = e.target.value; vCallboard().catch((x) => say(x.message)); });
  $('#b_date').addEventListener('change', (e) => { B.date = e.target.value || today(); vCallboard().catch((x) => say(x.message)); });
}

// ------------------------------------------------------------------ map (canvas, local state outlines, no tiles, no network)
const M = { data: null, forUser: null, on: new Set(['A', 'B']), state: '', view: null, vis: [], sel: null, sideTimer: null };
const KX = Math.cos(39 * Math.PI / 180), RANK = { A: 1, B: 2, C: 3, O: 4, Dormant: 5, 'Route-only': 6, Review: 7 };
let SC = null;
function stateCentres() {
  if (SC) return SC; SC = {};
  for (const code in US_STATES) { let best = null; for (const ring of US_STATES[code]) { const xs = ring.map((p) => p[0]), ys = ring.map((p) => p[1]); const b = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]; if (!best || (b[2] - b[0]) * (b[3] - b[1]) > (best[2] - best[0]) * (best[3] - best[1])) best = b; } SC[code] = best; }
  return SC;
}
function mapFit(lon0, lat0, lon1, lat1) {
  const cv = $('#mapc'), W = cv.clientWidth, H = cv.clientHeight, padPx = 36;
  const x0 = lon0 * KX, x1 = lon1 * KX, y0 = -lat1, y1 = -lat0;
  const k = Math.min((W - 2 * padPx) / Math.max(x1 - x0, 0.4), (H - 2 * padPx) / Math.max(y1 - y0, 0.4));
  M.view = { k, x: (x0 + x1) / 2 - W / (2 * k), y: (y0 + y1) / 2 - H / (2 * k) };
}
function mapHome() {
  const pts = M.data.points.filter((p) => M.on.has(p[4]));
  if (M.state && stateCentres()[M.state]) { const b = SC[M.state]; return mapFit(b[0], b[1], b[2], b[3]); }
  if (isMgr() || !pts.length) return mapFit(-125, 24.5, -66.5, 49.5);
  mapFit(Math.min(...pts.map((p) => p[6])) - 0.5, Math.min(...pts.map((p) => p[5])) - 0.5, Math.max(...pts.map((p) => p[6])) + 0.5, Math.max(...pts.map((p) => p[5])) + 0.5);
}
function mapDraw() {
  const cv = $('#mapc'); if (!cv || !M.view) return;
  const dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight, v = M.view;
  if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
  const g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const sx = (lon) => (lon * KX - v.x) * v.k, sy = (lat) => (-lat - v.y) * v.k;
  g.lineWidth = 1; g.strokeStyle = '#8fa1b2'; g.lineJoin = 'round';
  for (const code in US_STATES) for (const ring of US_STATES[code]) {
    g.beginPath(); ring.forEach((p, i) => (i ? g.lineTo(sx(p[0]), sy(p[1])) : g.moveTo(sx(p[0]), sy(p[1])))); g.closePath();
    g.fillStyle = code === M.state ? '#fff6d6' : '#ffffff'; g.fill(); g.stroke();
  }
  g.fillStyle = '#6b7885'; g.font = '600 11px "Segoe UI", sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
  const sc = stateCentres();
  for (const code in sc) { const b = sc[code], x = sx((b[0] + b[2]) / 2), y = sy((b[1] + b[3]) / 2); if (x > 0 && x < W && y > 0 && y < H && (b[2] - b[0]) * KX * v.k > 26) g.fillText(code, x, y); }
  const vis = [];
  for (const p of M.data.points) { if (!M.on.has(p[4])) continue; const x = sx(p[6]), y = sy(p[5]); if (x < -12 || x > W + 12 || y < -12 || y > H + 12) continue; vis.push([p, x, y]); }
  vis.sort((a, b) => (RANK[b[0][4]] || 9) - (RANK[a[0][4]] || 9));
  const big = vis.length <= 450;
  for (const [p, x, y] of vis) {
    const sel = M.sel && M.sel[0] === p[0];
    g.beginPath(); g.arc(x, y, big ? 10 : 4.5, 0, 6.2832); g.fillStyle = tierHex(p[4]); g.fill();
    g.lineWidth = sel ? 4 : 1.5; g.strokeStyle = sel ? '#000' : '#fff'; g.stroke();
    if (big) { g.fillStyle = '#fff'; g.font = '700 12px "Segoe UI", sans-serif'; g.fillText(p[4].slice(0, 1), x, y + 0.5); }
  }
  M.vis = vis; M.big = big;
  clearTimeout(M.sideTimer); M.sideTimer = setTimeout(mapSide, 120);
}
function mapSide() {
  const box = $('#mapside'); if (!box) return;
  const rows = M.vis.map((v) => v[0]).sort((a, b) => (RANK[a[4]] || 9) - (RANK[b[4]] || 9) || a[1].localeCompare(b[1]));
  const s = M.sel;
  box.innerHTML = (s ? `<div class="act" style="border-left-color:${esc(tierHex(s[4]))}"><div>${tier(tierObj(s[4]))}</div><b>${esc(s[1])}</b><div class="muted">${esc(s[2])} ${esc(s[3])}</div><div class="btns"><a href="#/account/${esc(s[0])}"><button class="small">Open account</button></a></div></div>` : '')
    + `<h2>${rows.length} pin(s) in view</h2>${M.big ? '' : '<p class="muted">Too many pins to print a letter on each. Zoom in, pick a state, or switch tiers off; the letters appear below 450 pins. Hover any pin for its tier.</p>'}`
    + rows.slice(0, 80).map((p) => `<a class="row" href="#/account/${esc(p[0])}">${tier(tierObj(p[4]))} <b>${esc(p[1])}</b><div class="muted">${esc(p[2])} ${esc(p[3])}</div></a>`).join('') + (rows.length > 80 ? `<p class="muted">First 80 listed. Zoom in for the rest.</p>` : '');
}
function mapZoom(f, px, py) {
  const cv = $('#mapc'), v = M.view; if (px == null) { px = cv.clientWidth / 2; py = cv.clientHeight / 2; }
  const k = Math.max(4, Math.min(4000, v.k * f)), wx = px / v.k + v.x, wy = py / v.k + v.y;
  M.view = { k, x: wx - px / k, y: wy - py / k }; mapDraw();
}
function mapNearest(px, py, r) {
  let best = null, bd = r * r;
  for (const [p, x, y] of M.vis) { const dd = (x - px) * (x - px) + (y - py) * (y - py); if (dd <= bd) { bd = dd; best = p; } }
  return best;
}
async function vMap() {
  if (!M.data || M.forUser !== S.user.id) { M.data = await api('/api/map'); M.forUser = S.user.id; M.view = null; M.sel = null; M.state = ''; M.on = new Set(isMgr() ? ['A', 'B'] : ['A', 'B', 'C']); }
  const d = M.data, states = Object.keys(US_STATES).sort();
  $('#main').innerHTML = ph('M', 'map', 'Map', isMgr() ? 'Every territory' : 'My book', `${d.points.length} of ${d.total} accounts have a pin &middot; ${d.unmapped} have no usable coordinates yet &middot; pins are ACT's cached coordinates, not re-verified`,
    `<button class="sec" data-act="mzoom" data-n="1.6">Zoom in +</button><button class="sec" data-act="mzoom" data-n="0.625">Zoom out -</button><button class="sec" data-act="mreset">Reset view</button>`)
    + `<div class="bar"><span class="fld">Tiers shown (tap to switch on or off)<span>${d.tiers.filter((t) => t.n > 0).map((t) => `<button class="chip ${M.on.has(t.state) ? '' : 'off'}" data-act="mtier" data-id="${esc(t.state)}" aria-pressed="${M.on.has(t.state)}"><span class="tier" style="background:${esc(t.colour_hex)}">${esc(t.label.slice(0, 1))}</span>${esc(['A', 'B', 'C', 'O'].includes(t.state) ? 'Tier ' + t.state : t.label)} (${t.n})</button>`).join(' ')}</span></span>
      <label>Zoom to state<select id="m_state"><option value="">All states</option>${states.map((s) => `<option ${M.state === s ? 'selected' : ''}>${s}</option>`).join('')}</select></label></div>
    <div class="mapwrap"><canvas id="mapc" aria-label="Account map. The list beside it has the same accounts as text."></canvas><div class="card" id="mapside"></div></div>`;
  const cv = $('#mapc');
  if (!M.view) mapHome();
  mapDraw();
  $('#m_state').addEventListener('change', (e) => { M.state = e.target.value; mapHome(); mapDraw(); });
  let drag = null;
  const pos = (e) => { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const tip = (e, p) => { let t = $('#maptip'); if (!p) { if (t) t.remove(); return; } if (!t) { t = document.createElement('div'); t.id = 'maptip'; document.body.appendChild(t); } t.textContent = `${['A', 'B', 'C', 'O'].includes(p[4]) ? 'Tier ' + p[4] : p[4]} - ${p[1]} (${p[2]} ${p[3]})`; t.style.left = e.clientX + 14 + 'px'; t.style.top = e.clientY + 14 + 'px'; };
  cv.addEventListener('pointerdown', (e) => { const [x, y] = pos(e); drag = { x, y, vx: M.view.x, vy: M.view.y, moved: false }; cv.setPointerCapture(e.pointerId); cv.style.cursor = 'grabbing'; });
  cv.addEventListener('pointermove', (e) => {
    const [x, y] = pos(e);
    if (drag) { if (Math.abs(x - drag.x) + Math.abs(y - drag.y) > 4) drag.moved = true; if (drag.moved) { M.view.x = drag.vx - (x - drag.x) / M.view.k; M.view.y = drag.vy - (y - drag.y) / M.view.k; mapDraw(); tip(e, null); } return; }
    tip(e, mapNearest(x, y, 12));
  });
  cv.addEventListener('pointerup', (e) => { const [x, y] = pos(e); cv.style.cursor = 'grab'; if (drag && !drag.moved) { M.sel = mapNearest(x, y, 16); mapDraw(); } drag = null; });
  cv.addEventListener('pointerleave', (e) => tip(e, null));
  cv.addEventListener('wheel', (e) => { e.preventDefault(); const [x, y] = pos(e); mapZoom(e.deltaY < 0 ? 1.25 : 0.8, x, y); }, { passive: false });
}
window.addEventListener('resize', () => { if ($('#mapc')) mapDraw(); });

// ------------------------------------------------------------------ manager views
const R = { from: null, to: null, tab: 'team', cov: 'held' };
async function vReport() {
  R.from = R.from || addDays(mondayOf(today()), -7); R.to = R.to || addDays(mondayOf(today()), 6);
  const tabs = [['team', 'Rep activity by day'], ['coverage', 'Territory coverage'], ['states', 'Tier mix by state']];
  let body = '';
  if (R.tab === 'team') {
    const d = await api(`/api/reports/rep-activity?from=${R.from}&to=${R.to}`);
    const days = d.reps[0].days.map((x) => x.date);
    body = `<div class="bar"><label>From<input id="r_from" type="date" value="${R.from}"></label><label>To<input id="r_to" type="date" value="${R.to}"></label></div>
      <p class="muted">Each cell lists <b>N</b> notes entered, <b>D</b> activities done, <b>O</b> still open. Counts only. Cells marked DEMO include sample rows.</p>
      <div class="scroll"><table><tr><th>Person</th>${days.map((x) => `<th>${esc(fmtD(x).replace(', ', '<br>'))}</th>`).join('')}<th>Total</th></tr>
      ${d.reps.map((r) => `<tr><td><b>${esc(r.name)}</b><div class="muted">${esc(r.role)}</div></td>${r.days.map((c) => `<td style="white-space:nowrap">${c.notes_entered + c.activities_completed + c.open_reminders ? `N ${c.notes_entered}<br>D ${c.activities_completed}<br>O ${c.open_reminders}${demo({ is_demo: c.includes_demo })}` : '<span class="muted">-</span>'}</td>`).join('')}
        <td style="white-space:nowrap"><b>N ${r.totals.notes_entered}<br>D ${r.totals.activities_completed}<br>O ${r.totals.open_reminders}</b></td></tr>`).join('')}</table></div>`;
  } else {
    const d = await api('/api/reports/coverage');
    if (R.tab === 'coverage') {
      const rows = d.territories.filter((t) => (R.cov === 'all' ? true : R.cov === 'vacant' ? !t.rep : !!t.rep));
      const vac = d.territories.filter((t) => !t.rep), vacBuy = vac.reduce((s, t) => s + t.buying, 0);
      body = `<div class="bar">${[['held', 'Held by a rep'], ['vacant', `Vacant (${vac.length})`], ['all', 'All territories']].map((o) => `<button class="sec ${R.cov === o[0] ? 'on' : ''}" data-act="rcov" data-id="${o[0]}">${o[1]}</button>`).join('')}</div>
        <p class="muted">${vac.length} territories have no rep assigned, holding ${vacBuy} buying accounts. Coverage = share of a territory's buying accounts (A, B, C). An account can sit on more than one territory.</p>
        <div class="scroll"><table><tr><th>Territory</th><th>Held by</th><th class="num">Accounts</th><th>Buying mix</th><th class="num">O</th><th class="num">Dormant</th><th>Next step scheduled</th><th>Touched in 30 days</th></tr>
        ${rows.map((t) => `<tr class="click" data-act="goterr" data-id="${t.id}"><td><b>${esc(t.name)}</b><div class="muted">${esc(t.kind === 'rep_book' ? 'rep book' : 'national map')}</div></td><td>${t.rep ? esc(t.rep) : flag('VACANT', 'warn')}</td><td class="num">${t.accounts}</td>
          <td style="min-width:200px">${t.buying ? stack([['A', t.a], ['B', t.b], ['C', t.c]]) : '<span class="muted">none buying</span>'}</td><td class="num">${t.o}</td><td class="num">${t.dormant}</td><td>${meter(t.buying_with_next, t.buying)}</td><td>${meter(t.buying_touched_30d, t.buying)}</td></tr>`).join('') || '<tr><td colspan="8" class="empty">None.</td></tr>'}</table></div>`;
    } else {
      const maxBuy = Math.max(1, ...d.states.map((s) => s.a + s.b + s.c));
      body = `<p class="muted">${d.states.length} states and territories with at least one account. Click a row to list its accounts.</p><div class="scroll"><table><tr><th>State</th><th>Buying accounts</th><th class="num">A</th><th class="num">B</th><th class="num">C</th><th class="num">O</th><th class="num">Dormant</th><th class="num">Total</th></tr>
        ${d.states.map((s) => `<tr class="click" data-act="gostate" data-id="${esc(s.state)}"><td><b>${esc(s.state)}</b></td><td style="width:40%">${s.a + s.b + s.c ? stack([['A', s.a], ['B', s.b], ['C', s.c]], maxBuy) : ''}</td><td class="num">${s.a}</td><td class="num">${s.b}</td><td class="num">${s.c}</td><td class="num">${s.o}</td><td class="num">${s.dormant}</td><td class="num"><b>${s.total}</b></td></tr>`).join('')}</table></div>`;
    }
  }
  $('#main').innerHTML = ph('R', 'rep', 'Reports', 'Team and territory reports', 'Manager only &middot; counts and dates, never sales figures', '<button class="sec" data-act="print">Print this report</button>')
    + `<div class="card"><div class="subtabs">${tabs.map((t) => `<button class="${R.tab === t[0] ? 'on' : ''}" data-act="rtab" data-id="${t[0]}">${t[1]}</button>`).join('')}</div>${body}</div>`;
  if (R.tab === 'team') ['from', 'to'].forEach((k) => $('#r_' + k).addEventListener('change', (e) => { R[k] = e.target.value; vReport().catch((x) => say(x.message)); }));
}
const Q = { reason: '', q: '', offset: 0 };
async function vReview() {
  const d = await api('/api/review?' + new URLSearchParams({ ...Q, limit: 50 }));
  const all = d.reasons.reduce((s, r) => s + r.n, 0), nice = (r) => r.replace(/_/g, ' ').toLowerCase();
  $('#main').innerHTML = ph('Q', 'rev', 'Review Queue', `${d.total} source row(s) to resolve`, 'Manager only &middot; these are NOT accounts and never reach a rep &middot; resolving them in the app is not built yet',
    `${d.offset > 0 ? '<button class="sec" data-act="qpg" data-n="-50">Previous 50</button>' : ''}${d.offset + d.rows.length < d.total ? '<button class="sec" data-act="qpg" data-n="50">Next 50</button>' : ''}`)
    + `<div class="card"><div class="bar"><label>Reason<select id="q_reason"><option value="">All (${all})</option>${d.reasons.map((r) => `<option ${Q.reason === r.reason ? 'selected' : ''} value="${esc(r.reason)}">${esc(nice(r.reason))} (${r.n})</option>`).join('')}</select></label>
    <label>Search<input id="q_q" value="${esc(Q.q)}"></label><button data-act="qgo">Search</button></div>
    <div class="scroll"><table><tr><th>Group</th><th>Source</th><th>Store / contact</th><th>Address</th><th>Reason</th><th>Candidates</th></tr>
    ${d.rows.map((r) => `<tr><td>${esc(r.review_group)}</td><td>${esc(r.source)}</td><td><b>${esc(r.store_name)}</b><div class="muted">${esc(r.contact_name)}</div></td><td>${esc(r.address_line1)}<div class="muted">${esc(r.city)} ${esc(r.state)} ${esc(r.zip)} ${esc(r.country)}</div></td>
      <td>${esc(nice(r.primary_reason || ''))}<div class="muted">${esc(r.reason_detail)}</div></td><td class="muted">${esc(r.candidates).split(' || ').join('<br>')}</td></tr>`).join('')}</table></div></div>`;
  $('#q_reason').addEventListener('change', (e) => { Q.reason = e.target.value; Q.offset = 0; vReview().catch((x) => say(x.message)); });
}
async function vAudit() {
  const d = await api('/api/audit?limit=100');
  const brief = (o) => (o ? esc(JSON.stringify(o, ['status', 'starts_at', 'owner_user_id', 'completed_at', 'deleted_at', 'tier', 'text', 'week_start', 'override_reason', 'confirmed'])) : '<span class="muted">(new row)</span>');
  $('#main').innerHTML = ph('U', 'aud', 'Audit / Undo', `${d.total} audited write(s)`, 'Manager only &middot; newest first, 100 shown &middot; undo restores the full prior row and is itself audited &middot; nothing is ever hard-deleted')
    + `<div class="scroll"><table><tr><th>#</th><th>When</th><th>Who</th><th>Action</th><th>Row</th><th>Before</th><th>After</th><th></th></tr>
    ${d.rows.map((r) => `<tr><td>${r.id}</td><td style="white-space:nowrap">${esc(fmtDT(r.at))}</td><td>${esc(r.user_name)}</td><td>${esc(r.action)}${r.new_row && r.new_row.is_demo ? demo({ is_demo: 1 }) : ''}</td><td>${esc(r.table_name)} ${esc(r.row_id)}</td>
      <td><pre>${brief(r.old_row)}</pre></td><td><pre>${brief(r.new_row)}</pre></td>
      <td>${r.can_undo ? `<button class="small" data-act="undo" data-id="${r.id}">Undo</button>` : (r.undone_by ? `<span class="muted">undone by #${r.undone_by}</span>` : '')}</td></tr>`).join('')}</table></div>`;
}

// ------------------------------------------------------------------ actions (event delegation; no inline handlers)
async function act(el) {
  const a = el.dataset.act, id = el.dataset.id, n = Number(el.dataset.n || 0);
  if (a === 'open') { location.hash = '#/account/' + id; return; }
  if (a === 'pg') { F.offset = Math.max(0, F.offset + n); return loadAccounts(); }
  if (a === 'sort') { F.sort = id; F.offset = 0; return loadAccounts(); }
  if (a === 'clearf') { resetF(); return vAccounts(); }
  if (a === 'gotier') { resetF(); F.tier = id; location.hash = '#/accounts'; return; }
  if (a === 'gostate') { resetF(); F.state = id; F.view = 'buying'; location.hash = '#/accounts'; return; }
  if (a === 'goterr') { resetF(); F.territory = id; location.hash = '#/accounts'; return; }
  if (a === 'atab') { AV.tab = id; return route(true); }
  if (a === 'amode') { AV.mode = id === 'note' ? 'note' : 'act'; AV.kind = id; await route(true); const c = $('#composer'); if (c) { c.scrollIntoView({ block: 'nearest' }); const f = c.querySelector('textarea,select'); if (f) f.focus(); } return; }
  if (a === 'rtab') { R.tab = id; return vReport(); }
  if (a === 'rcov') { R.cov = id; return vReport(); }
  if (a === 'print') { window.print(); return; }
  if (a === 'qpg') { Q.offset = Math.max(0, Q.offset + n); return vReview(); }
  if (a === 'qgo') { Q.q = $('#q_q').value; Q.offset = 0; return vReview(); }
  if (a === 'cview') { C.days = n; return vCalendar(); }
  if (a === 'cstep') { C.start = addDays(C.days === 7 ? mondayOf(C.start) : C.start, n); return vCalendar(); }
  if (a === 'ctoday') { C.start = today(); return vCalendar(); }
  if (a === 'bstep') { B.date = addDays(B.date, n); return vCallboard(); }
  if (a === 'mtier') { if (M.on.has(id)) M.on.delete(id); else M.on.add(id); M.sel = null; return vMap(); }
  if (a === 'mzoom') { return mapZoom(n); }
  if (a === 'mreset') { M.state = ''; M.sel = null; M.view = null; return vMap(); }
  if (a === 'mkact') {
    const body = { account_id: id, kind: $('#n_kind').value, starts_at: $('#n_when').value, duration_min: $('#n_dur').value, subject: $('#n_subj').value,
      confirmed: $('#n_conf').value === '1', override_reason: $('#n_ovr').value || null };
    if ($('#n_owner')) body.owner_user_id = $('#n_owner').value;
    const r = await api('/api/activities', body); AV.tab = 'activity'; say(`Scheduled ${r.kind} for ${fmtDT(r.starts_at)} (activity ${r.id}).`, true);
  } else if (a === 'mknote') {
    await api('/api/notes', { account_id: id, text: $('#note_text').value, describes_at: $('#note_when').value }); AV.tab = 'activity'; say('Note saved.', true);
  } else if (a === 'settier') {
    const v = await modal('Change tier', `<label class="fld">New tier<select name="tier">${S.meta.tiers.map((t) => `<option ${t.state === el.dataset.tier ? 'selected' : ''} value="${esc(t.state)}">${esc(['A', 'B', 'C', 'O'].includes(t.state) ? 'Tier ' + t.state : t.label)}</option>`).join('')}</select></label>
      <label class="fld">Reason (kept in tier history)<input name="basis" required placeholder="why this tier"></label><p class="muted">Audited and reversible from Audit / Undo.</p>`, 'Change tier');
    if (!v) return; await api(`/api/accounts/${encodeURIComponent(id)}/tier`, v); say(`Tier changed to ${v.tier}.`, true);
  } else if (a === 'complete' || a === 'cancel' || a === 'delete') {
    if (a === 'delete' && !(await modal('Remove this activity?', '<p>Soft delete only. A manager can restore it from Audit / Undo.</p>', 'Remove'))) return;
    await api(`/api/activities/${id}/${a}`, {}); say(`Activity ${id}: ${a === 'delete' ? 'removed' : a === 'complete' ? 'completed' : 'cancelled'}. Reversible${isMgr() ? ' from Audit / Undo' : ''}.`, true);
  } else if (a === 'reopen') {
    try { await api(`/api/activities/${id}/reopen`, {}); } catch (e) {
      if (e.code !== 'open_activity_exists') throw e;
      const v = await modal('This account already has an open activity', `<p>${esc(e.message)}</p><label class="fld">Reason for a second open activity<select name="override_reason" required>${S.meta.override_reasons.map((o) => `<option value="${esc(o.code)}">${esc(o.label)}</option>`).join('')}</select></label>`, 'Reopen anyway');
      if (!v) return; await api(`/api/activities/${id}/reopen`, v);
    }
    say(`Activity ${id} reopened.`, true);
  } else if (a === 'move') {
    const v = await modal('Move activity', `<label class="fld">New date and time<input type="datetime-local" name="starts_at" required value="${esc(el.dataset.when)}"></label><p class="muted">The activity keeps its id and history.</p>`, 'Move');
    if (!v) return; const r = await api(`/api/activities/${id}/move`, v); say(`Activity ${r.id} moved to ${fmtDT(r.starts_at)} (same id).`, true);
  } else if (a === 'undo') {
    const r = await api(`/api/audit/${id}/undo`, {}); say(`Undone: audit entry ${r.undone} (${r.table}). Logged as entry ${r.audit_id}.`, true);
  } else return;
  return route(true);
}
document.addEventListener('click', (e) => {
  if (!e.target.closest('.gsearch')) gsClose();
  if (e.target.closest('#msg')) return say('');
  const link = e.target.closest('a');
  if (link && !e.target.closest('[data-act]')) {
    if (link.dataset.view !== undefined) { resetF(); F.view = link.dataset.view; }
    if (link.dataset.q !== undefined) { resetF(); F.q = link.dataset.q; }
    if (link.closest('.gsres')) { gsClose(); $('#gs').value = ''; }
    return;
  }
  const el = e.target.closest('[data-act]');
  if (el) { if (el.closest('tr.click') && e.target.closest('a')) return; act(el).catch((x) => say(x.message)); }
});

// ------------------------------------------------------------------ boot
let lastView = '';
async function route(keepMsg) {
  if (keepMsg !== true) say('');
  const t = $('#maptip'); if (t) t.remove();
  const [, view, arg] = (location.hash || '#/home').split('/');
  const mgrOnly = ['report', 'review', 'audit'].includes(view);
  const v = mgrOnly && !isMgr() ? 'home' : (view || 'home');
  if (v === 'account' && lastView !== 'account:' + arg) { AV.tab = 'activity'; AV.mode = 'note'; }
  lastView = v === 'account' ? 'account:' + arg : v;
  nav(v === 'account' ? 'accounts' : v);
  try {
    if (v === 'account') await vAccount(arg);
    else if (v === 'accounts') await vAccounts();
    else if (v === 'calendar') await vCalendar();
    else if (v === 'callboard') await vCallboard();
    else if (v === 'map') await vMap();
    else if (v === 'report') await vReport();
    else if (v === 'review') await vReview();
    else if (v === 'audit') await vAudit();
    else await vHome();
  } catch (e) { $('#main').innerHTML = ''; say(e.message); }
}
async function setUser(id) {
  S.user = S.users.find((u) => u.id == id) || S.users[0];
  localStorage.setItem('field_crm_user', S.user.id);
  S.meta = await api('/api/meta');
  C.owner = B.owner = null; resetF(); M.data = null;
  $('#banner').textContent = `PROTOTYPE - this computer only. Viewing as ${S.user.full_name} (${S.user.role}). ` +
    (S.meta.load.demo_seeded === '1' ? `Rows marked DEMO are sample activities and notes (demo week of ${S.meta.load.demo_week_monday}), not ACT history. Accounts, tiers, buyers and territories come from the loaded source files.` : 'No demo rows loaded.');
  await route();
}
(async function boot() {
  S.users = (await (await fetch('/api/users')).json()).users;
  $('#userpick').innerHTML = S.users.map((u) => `<option value="${u.id}">${esc(u.full_name)} - ${u.role}</option>`).join('');
  const saved = localStorage.getItem('field_crm_user');
  if (saved) $('#userpick').value = saved;
  $('#userpick').addEventListener('change', (e) => setUser(e.target.value).catch((x) => say(x.message)));
  $('#gs').addEventListener('input', () => { clearTimeout(gsTimer); gsTimer = setTimeout(() => gsRun().catch((x) => say(x.message)), 180); });
  $('#gs').addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { gsClose(); e.target.blur(); }
    if (e.key === 'Enter' && e.target.value.trim()) { resetF(); F.q = e.target.value.trim(); gsClose(); e.target.value = ''; if (location.hash === '#/accounts') route(); else location.hash = '#/accounts'; }
  });
  $('#gs').addEventListener('focus', () => { if ($('#gs').value.trim().length > 1) gsRun().catch(() => {}); });
  window.addEventListener('hashchange', () => route());
  await setUser($('#userpick').value);
})().catch((e) => say(e.message));
