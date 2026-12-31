'use strict';
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const TK = 'vortex_token', T0 = 'vortex_t0';
const IDLE_MS = 15 * 60e3, SESSION_MS = 8 * 3600e3;
const ROLES = ['user', 'beta_tester', 'moderator', 'mediabeta', 'admin'];
const TABS = {
  stats: 'Обзор',
  users: 'Пользователи',
  keys: 'Ключи',
  promos: 'Промокоды',
  purchases: 'Подписки и покупки',
  partners: 'Медиапартнёрство',
  audit: 'Журнал',
  sec: 'Безопасность'
};

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = d => {
  if (!d) return '—';
  const date = new Date(d);
  return Number.isNaN(date.getTime()) ? '—' : new Intl.DateTimeFormat('ru-RU', {dateStyle:'short', timeStyle:'short'}).format(date);
};
const money = n => (+n || 0).toLocaleString('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' ₽';
const debounce = (f, ms = 150) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => f(...a), ms); }; };

const ss = {
  get: k => { try { return sessionStorage.getItem(k); } catch { return null; } },
  set: (k, v) => { try { sessionStorage.setItem(k, v); } catch {} },
  del: k => { try { sessionStorage.removeItem(k); } catch {} }
};

let tok = ss.get(TK), me = null, prods = [], users = [], navId = 0, tick = null, last = Date.now();
let tab = Object.hasOwn(TABS, location.hash.slice(1)) ? location.hash.slice(1) : 'stats';
let refreshUsers = null, lastKeys = [], bootId = 0;
const sel = new Set();

// ---------- сеть
async function api(p, m = 'GET', b) {
  const ac = new AbortController(), t = setTimeout(() => ac.abort(), 20000);
  try {
    const r = await fetch(p, {
      method: m, signal: ac.signal, cache: 'no-store',
      headers: { 'Content-Type': 'application/json', ...(tok ? { Authorization: 'Bearer ' + tok } : {}) },
      body: b ? JSON.stringify(b) : undefined
    });
    let j = {}; try { j = await r.json(); } catch {}
    if (!r.ok) throw Object.assign(new Error(j.message || (r.status === 429 ? 'Слишком много запросов, подождите' : 'Ошибка ' + r.status)), { status: r.status });
    return j;
  } catch (e) {
    if (e.name === 'AbortError') throw new Error('Сервер не отвечает (таймаут)');
    if (e instanceof TypeError) throw new Error('Нет связи с сервером');
    throw e;
  } finally { clearTimeout(t); }
}
function toast(t, bad) {
  const box = $('#toast'), d = document.createElement('div');
  d.textContent = t; if (bad) d.className = 'e';
  box.append(d); while (box.children.length > 5) box.firstChild.remove();
  setTimeout(() => d.remove(), 4500);
}
const act = async (fn, ok, btn) => {
  const n = navId;
  if (btn) { if (btn.disabled) return; btn.disabled = true; }
  try { const r = await fn(); if (ok) toast(ok); return r; }
  catch (e) {
    toast(e.message, true);
    if (n === navId && tok && e.status === 401 && me && !$('#f')) forget('Сессия истекла, войдите заново');
    else if (n === navId && tok && e.status === 403 && $('#m') && e.message === 'Подтвердите вход по коду') boot();
    else if (n === navId && $('#m') && $('.admin-loading')) showLoadError(e.message);
  } finally { if (btn) btn.disabled = false; }
};
const view = h => { $('#app').innerHTML = h; };
const icon = name => `<svg class="nav-icon" width="18" height="18" viewBox="0 0 24 24" aria-hidden="true" focusable="false" style="flex:0 0 auto;vertical-align:middle"><use href="/static/snow-icons.svg#${name}"/></svg>`;
const navIcons = {stats:'activity',users:'users',keys:'key',promos:'card',purchases:'bag',partners:'chat',audit:'file',sec:'lock'};
const brand = (big = false) => `<div class="brand ${big ? 'big' : ''}"><img src="/static/client-logo.png" alt="" width="34" height="34"><span>SnowClient</span></div>`;
const showLoadError = (msg = 'Не удалось загрузить данные') => {
  const m = $('#m'); if (!m) return;
  m.innerHTML = `<div class="box stack admin-error"><h2>Не удалось загрузить раздел</h2><p class="mut">${esc(msg)}</p><button class="g" id="retry-tab">Повторить</button></div>`;
  $('#retry-tab').onclick = () => panel();
};
const loadErrorScreen = msg => {
  view(`<div class="center"><div class="box">${brand(true)}<h1>Не удалось продолжить</h1><p class="mut">${esc(msg)}</p><button id="retry-boot">Повторить</button><button class="g" id="out">Выйти</button></div></div>`);
  $('#retry-boot').onclick = boot; $('#out').onclick = () => logout();
};

// ---------- утилиты
async function copy(text, msg = 'Скопировано') {
  try { await navigator.clipboard.writeText(text); }
  catch {
    const t = document.createElement('textarea'); t.value = text; t.style.cssText = 'position:fixed;opacity:0';
    document.body.append(t); t.select(); let copied = false; try { copied = document.execCommand('copy'); } catch {} t.remove(); if (!copied) return toast('Не удалось скопировать. Выделите текст вручную.', true);
  }
  toast(msg);
}
function saveFile(name, text, type = 'text/plain') {
  const a = document.createElement('a'), u = URL.createObjectURL(new Blob(['\ufeff' + text], { type: type + ';charset=utf-8' }));
  a.href = u; a.download = name; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(u), 1000);
}
const csvCell = v => { if (typeof v === 'number') return v; let s = String(v ?? ''); if (/^[=+\-@\t\r]/.test(s)) s = "'" + s; return '"' + s.replace(/"/g, '""') + '"'; };
const exportCsv = (name, heads, rows) => saveFile(name + '_' + new Date().toISOString().slice(0, 10) + '.csv', [heads, ...rows].map(r => r.map(csvCell).join(';')).join('\r\n'), 'text/csv');

function grid(el, cols, o = {}) {
  let rows = [], sk = o.sort ?? -1, sd = o.dir ?? -1, pg = 0;
  const size = o.size || 25;
  const draw = () => {
    const c = cols[sk];
    const list = c?.s ? [...rows].sort((a, b) => { const x = c.s(a), y = c.s(b); return (x > y ? 1 : x < y ? -1 : 0) * sd; }) : rows;
    const pages = Math.max(1, Math.ceil(list.length / size)); pg = Math.min(pg, pages - 1);
    const body = list.slice(pg * size, (pg + 1) * size).map(r => `<tr>${cols.map(c => `<td${c.c ? ` class="${c.c}"` : ''}>${c.v(r)}</td>`).join('')}</tr>`).join('');
    el.innerHTML = `<div class="tw"><table><tr>${cols.map((c, i) => `<th${c.s ? ` class="sort" data-s="${i}"` : ''}>${c.h}${sk === i ? (sd > 0 ? ' ▲' : ' ▼') : ''}</th>`).join('')}</tr>${body || `<tr><td colspan="${cols.length}" class="mut">Ничего не найдено</td></tr>`}</table></div>` +
      (pages > 1 ? `<div class="pager"><button class="g s" data-p="-1" ${pg ? '' : 'disabled'} aria-label="Назад"><svg width="20" height="20" class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#back"/></svg></button><span class="mut">${pg + 1} / ${pages} · ${list.length}</span><button class="g s" data-p="1" ${pg < pages - 1 ? '' : 'disabled'} aria-label="Вперёд"><svg width="20" height="20" class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#forward"/></svg></button></div>` : '');
    o.after?.(list);
  };
  el.addEventListener('click', e => {
    const th = e.target.closest('[data-s]');
    if (th) { const i = +th.dataset.s; sd = sk === i ? -sd : 1; sk = i; return draw(); }
    const p = e.target.closest('[data-p]');
    if (p) { pg += +p.dataset.p; draw(); }
  });
  return { set(r, keep) { rows = r; if (!keep) pg = 0; draw(); } };
}
const opts = (arr, all) => (all ? `<option value="">${all}</option>` : '') + arr.map(x => `<option value="${esc(x)}">${esc(x)}</option>`).join('');

// ---------- сессия
['mousemove', 'keydown', 'click', 'touchstart', 'scroll'].forEach(ev => addEventListener(ev, () => { last = Date.now(); }, { passive: true }));
addEventListener('keydown', e => {
  if (e.key === '/' && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName) && $('#q')) { e.preventDefault(); $('#q').focus(); }
});
function startTimers() {
  clearInterval(tick);
  if (!ss.get(T0)) ss.set(T0, Date.now());
  last = Date.now();
  const check = () => {
    if (!tok) return clearInterval(tick);
    const left = SESSION_MS - (Date.now() - +ss.get(T0));
    if (Date.now() - last > IDLE_MS) return logout('Выход из-за бездействия (15 мин)');
    if (left <= 0) return logout('Сессия истекла (8 ч)');
    const el = $('#ses'); if (el) el.textContent = `Сессия: ${Math.floor(left / 3.6e6)} ч ${Math.floor(left % 3.6e6 / 6e4)} мин`;
  };
  tick = setInterval(check, 15000); check();
}
function forget(msg) {
  ++navId; ++bootId; clearInterval(tick); ss.del(TK); ss.del(T0); tok = null; me = null; prods = []; users = []; lastKeys = []; sel.clear();
  const d = $('#dlg'); if (d?.open) d.close();
  boot().then(() => msg && toast(msg));
}
function logout(msg) { api('/api/auth/logout', 'POST').catch(() => {}); forget(msg); }

async function watchSession() {
  const t = tok;
  if (!t || document.hidden) return;
  try { await api('/api/auth/me'); }
  catch (e) { if (e.status === 401 && tok === t) forget('Сессия завершена, войдите заново'); }
}
setInterval(watchSession, 10000);
document.addEventListener('visibilitychange', watchSession);

// ---------- Cloudflare Turnstile
let tsToken = '', tsWidget = null;
const tsKey = () => (typeof CONFIG !== 'undefined' && CONFIG.turnstile && CONFIG.turnstile.siteKey) || '';
function initTs() {
  tsToken = ''; tsWidget = null;
  if (!tsKey()) return;
  const draw = () => {
    const box = $('#ts'); if (!box || !window.turnstile) return;
    tsWidget = turnstile.render(box, { sitekey: tsKey(), theme: 'dark', callback: t => { tsToken = t; }, 'expired-callback': () => { tsToken = ''; }, 'error-callback': () => { tsToken = ''; } });
  };
  if (window.turnstile) return draw();
  window.onTsLoad = draw;
  if (!document.getElementById('ts-api')) {
    const s = document.createElement('script');
    s.id = 'ts-api'; s.async = true;
    s.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit&onload=onTsLoad';
    document.head.append(s);
  }
}
function resetTs() { tsToken = ''; try { if (window.turnstile && tsWidget !== null) turnstile.reset(tsWidget); } catch {} }

// ---------- экраны входа
let fails = 0, lockUntil = 0;
function loginScreen() {
  view(`<div class="center"><form class="box" id="f">${brand(true)}<p class="mut">Авторизация в панели управления</p><input aria-label="Email или ник" name="i" placeholder="Email или ник" autocomplete="username" required autofocus><input aria-label="Пароль" name="p" type="password" placeholder="Пароль" autocomplete="current-password" required><label class="chk"><input type="checkbox" id="sp"> Показать пароль</label><div id="ts"></div><button id="go">Войти</button></form></div>`);
  initTs();
  $('#sp').onchange = e => { $('#f').p.type = e.target.checked ? 'text' : 'password'; };
  $('#f').onsubmit = async e => {
    e.preventDefault(); const f = e.target;
    const wait = Math.ceil((lockUntil - Date.now()) / 1000);
    if (wait > 0) return toast(`Слишком много попыток. Подождите ${wait} с`, true);
    if (tsKey() && !tsToken) return toast('Подтвердите, что вы не робот', true);
    const r = await act(() => api('/api/auth/login', 'POST', { email: f.i.value.trim(), password: f.p.value, turnstileToken: tsToken }), null, $('#go'));
    resetTs();
    if (r?.challenge) { fails = 0; return mailCodeScreen(r); }
    if (r?.token) { fails = 0; tok = r.token; ss.set(TK, tok); ss.set(T0, Date.now()); boot(); }
    else { f.p.value = ''; if (++fails >= 5) { fails = 0; lockUntil = Date.now() + 30000; toast('5 неудачных попыток — пауза 30 секунд', true); } }
  };
}
function mailCodeScreen(step) {
  view(`<div class="center"><form class="box" id="f"><h1>Подтверждение входа</h1><p class="mut">Отправили 6-значный код на ${esc(step.email || 'вашу почту')}.</p><input aria-label="Код подтверждения" name="c" inputmode="numeric" maxlength="6" pattern="[0-9]{6}" autocomplete="one-time-code" placeholder="123456" required autofocus><button id="go">Подтвердить</button><button type="button" class="g" id="back">Назад</button></form></div>`);
  $('#back').onclick = () => loginScreen();
  $('#f').onsubmit = async e => {
    e.preventDefault();
    const c = e.target.c.value.trim(); if (!/^[0-9]{6}$/.test(c)) return toast('Введите 6 цифр из письма', true);
    const r = await act(() => api('/api/auth/verify-code', 'POST', { challenge: step.challenge, code: c, purpose: 'login' }), null, $('#go'));
    if (r?.token) { tok = r.token; ss.set(TK, tok); ss.set(T0, Date.now()); boot(); }
    else e.target.c.select();
  };
}
function codeScreen() {
  view(`<div class="center"><form class="box" id="f"><h1>Подтверждение 2FA</h1><p class="mut">Введите 6-значный код из аутентификатора.</p><input aria-label="Код подтверждения" name="c" inputmode="numeric" maxlength="6" pattern="[0-9]{6}" autocomplete="one-time-code" placeholder="123456" required autofocus><button id="go">Подтвердить</button><button type="button" class="g" id="out">Выйти</button></form></div>`);
  $('#out').onclick = () => logout();
  $('#f').onsubmit = async e => {
    e.preventDefault();
    const c = e.target.c.value.trim(); if (!c) return;
    if (await act(() => api('/api/admin/mfa/verify', 'POST', { code: c }), null, $('#go'))) { ss.set(T0, Date.now()); boot(); }
    else e.target.c.select();
  };
}
async function setupScreen(first = true) {
  const r = await act(() => api('/api/admin/mfa/enroll', 'POST'));
  if (!r) return loadErrorScreen('Не удалось подключить 2FA. Повторите попытку.');
  view(`<div class="center"><form class="box" id="f"><h1>Включите 2FA</h1><p class="mut">${first ? 'Без 2FA админка закрыта. ' : ''}Добавьте ключ в Google Authenticator / Aegis / 1Password.</p>
  <label>Секретный ключ<span class="mono">${esc(r.secret)}</span></label><div class="row"><button type="button" class="g s" id="cs">Скопировать ключ</button><a href="${esc(r.uri)}" style="align-self:center;font-size:13px">Открыть в приложении</a></div>
  <input aria-label="Код подтверждения" name="c" inputmode="numeric" maxlength="6" pattern="[0-9]{6}" placeholder="Код из приложения" required autocomplete="off"><button id="go">Включить</button><button type="button" class="g" id="out">Выйти</button></form></div>`);
  $('#cs').onclick = () => copy(r.secret, 'Ключ скопирован');
  $('#out').onclick = () => logout();
  $('#f').onsubmit = async e => {
    e.preventDefault();
    const j = await act(() => api('/api/admin/mfa/verify', 'POST', { code: e.target.c.value.trim() }), '2FA включена', $('#go'));
    if (!j) return;
    ss.set(T0, Date.now());
    boot();
  };
}

// ---------- панель
function panel() {
  const n = ++navId;
  history.replaceState(null, '', '#' + tab);
  view(`<div class="layout">
    <nav>
      ${brand()}
      <div class="me"><span class="admin-avatar">${esc((me.username || 'A').slice(0,1).toUpperCase())}</span><div><b>${esc(me.username || me.email || '')}</b><span>Администратор</span></div></div>
      <div class="nav-list" aria-label="Разделы панели">
      ${Object.entries(TABS).map(([k, v]) => `<button data-t="${k}" class="${k === tab ? 'on' : ''}" ${k === tab ? 'aria-current="page"' : ''}>${icon(navIcons[k])}<span>${v}</span></button>`).join('')}
      </div>
      <div class="spacer"></div>
      <div class="nav-footer"><div id="ses"></div><a class="admin-home" href="/cabinet">${icon('home')} Личный кабинет</a><button class="g" id="out">${icon('logout')} Выйти</button></div>
    </nav>
    <section class="admin-workspace"><header class="admin-top"><span>Панель управления <span class="mut">/</span> ${esc(TABS[tab])}</span><a href="/">На сайт ${icon('external')}</a></header><main id="m"><div class="admin-loading box" role="status">Загрузка…</div></main></section>
  </div>`);
  $$('nav [data-t]').forEach(b => b.onclick = () => { tab = b.dataset.t; panel(); });
  const active = $('nav button.on'); if (active && matchMedia('(max-width:760px)').matches) active.scrollIntoView({block:'nearest',inline:'nearest'});
  $('#out').onclick = () => logout();
  startTimers();
  if (n === navId) Promise.resolve().then(() => n === navId && ({ stats, users: usersTab, keys: keysTab, promos: promosTab, purchases, partners, audit, sec })[tab]()).catch(e => { if (n === navId) showLoadError(e.message); });
}

async function stats() {
  const n = navId, r = await act(() => api('/api/admin/stats')); if (!r || n !== navId) return;
  const d = r.data || {};
  const c = (t, v, s = '') => `<div class="stat"><span class="mut">${t}</span><b>${esc(v ?? 0)}</b>${s ? `<span class="mut">${esc(s)}</span>` : ''}</div>`;
  $('#m').innerHTML = `<div class="head"><h2>Обзор проекта</h2><button class="g s" id="rf">↻ Обновить</button></div>
  <div class="cards">${c('Пользователей', d.users)}${c('Покупок / подписок', d.purchases)}${c('Выручка (buy)', money(d.revenue))}${c('Свободных ключей', d.free_keys)}${c('Оплаченных заказов', d.paid_orders)}</div>`;
  $('#rf').onclick = stats;
}

// ---------- пользователи
async function usersTab() {
  const n = navId;
  $('#m').innerHTML = `<div class="head"><h2>Пользователи <span class="mut" id="cnt"></span></h2><div class="bar" style="margin:0"><button class="g s" id="ex">CSV</button><button class="g s" id="rf">↻ Обновить</button></div></div>
  <div class="bar"><input id="q" placeholder="Поиск: ник, email, id  ( / )" autocomplete="off"><select id="fr">${opts(ROLES, 'Все роли')}</select><select id="fs"><option value="">Все статусы</option><option value="sub">С подпиской</option><option value="ok">Активные</option><option value="ban">Забаненные</option></select></div><div id="t"></div>`;
  let cur = [];
  const g = grid($('#t'), [
    { h: 'ID', v: u => u.id, s: u => +u.id },
    { h: 'Ник', v: u => `<a href="#" data-u="${u.id}"><b>${esc(u.username)}</b></a> ${u.banned ? '<span class="tag ban">бан</span>' : ''}`, s: u => String(u.username).toLowerCase() },
    { h: 'Email', v: u => esc(u.email), s: u => String(u.email).toLowerCase() },
    { h: 'Роль', v: u => `<span class="tag ${u.role === 'admin' ? 'admin' : ''}">${esc(u.role)}</span>`, s: u => u.role },
    { h: 'Подписка', v: u => (u.has_sub) ? `<span class="tag ok">активна</span>` : '<span class="mut">нет</span>', s: u => Number(u.has_sub) },
    { h: 'Баланс', v: u => money(u.balance), s: u => +u.balance },
    { h: 'HWID', v: u => u.hwid ? '<span class="tag admin">привязан</span>' : '<span class="mut">—</span>', s: u => u.hwid ? 1 : 0 },
    { h: 'Создан', v: u => fmt(u.created_at), s: u => String(u.created_at) },
    { h: '', v: u => `<button class="s g" data-u="${u.id}">Управлять</button>` }
  ], { sort: 0, dir: -1, after: l => { cur = l; $('#cnt').textContent = `${l.length} из ${users.length}`; } });
  const draw = (keep) => {
    if (n !== navId) return;
    const q = $('#q').value.trim().toLowerCase(), ro = $('#fr').value, st = $('#fs').value;
    g.set(users.filter(u =>
      (!q || [u.id, u.username, u.email, u.hwid].join(' ').toLowerCase().includes(q)) &&
      (!ro || u.role === ro) &&
      (!st || (st === 'ban' && !!u.banned) || (st === 'ok' && !u.banned) || (st === 'sub' && (u.has_sub)))
    ), keep);
  };
  const load = async () => { if (n !== navId) return; const r = await act(() => api('/api/admin/users'), null, $('#rf')); if (n !== navId) return; if (!r) { if (!users.length) $('#t').innerHTML = '<div class="box mut">Не удалось загрузить пользователей. Нажмите «Обновить».</div>'; return; } users = r.data || []; draw(true); };
  refreshUsers = load;
  $('#q').oninput = debounce(() => draw()); $('#fr').onchange = $('#fs').onchange = () => draw();
  $('#rf').onclick = load;
  $('#ex').onclick = () => exportCsv('users', ['ID', 'Ник', 'Email', 'Роль', 'Баланс', 'Покупок', 'HWID', 'Забанен', 'Создан'], cur.map(u => [+u.id, u.username, u.email, u.role, +u.balance, +u.purchases, u.hwid || '', u.banned ? 'да' : 'нет', u.created_at]));
  $('#t').addEventListener('click', e => { const a = e.target.closest('[data-u]'); if (a) { e.preventDefault(); userDlg(users.find(x => x.id == a.dataset.u)); } });
  await load();
}

async function userDlg(u) {
  if (!u) return;
  const n = navId;
  if (!prods.length) prods = (await act(() => api('/api/products')))?.data || [];
  if (n !== navId) return;
  const isA = u.role === 'admin', d = $('#dlg');
  d.onclose = () => { d.innerHTML = ''; };

  d.innerHTML = `<form class="stack" id="uf" novalidate>
  <div class="head">
    <div><h2>${esc(u.username)} <span class="mut">#${u.id}</span> ${u.banned ? '<span class="tag ban">бан</span>' : ''}</h2>
    <div class="mut">${esc(u.email)} · баланс ${money(u.balance)} · с ${fmt(u.created_at)}</div></div>
    <button type="button" class="g s" data-a="x" aria-label="Закрыть"><svg width="20" height="20" class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#close"/></svg></button>
  </div>
  <div class="row">
    <button type="button" class="g s" data-a="cid">Копировать ID</button>
    <button type="button" class="g s" data-a="cem">Копировать Email</button>
  </div><hr>

  <b>Выдать подписку / товар</b>
  <div class="row">
    <label>Товар<select id="prod">${prods.map(p => `<option value="${esc(p.id)}">${esc(p.title)}</option>`).join('')}</select></label>
    <button type="button" data-a="gprod" style="align-self:end" ${prods.length ? '' : 'disabled'}>Выдать подписку</button>
  </div><hr>

  ${isA ? '<p class="mut">Это администратор — редактирование профиля заблокировано.</p>' : `
  <b>Профиль и баланс</b>
  <div class="row"><label>Ник<input name="username" value="${esc(u.username)}" maxlength="64" autocomplete="off"></label><label>Email<input name="email" value="${esc(u.email)}" maxlength="254" autocomplete="off"></label></div>
  <div class="row"><label>Роль<select name="role">${ROLES.map(r => `<option ${r === u.role ? 'selected' : ''}>${r}</option>`).join('')}</select></label><label>Баланс (установить)<input name="balance" type="number" step="0.01" value="${esc(u.balance)}"></label></div>
  <label>Новый пароль (мин. 8, пусто = не менять)<input name="password" type="password" autocomplete="new-password"></label>
  <button type="button" class="g" data-a="save">Сохранить изменения профиля</button><hr>`}

  <div class="row"><label>Начислить / списать ₽<input id="amt" type="number" step="0.01" placeholder="Например: 500 или -200"></label><button type="button" class="g" data-a="grant" style="align-self:end">Применить</button></div>

  <div class="row">
    <label>Выдать косметику (ID)<input id="cos" type="number" min="1" step="1"></label>
    <button type="button" class="g" data-a="gcos" style="align-self:end">Выдать</button>
  </div>

  <div class="row"><label>HWID устройства<input value="${esc(u.hwid || 'Не привязан')}" readonly></label>${u.hwid ? `<button type="button" class="g" data-a="rhwid" style="align-self:end">Сбросить HWID</button>` : ''}<button type="button" class="g" data-a="khwid" style="align-self:end">Создать ключ сброса HWID</button></div><div id="khout"></div><hr>
  <div class="row">${isA ? '' : `<button type="button" class="g" data-a="ban">${u.banned ? 'Разбанить' : 'Забанить'}</button>`}</div>
  </form>`;
  if (!d.open) d.showModal();

  const f = $('#uf'), val = k => f.elements[k]?.value ?? '';
  f.onsubmit = e => { e.preventDefault(); f.querySelector('[data-a=save]')?.click(); };
  f.onclick = async e => {
    const b = e.target.closest('[data-a]'); if (!b) return;
    e.preventDefault();
    const a = b.dataset.a, id = u.id, bad = m => toast(m, true);
    let r, stay = true;
    if (a === 'x') return d.close();
    if (a === 'cid') return copy(String(id), 'ID скопирован');
    if (a === 'cem') return copy(u.email, 'Email скопирован');
    if (a === 'save') {
      const body = { userId: id }, ch = [];
      const un = val('username').trim(), em = val('email').trim(), ro = val('role'), ba = val('balance'), pw = val('password');
      if (!/^[A-Za-z0-9_]{3,20}$/.test(un)) return bad('Ник: 3–20 символов (латиница, цифры, _)');
      if (un !== u.username) { body.username = un; ch.push(`ник: ${u.username} → ${un}`); }
      if (!/^\S+@\S+\.\S+$/.test(em)) return bad('Некорректный email');
      if (em !== u.email) { body.email = em; ch.push(`email: ${u.email} → ${em}`); }
      if (ro !== u.role) { body.role = ro; ch.push(`РОЛЬ: ${u.role} → ${ro}`); }
      if (ba !== '' && +ba !== +u.balance) {
        if (!isFinite(+ba) || +ba < 0) return bad('Некорректный баланс');
        body.balance = ba; ch.push(`баланс: ${money(u.balance)} → ${money(ba)}`);
      }
      if (pw) { if (pw.length < 8) return bad('Пароль минимум 8 символов'); body.password = pw; ch.push('новый пароль'); }
      if (!ch.length) return toast('Изменений нет');
      if (!confirm('Применить изменения?\n\n• ' + ch.join('\n• '))) return;
      r = await act(() => api('/api/admin/users/update', 'POST', body), 'Сохранено', b);
    }
    if (a === 'grant') {
      const raw = $('#amt').value, n = +raw;
      if (!raw || !isFinite(n) || n === 0) return bad('Введите сумму (не 0)');
      if (!confirm(`${n > 0 ? 'Начислить' : 'Списать'} ${money(Math.abs(n))} — ${u.username}?`)) return;
      r = await act(() => api('/api/admin/users/grant', 'POST', { userId: id, amount: raw }), 'Баланс обновлён', b);
    }
    if (a === 'gprod') {
      const pid = $('#prod').value;
      if (!pid) return bad('Выберите товар');
      r = await act(() => api('/api/admin/users/grant', 'POST', { userId: id, productId: pid }), 'Подписка выдана', b);
    }
    if (a === 'gcos') {
      const cid = $('#cos').value;
      if (!/^\d+$/.test(cid) || +cid < 1) return bad('Введите корректный ID косметики');
      r = await act(() => api('/api/admin/users/grant', 'POST', { userId: id, cosmeticId: cid }), 'Косметика выдана', b);
    }
    if (a === 'khwid') {
      const hp = prods.find(p => p.type === 'hwid_reset'); if (!hp) return bad('Товар «Сброс HWID» не найден');
      const j = await act(() => api('/api/admin/keys/generate', 'POST', { productId: hp.id, count: 1 }), null, b);
      const list = j?.keys || [];
      if (list.length && n === navId && d.open) { lastKeys = list; $('#khout').innerHTML = `<div class="mono">${esc(list[0])}</div><button type="button" class="g s" id="khc" style="margin-top:8px">Копировать ключ</button>`; $('#khc').onclick = () => copy(list[0], 'Ключ скопирован'); toast('Ключ сброса HWID создан'); }
      return;
    }
    if (a === 'rhwid') { if (!confirm('Сбросить HWID?')) return; r = await act(() => api('/api/admin/users/update', 'POST', { userId: id, reset_hwid: true }), 'HWID сброшен', b); }
    if (a === 'ban') { if (!confirm(`${u.banned ? 'Разбанить' : 'Забанить'} ${u.username}?`)) return; r = await act(() => api('/api/admin/users/ban', 'POST', { userId: id, banned: !u.banned }), 'Готово', b); }
    if (!r || n !== navId || !d.open) return;
    await refreshUsers?.();
    if (n !== navId || !d.open) return;
    const fresh = users.find(x => x.id == id);
    if (stay && fresh) userDlg(fresh); else d.close();
  };
}

// ---------- ключи
async function keysTab() {
  const n = navId;
  if (!prods.length) prods = (await act(() => api('/api/products')))?.data || [];
  if (n !== navId) return;
  const titles = prods.map(p => p.title);
  $('#m').innerHTML = `<h2>Генератор и база ключей <span class="mut" id="cnt"></span></h2>
  <div class="box stack" style="margin-bottom:16px">
    <b>Создать новые ключи</b>
    <div class="bar" style="margin:0">
      <select id="kp">${prods.map(p => `<option value="${esc(p.id)}">${esc(p.title)}</option>`).join('')}</select>
      <input id="kn" type="number" min="1" max="50" value="1" style="max-width:95px" title="Количество">
      <button id="kg" ${prods.length ? '' : 'disabled'}>Создать</button>
      <button id="kh" class="g" ${prods.some(p => p.type === 'hwid_reset') ? '' : 'disabled'}>Ключ сброса HWID</button>
    </div>
    <div id="kout"></div>
  </div>
  <div class="bar"><input id="q" placeholder="Поиск по ключу  ( / )" autocomplete="off"><select id="fp">${opts(titles, 'Все товары')}</select><select id="fs"><option value="">Все</option><option value="free">Свободные</option><option value="used">Использованные</option></select><button class="g s" id="ex">CSV</button><button class="g s" id="rf">↻</button></div>
  <div class="bar" id="selbar"></div><div id="t"></div>`;
  let keys = [], cur = [];
  const selBar = () => {
    $('#selbar').innerHTML = sel.size ? `<span class="mut">Выбрано: ${sel.size}</span><button class="g s" id="sc">Копировать</button><button class="d s" id="sd">Удалить</button><button class="g s" id="sx">Снять выбор</button>` : '';
    const sa = $('#sa'); if (sa) { const fr = cur.filter(k => !k.used_by); sa.checked = !!fr.length && fr.every(k => sel.has(k.key)); }
  };
  const g = grid($('#t'), [
    { h: '<input type="checkbox" id="sa" title="Выбрать все свободные">', v: k => k.used_by ? '' : `<input type="checkbox" data-sel="${esc(k.key)}" ${sel.has(k.key) ? 'checked' : ''}>` },
    { h: 'Ключ', v: k => `<code>${esc(k.key)}</code> <button class="g s" data-c="${esc(k.key)}" title="Копировать">⧉</button>` },
    { h: 'Товар', v: k => esc(k.product_title), s: k => String(k.product_title).toLowerCase() },
    { h: 'Создан', v: k => fmt(k.created_at), s: k => String(k.created_at) },
    { h: 'Статус', v: k => k.used_by ? '<span class="tag warn">' + esc(k.used_by) + ' · ' + fmt(k.used_at) + '</span>' : '<span class="tag ok">свободен</span>', s: k => k.used_by ? 1 : 0 },
    { h: '', v: k => k.used_by ? '' : `<button class="s d" data-k="${esc(k.key)}">Удалить</button>` }
  ], { sort: 3, dir: -1, after: l => { cur = l; $('#cnt').textContent = `${l.length} из ${keys.length} · свободно ${keys.filter(k => !k.used_by).length}`; selBar(); } });
  const draw = keep => {
    if (n !== navId) return;
    const q = $('#q').value.trim().toLowerCase(), p = $('#fp').value, s = $('#fs').value;
    g.set(keys.filter(k => (!q || String(k.key).toLowerCase().includes(q)) && (!p || k.product_title === p) && (!s || (s === 'used') === !!k.used_by)), keep);
  };
  const load = async () => {
    if (n !== navId) return; const r = await act(() => api('/api/admin/keys'), null, $('#rf')); if (n !== navId) return; if (!r) { if (!keys.length) $('#t').innerHTML = '<div class="box mut">Не удалось загрузить ключи. Нажмите «Обновить».</div>'; return; }
    keys = r.data; const have = new Set(keys.filter(k => !k.used_by).map(k => k.key)); [...sel].forEach(k => have.has(k) || sel.delete(k)); draw(true);
  };
  const showNew = () => {
    $('#kout').innerHTML = lastKeys.length ? `<div class="mono">${lastKeys.map(esc).join('<br>')}</div><div class="row" style="margin-top:8px"><button class="g s" id="nc">Копировать все</button><button class="g s" id="nd">Скачать .txt</button></div>` : '';
    if (lastKeys.length) { $('#nc').onclick = () => copy(lastKeys.join('\n'), 'Ключи скопированы'); $('#nd').onclick = () => saveFile('keys.txt', lastKeys.join('\n')); }
  };
  $('#q').oninput = debounce(() => draw()); $('#fp').onchange = $('#fs').onchange = () => draw();
  $('#rf').onclick = load;
  $('#ex').onclick = () => exportCsv('keys', ['Ключ', 'Товар', 'Создан', 'Использован кем', 'Когда'], cur.map(k => [k.key, k.product_title, k.created_at, k.used_by ?? '', k.used_at ?? '']));
  $('#t').addEventListener('click', async e => {
    const c = e.target.closest('[data-c]'); if (c) return copy(c.dataset.c, 'Ключ скопирован');
    const del = e.target.closest('[data-k]');
    if (del && confirm('Удалить ключ ' + del.dataset.k + '?')) { if (await act(() => api('/api/admin/keys', 'DELETE', { key: del.dataset.k }), 'Удалён', del)) { sel.delete(del.dataset.k); load(); } }
  });
  $('#t').addEventListener('change', e => {
    const t = e.target;
    if (t.dataset.sel) { t.checked ? sel.add(t.dataset.sel) : sel.delete(t.dataset.sel); selBar(); }
    if (t.id === 'sa') { cur.filter(k => !k.used_by).forEach(k => t.checked ? sel.add(k.key) : sel.delete(k.key)); draw(true); }
  });
  $('#selbar').addEventListener('click', async e => {
    const id = e.target.closest('button')?.id;
    if (id === 'sx') { sel.clear(); draw(true); }
    if (id === 'sc') copy([...sel].join('\n'), `Скопировано ключей: ${sel.size}`);
    if (id === 'sd' && confirm(`Удалить выбранные ключи (${sel.size})?`)) {
      e.target.disabled = true; let ok = 0;
      for (const key of [...sel]) {
        try { await api('/api/admin/keys', 'DELETE', { key }); sel.delete(key); ok++; }
        catch (er) { toast(`${key}: ${er.message}`, true); break; }
      }
      toast(`Удалено: ${ok}`); load();
    }
  });
  $('#kg').onclick = async e => {
    const cnt = +$('#kn').value, pid = $('#kp').value;
    if (!pid) return toast('Выберите товар', true);
    if (!Number.isInteger(cnt) || cnt < 1 || cnt > 50) return toast('Количество: от 1 до 50', true);
    const j = await act(() => api('/api/admin/keys/generate', 'POST', { productId: pid, count: cnt }), null, e.target);
    if (j && n === navId) { lastKeys = j.keys || []; showNew(); toast(`Создано ключей: ${lastKeys.length}`); load(); }
  };
  $('#kh').onclick = async e => {
    const hp = prods.find(p => p.type === 'hwid_reset'); if (!hp) return toast('Товар «Сброс HWID» не найден', true);
    const j = await act(() => api('/api/admin/keys/generate', 'POST', { productId: hp.id, count: 1 }), null, e.target);
    if (j && n === navId) { lastKeys = j.keys || []; showNew(); toast('Ключ сброса HWID создан'); load(); }
  };
  showNew(); await load();
}

// ---------- подписки и покупки
async function partners() {
  const n = navId, result = await act(() => api('/api/admin/partnerships'));
  if (!result || n !== navId) return;
  $('#m').innerHTML = '<h2>Заявки на медиапартнёрство</h2><div id="partners"></div>';
  grid($('#partners'), [
    {h:'Дата',v:p=>esc(fmt(p.submitted_at)),s:p=>p.submitted_at},
    {h:'Аккаунт',v:p=>esc(p.username)+' #'+esc(p.user_id),s:p=>p.username},
    {h:'Площадка',v:p=>esc(p.platform),s:p=>p.platform},
    {h:'Канал',v:p=>`<a href="${esc(p.channel)}" target="_blank" rel="noopener noreferrer">${esc(p.channel)}</a>`},
    {h:'Контакт',v:p=>esc(p.contact)}
  ]).set(result.data);
}

async function purchases() {
  const n = navId, result = await act(() => api('/api/admin/purchases'));
  if (!result || n !== navId) return;
  $('#m').innerHTML = '<h2>Подписки и покупки</h2><div class="bar"><input id="q" placeholder="Ник, ID или тариф"><span class="mut">Последние 500 записей</span></div><div id="t"></div>';
  const list = grid($('#t'), [
    {h:'Дата',v:p=>esc(fmt(p.purchased_at)),s:p=>p.purchased_at},
    {h:'Аккаунт',v:p=>esc(p.username)+' #'+esc(p.user_id),s:p=>p.username},
    {h:'Тариф',v:p=>esc(p.title),s:p=>p.title},
    {h:'Источник',v:p=>esc(({buy:'Баланс', pay:'Оплата', preorder:'Оплата 26.4', key:'Ключ',admin:'Администратор'})[p.source] || p.source)},
    {h:'Цена',v:p=>money(p.price),s:p=>+p.price},
    {h:'Доступ',v:p=>p.waiting ? 'С релиза' : p.product_id === 5 ? 'Разовый' : p.expires_at ? esc(fmt(p.expires_at)) : 'Навсегда'}
  ]);
  const draw = () => {
    const q = $('#q').value.trim().toLowerCase();
    list.set(result.data.filter(p => [p.username,p.user_id,p.title].join(' ').toLowerCase().includes(q)));
  };
  $('#q').oninput = draw;
  draw();
}

// ---------- промокоды
async function promosTab() {
  const n = navId;
  $('#m').innerHTML = `<div class="head"><h2>Промокоды</h2><button class="g s" id="rf">${icon('refresh')} Обновить</button></div>
  <div class="cards promo-stats" id="promo-stats"></div>
  <form class="box stack promo-form" id="promo-form">
    <h3>Создать промокод</h3>
    <div class="row">
      <label>Код<input id="pc" maxlength="24" pattern="[A-Za-z0-9_-]{2,24}" placeholder="SNOW10" autocomplete="off" required></label>
      <label>Скидка, %<input id="pd" type="number" min="1" max="99" step="1" value="10" required></label>
      <label>Лимит использований<input id="pm" type="number" min="0" max="1000000" step="1" value="0" required><small>0 — без ограничения</small></label>
      <label>Срок, дней<input id="pe" type="number" min="0" max="36500" step="1" value="0" required><small>0 — бессрочно</small></label>
    </div>
    <div><button id="pg" type="submit">${icon('plus')} Создать промокод</button></div>
  </form>
  <div class="bar"><input id="q" placeholder="Поиск по коду" autocomplete="off"><select id="promo-filter"><option value="">Все статусы</option><option value="active">Активные</option><option value="expired">Истёкшие</option><option value="used">Исчерпанные</option><option value="disabled">Отключённые</option></select></div>
  <div id="t" aria-live="polite"></div>`;
  let all = [];
  const status = p => !p.active ? 'disabled' : p.expires_at && Date.parse(p.expires_at) <= Date.now() ? 'expired' : p.max_uses && p.uses >= p.max_uses ? 'used' : 'active';
  const state = p => ({disabled:'<span class="tag ban">отключён</span>',expired:'<span class="tag warn">истёк</span>',used:'<span class="tag warn">исчерпан</span>',active:'<span class="tag ok">активен</span>'})[status(p)];
  const g = grid($('#t'), [
    { h: 'Код', v: p => `<button class="g s copy-code" data-copy="${esc(p.code)}" title="Копировать код"><code>${esc(p.code)}</code></button>`, s: p => p.code },
    { h: 'Скидка', v: p => '-' + esc(p.discount) + '%', s: p => +p.discount },
    { h: 'Использования', v: p => `<b>${esc(p.uses)}</b> / ${p.max_uses ? esc(p.max_uses) : '∞'}`, s: p => +p.uses },
    { h: 'Статус', v: state, s: status },
    { h: 'Истекает', v: p => p.expires_at ? fmt(p.expires_at) : 'Бессрочно', s: p => String(p.expires_at ?? '9999') },
    { h: 'Создан', v: p => fmt(p.created_at), s: p => String(p.created_at) },
    { h: '', v: p => p.active ? `<button class="d s" data-rm="${esc(p.code)}">Отключить</button>` : '—' }
  ], { sort: 5, dir: -1 });
  const draw = () => {
    if (n !== navId) return;
    const q = $('#q').value.trim().toLowerCase(), f = $('#promo-filter').value;
    g.set(all.filter(p => (!q || p.code.toLowerCase().includes(q)) && (!f || status(p) === f)));
    $('#promo-stats').innerHTML = [['Всего кодов',all.length],['Активные',all.filter(p => status(p)==='active').length],['Использований',all.reduce((a,p)=>a+Number(p.uses||0),0)]].map(([label,v])=>`<div class="stat"><span class="mut">${label}</span><b>${v}</b></div>`).join('');
  };
  const load = async () => {
    if (n !== navId) return;
    const j = await act(() => api('/api/admin/promos'), null, $('#rf'));
    if (n !== navId) return;
    if (!j) { if (!all.length) $('#t').innerHTML = '<div class="box mut">Не удалось загрузить промокоды. Нажмите «Обновить».</div>'; return; }
    all = Array.isArray(j.data) ? j.data : []; draw();
  };
  $('#q').oninput = draw; $('#promo-filter').onchange = draw; $('#rf').onclick = load;
  $('#promo-form').onsubmit = async e => {
    e.preventDefault();
    $('#pc').value = $('#pc').value.trim().toUpperCase();
    if (!e.target.reportValidity()) return;
    const j = await act(() => api('/api/admin/promos/create', 'POST', { code: $('#pc').value, discount: +$('#pd').value, maxUses: +$('#pm').value, days: +$('#pe').value }), null, $('#pg'));
    if (j && n === navId) { e.target.reset(); toast('Создан: ' + j.code); await load(); }
  };
  $('#t').addEventListener('click', async e => {
    const cp = e.target.closest('[data-copy]'); if (cp) return copy(cp.dataset.copy, 'Код скопирован');
    const rm = e.target.closest('[data-rm]');
    if (rm && confirm('Отключить промокод ' + rm.dataset.rm + '? История использований сохранится.') && await act(() => api('/api/admin/promos', 'DELETE', { code: rm.dataset.rm }), 'Промокод отключён', rm)) await load();
  });
  await load();
}

// ---------- журнал
async function audit() {
  const n = navId, r = await act(() => api('/api/admin/audit')); if (!r || n !== navId) return;
  const all = r.data, acts = [...new Set(all.map(a => a.action))].filter(Boolean).sort(), adm = [...new Set(all.map(a => a.admin))].filter(Boolean).sort();
  $('#m').innerHTML = `<div class="head"><h2>Журнал действий админов <span class="mut" id="cnt"></span></h2><button class="g s" id="ex">CSV</button></div><div class="bar"><input id="q" placeholder="Поиск по деталям  ( / )" autocomplete="off"><select id="fa">${opts(acts, 'Все действия')}</select><select id="fm">${opts(adm, 'Все админы')}</select></div><div id="t"></div>`;
  let cur = [];
  const g = grid($('#t'), [
    { h: 'Время', v: a => fmt(a.ts), s: a => String(a.ts) },
    { h: 'Админ', v: a => `<b>${esc(a.admin)}</b>`, s: a => String(a.admin).toLowerCase() },
    { h: 'Действие', v: a => `<span class="tag admin">${esc(a.action)}</span>`, s: a => String(a.action) },
    { h: 'Детали', v: a => esc(a.detail), c: 'wrap' }
  ], { sort: 0, dir: -1, size: 50, after: l => { cur = l; $('#cnt').textContent = `${l.length} из ${all.length}`; } });
  const draw = () => { if (n !== navId) return; const q = $('#q').value.trim().toLowerCase(), x = $('#fa').value, m = $('#fm').value; g.set(all.filter(a => (!q || String(a.detail ?? '').toLowerCase().includes(q)) && (!x || a.action === x) && (!m || a.admin === m))); };
  $('#q').oninput = debounce(draw); $('#fa').onchange = $('#fm').onchange = draw;
  $('#ex').onclick = () => exportCsv('audit', ['Время', 'Админ', 'Действие', 'Детали'], cur.map(a => [a.ts, a.admin, a.action, a.detail ?? '']));
  draw();
}

// ---------- безопасность
function sec() {
  const t0 = +ss.get(T0) || Date.now(), end = new Date(t0 + SESSION_MS);
  $('#m').innerHTML = `<h2>Безопасность</h2>
  <div class="box stack" style="max-width:440px;margin-bottom:16px"><b>Активная сессия</b><p class="mut">Вход: ${fmt(t0)} · автовыход: ${fmt(end)}<br>Автоблокировка при бездействии через 15 минут.</p><button class="g" id="out_sec">Выйти</button></div>`;
  $('#out_sec').onclick = () => logout();
}

async function boot() {
  const id = ++bootId; ++navId; clearInterval(tick);
  if (!tok) return loginScreen();
  try { const response = await api('/api/auth/me'); if (id !== bootId) return; me = response.user; } catch (e) {
    if (id !== bootId) return;
    if (e.status === 401) { ss.del(TK); ss.del(T0); tok = null; return loginScreen(); }
    view('<div class="center"><div class="box"><h1>Нет связи</h1><p class="mut">' + esc(e.message) + '</p><button id="re">Повторить</button></div></div>');
    return $('#re').onclick = () => boot();
  }
  if (id !== bootId) return;
  if (me?.role !== 'admin') { view('<div class="center"><div class="box"><h1>Нет доступа</h1><p class="mut">Этот аккаунт не является администратором.</p><button id="out">Выйти</button></div></div>'); return $('#out').onclick = () => logout(); }
  let s; try { s = await api('/api/admin/mfa/status'); } catch(e) { if (id === bootId) loadErrorScreen(e.message); return; }
  if (id !== bootId) return;
  if (!s.enrolled) return setupScreen();
  if (!s.verified) return codeScreen();
  panel();
}
boot();
