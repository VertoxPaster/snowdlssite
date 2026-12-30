/* ============================================================
   SNOWCLIENT — CABINET SCRIPT
   ============================================================ */

'use strict';

let currentLang = localStorage.getItem('snow_lang') || CONFIG.defaultLanguage || 'ru';
const TOKEN_KEY = CONFIG.auth?.tokenKey || 'vortex_token';
const FUNPAY_URL = CONFIG.payment?.funpayUrl || 'https://funpay.com/lots/offer?id=78533148';

let currentUser = null;

const tt = key => (CONFIG.i18n[currentLang] && CONFIG.i18n[currentLang][key]) ?? CONFIG.i18n.ru[key] ?? key;
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function getToken() { try { return localStorage.getItem(TOKEN_KEY); } catch { return null; } }
function setToken(t) { try { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY); } catch {} }

function handleExpired() {
  setToken(null);
  location.replace('/?auth=login&next=cabinet');
}

async function api(path, { method = 'GET', body, token = getToken(), timeout = 8000 } = {}) {
  const headers = { 'Accept': 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (token) headers['Authorization'] = 'Bearer ' + token;

  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);

  try {
    const res = await fetch(path, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: ctrl.signal
    });

    let data = {};
    try { data = await res.json(); } catch {}
    if (!res.ok) {
      const err = new Error(data.message || ('HTTP ' + res.status));
      err.status = res.status;
      throw err;
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}

document.addEventListener('DOMContentLoaded', async () => {
  applyColors();

  buildLangDropdown();
  setLanguage(currentLang);


  document.getElementById('avatarFile')?.addEventListener('change', e => {
    const f = e.target.files && e.target.files[0];
    e.target.value = '';
    if (f) uploadAvatar(f);
  });

  document.addEventListener('click', e => {
    const sel = document.getElementById('langSelector');
    if (sel && !sel.contains(e.target)) closeLangDropdown();
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') closeLangDropdown();
  });

  setupCabNav();
  setupHistory();
  setupCreators();

  await bootCabinet();
});

function applyColors() {
  const c = CONFIG.colors;
  const s = document.documentElement.style;
  s.setProperty('--primary', c.primary);
  s.setProperty('--primary-light', c.primaryLight);
  s.setProperty('--primary-dark', c.primaryDark);
  s.setProperty('--secondary', c.secondary);
  if (c.accent) s.setProperty('--accent', c.accent);
  s.setProperty('--bg', c.bg);
  s.setProperty('--bg-card', c.bgCard);
  s.setProperty('--bg-card-hover', c.bgCardHover);
  s.setProperty('--text', c.text);
  s.setProperty('--text-muted', c.textMuted);
  s.setProperty('--border', c.border);
  s.setProperty('--success', c.success);
  s.setProperty('--glow', c.glow);
}

async function bootCabinet() {
  const token = getToken();
  if (!token) {
    handleExpired();
    return;
  }

  try {
    const me = await api('/api/auth/me');
    currentUser = me.data || me.user;
    if (!currentUser) throw new Error('Unauthorized');

    renderProfile();
    await loadPurchases();
  } catch (e) {
    handleExpired();
  }
}

function renderProfile() {
  const u = currentUser;
  if (!u) return;

  const uname = u.username || '?';
  const displayName = uname; // отображаемое имя = ник, менять нельзя

  renderAvatar(document.getElementById('cabAvatar'), u);
  renderAvatar(document.getElementById('setAvatarPreview'), u);
  const rm = document.getElementById('avatarRemoveBtn');
  if (rm) rm.hidden = !u.avatar;

  document.getElementById('cabName').textContent = displayName;
  document.getElementById('cabUid').textContent = u.uid ?? u.id ?? '?';

  const metaParts = [];
  if (displayName.toLowerCase() !== uname.toLowerCase()) metaParts.push('@' + uname);
  if (u.email) metaParts.push(u.email);
  document.getElementById('cabEmail').textContent = metaParts.join(' · ');

  document.getElementById('setDisplayName').value = displayName;

  const roleEl = document.getElementById('cabRole');
  const roleMap = {
    admin: tt('roleAdmin'),
    moderator: tt('roleModerator'),
    beta_tester: tt('roleBeta')
  };
  roleEl.textContent = roleMap[u.role] || tt('roleUser');
  roleEl.classList.toggle('admin', u.role === 'admin');

  const hasSub = Boolean(u.has_subscription);
  document.getElementById('access').classList.toggle('subscribed',hasSub);
  document.getElementById('joined').textContent = u.created_at ? ' · ' + new Date(u.created_at).toLocaleDateString('ru-RU') : '';
  document.getElementById('dashSub').textContent = hasSub ? 'Активна' : 'Неактивна';
  document.getElementById('dashExpiry').textContent = hasSub ? '' : 'Minecraft 1.21.11';


  const adminBtn = document.getElementById('cabAdminBtn');
  if (adminBtn) {
    adminBtn.hidden = u.role !== 'admin';
    adminBtn.href = '/admin';
    adminBtn.onclick = async event => {
      event.preventDefault();
      try {
        await api('/api/admin/entry', {method:'POST', body:{}});
        sessionStorage.setItem('vortex_token', getToken());
        sessionStorage.setItem('vortex_t0', String(Date.now()));
        location.assign('/admin');
      } catch (e) { showToast(e.message,'error'); }
    };
  }

  // Запуски клиента
  const launches = Number(u.launch_count) || 0;
  const lcEl = document.getElementById('cabLaunchCount');
  const llEl = document.getElementById('cabLaunchLast');
  if (lcEl) lcEl.textContent = launches.toLocaleString(currentLang === 'uk' ? 'uk-UA' : currentLang);
  if (llEl) llEl.textContent = u.last_launch_at ? tt('cabLaunchLast') + fmtDate(u.last_launch_at) : tt('cabLaunchNone');

  updateNavBadges(hasSub);

  // Блок скачивания клиента
  document.getElementById('clientAllowedBox').hidden = !hasSub;
  document.getElementById('clientLockedBox').hidden = hasSub;
}

/* аватар по умолчанию: первая буква ника на чёрном фоне */
function renderAvatar(el, u) {
  if (!el || !u) return;
  const letter = (String(u.username || '?').trim().charAt(0) || '?').toUpperCase();
  const initial = () => {
    el.textContent = letter;
    el.classList.add('avatar-initial');
  };
  const custom = u.avatar && /^\/uploads\/local\/[\w.-]+$/.test(String(u.avatar));
  if (!custom) return initial();
  el.classList.remove('avatar-initial');
  const img = document.createElement('img');
  img.alt = '';
  img.addEventListener('error', initial, { once: true });
  img.src = u.avatar;
  el.textContent = '';
  el.append(img);
}

/* ── Навигация кабинета ── */
const CAB_TABS = ['overview', 'client', 'keys', 'media', 'settings'];
const CAB_TAB_KEYS = { overview: 'cabTabOverview', client: 'cabTabClientShort', keys: 'cabTabKeysShort', media:'Медиапартнёрство', settings: 'cabTabSettings' };
let cabTab = 'overview';

function readTabFromUrl() {
  const h = location.hash.replace('#', '');
  if (CAB_TABS.includes(h)) return h;
  try {
    const saved = sessionStorage.getItem('cab_tab');
    if (CAB_TABS.includes(saved)) return saved;
  } catch {}
  return 'overview';
}

function updateCrumb() {
  const cur = document.getElementById('cabCrumbCurrent');
  if (cur) cur.textContent = tt(CAB_TAB_KEYS[cabTab]);
  document.title = tt(CAB_TAB_KEYS[cabTab]) + ' — ' + tt('cabTitle') + ' — SnowClient';
}

function switchCabTab(tab, opts = {}) {
  if (!CAB_TABS.includes(tab)) tab = 'overview';
  const { push = true, focus = false, scroll = true } = opts;
  cabTab = tab;

  document.querySelectorAll('[data-tab]').forEach(b => {
    const on = b.dataset.tab === tab;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
    b.tabIndex = on ? 0 : -1;
    if (on && focus && b.offsetParent !== null) b.focus({ preventScroll: true });
  });
  document.querySelectorAll('.cab-panel').forEach(p => {
    p.classList.toggle('active', p.id === 'panel-' + tab);
  });

  const slot = document.getElementById(tab === 'keys' ? 'keysSlot' : 'overviewSlot');
  const form = document.getElementById('cabKeyForm');
  if (form.parentElement !== slot) slot.append(form);
  closeLangDropdown();
  updateCrumb();
  try { sessionStorage.setItem('cab_tab', tab); } catch {}

  if (push && location.hash !== '#' + tab) {
    history.pushState(null, '', '#' + tab);
  }

  if (scroll) {
    const layout = document.querySelector('.cab-main');
    if (layout && layout.getBoundingClientRect().top < 70) {
      layout.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }
}

function setupCabNav() {
  switchCabTab(readTabFromUrl(), { push: false, scroll: false });
  if (location.hash.replace('#', '') !== cabTab) {
    history.replaceState(null, '', '#' + cabTab);
  }

  // Назад / вперёд в браузере и ручная правка хэша
  window.addEventListener('hashchange', () => {
    const h = location.hash.replace('#', '');
    if (CAB_TABS.includes(h) && h !== cabTab) switchCabTab(h, { push: false });
  });

  // Стрелки внутри списка вкладок (боковое меню и нижняя панель)
  document.querySelectorAll('[role="tablist"]').forEach(list => {
    list.addEventListener('keydown', e => {
      const keys = ['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End'];
      if (!keys.includes(e.key)) return;
      e.preventDefault();
      let i = CAB_TABS.indexOf(cabTab);
      if (e.key === 'Home') i = 0;
      else if (e.key === 'End') i = CAB_TABS.length - 1;
      else if (e.key === 'ArrowDown' || e.key === 'ArrowRight') i = (i + 1) % CAB_TABS.length;
      else i = (i - 1 + CAB_TABS.length) % CAB_TABS.length;
      switchCabTab(CAB_TABS[i], { focus: true, scroll: false });
    });
  });

  // Горячие клавиши 1–5
  document.addEventListener('keydown', e => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable)) return;
    const n = parseInt(e.key, 10);
    if (n >= 1 && n <= CAB_TABS.length) switchCabTab(CAB_TABS[n - 1]);
  });
}

function updateNavBadges(hasSub) {
  document.querySelectorAll('[data-badge="client"]').forEach(el => { el.hidden = hasSub; });
}

function fmtDate(iso) {
  const d = new Date(iso);
  return isNaN(d) ? '' : d.toLocaleDateString(currentLang === 'uk' ? 'uk-UA' : currentLang === 'en' ? 'en-GB' : currentLang, {
    day: '2-digit', month: 'short', year: 'numeric'
  });
}

let purchases = [], filteredPurchases = [];

function setupHistory() {
  const filters = document.querySelectorAll('.history-tools input,.history-tools select');
  filters.forEach(el => el.addEventListener('input',renderHistory));
  document.getElementById('clearFilters').onclick = () => {
    filters.forEach(el => el.value = '');
    renderHistory();
  };
  document.getElementById('exportPurchases').onclick = () => {
    const rows = filteredPurchases.map(p => ({
      title:p.title, purchased_at:p.purchased_at, expires_at:p.expires_at, status:purchaseStatus(p)
    }));
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([JSON.stringify(rows,null,2)],{type:'application/json'}));
    link.download = 'snowclient-purchases.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href),10000);
  };
}

function purchaseStatus(p) {
  if (p.waiting) return 'waiting';
  return Date.parse(p.expires_at) < Date.now() ? 'expired' : 'active';
}

async function loadPurchases() {
  const ul = document.getElementById('cabPurchases');
  if (!ul) return;
  try {
    const r = await api('/api/users/products');
    const list = r.data || [];
    if (currentUser?.has_subscription) {
      const subs = list.filter(p => p.source !== 'preorder' && p.product_id !== 5);
      const lifetime = ['admin','beta_tester','moderator'].includes(currentUser.role) || subs.some(p => !p.expires_at);
      const end = subs.map(p => p.expires_at).filter(Boolean).sort().pop();
      document.getElementById('dashSub').textContent = lifetime ? 'Навсегда' : 'Активна';
      document.getElementById('dashExpiry').textContent = lifetime ? tt('cabForever') : end ? 'До ' + fmtDate(end) : '';
    }
    purchases = list;
    renderHistory();
  } catch (e) {
    if (e.status === 401) return handleExpired();
    document.getElementById('blankState').hidden = true;
    document.getElementById('exportPurchases').disabled = true;
    ul.innerHTML = `<li class="cab-empty">${esc(e.message)}</li>`;
  }
}

function renderHistory() {
    const ul = document.getElementById('cabPurchases');
    const term = document.getElementById('purchaseSearch').value.trim().toLowerCase();
    const days = Number(document.getElementById('purchasePeriod').value);
    const status = document.getElementById('purchaseStatus').value;
    const list = purchases.filter(p =>
      (!term || String(p.title || '#'+p.product_id).toLowerCase().includes(term)) &&
      (!days || Date.parse(p.purchased_at) >= Date.now()-days*86400000) &&
      (!status || purchaseStatus(p) === status)
    );
    filteredPurchases = list;
    document.getElementById('exportPurchases').disabled = !list.length;
    const blank = document.getElementById('blankState');
    blank.hidden = list.length > 0;
    if (!list.length) {
      ul.replaceChildren();
      const filtered = purchases.length > 0;
      blank.querySelector('h2').textContent = filtered ? 'Ничего не найдено' : 'Покупок пока нет';
      blank.querySelector('p').textContent = filtered ? 'Измени запрос или сбрось фильтры.' : 'Выбери версию SnowClient или активируй ключ, чтобы начать игру.';
      blank.querySelector('a').hidden = filtered;
      document.getElementById('clearFilters').hidden = !filtered;
      return;
    }
    const now = Date.now();
    ul.innerHTML = list.map((p, i) => {
      const expMs = p.expires_at ? Date.parse(p.expires_at) : NaN;
      const isExpired = !isNaN(expMs) && expMs < now;
      const badgeText = p.waiting ? "Ожидает релиза" : p.expires_at
        ? (isExpired ? `${tt('cabExpired')} (${fmtDate(p.expires_at)})` : `${tt('cabUntil')}${fmtDate(p.expires_at)}`)
        : tt('cabForever');

      return `
        <li class="cab-purchase" style="--st:${Math.min(i, 8) * 50}ms">
          <div class="cab-purchase-info">
            <div class="cab-purchase-title">${esc(p.title || ('#' + p.product_id))}</div>
            <div class="cab-purchase-meta">${PaymentBrands.history(p)}<span>${esc(fmtDate(p.purchased_at))}</span></div>
          </div>
          <span class="cab-purchase-badge ${isExpired ? 'expired' : ''}">${esc(badgeText)}</span>
          ${p.source === 'preorder' && p.active ? '<button class="btn btn-primary" type="button" id="download264">Скачать 26.4</button>' : ''}
        </li>`;
    }).join('');
    const download = ul.querySelector('#download264');
    if (download) download.onclick = async () => {
      download.disabled = true;
      try {
        const response = await fetch('/api/loader/download-264', {headers:{Authorization:'Bearer '+getToken()}});
        if (!response.ok) throw new Error((await response.json()).message);
        const link = document.createElement('a');
        link.href = URL.createObjectURL(await response.blob());
        link.download = 'SnowClient-26.4.exe';
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      } catch (e) { showToast(e.message, 'error'); }
      finally { download.disabled = false; }
    };
}

async function downloadClient() {
  const btn = document.getElementById('btnDownloadClient');
  if (!btn || btn.classList.contains('loading')) return;
  btn.classList.add('loading');

  try {
    const res = await api('/api/loader/download');
    if (res.url) {
      window.open(res.url, '_blank', 'noopener');
      showToast(tt('clientStarted'), 'success');
      return;
    }

    const binRes = await fetch('/api/loader/download', {
      headers: {
        'Authorization': 'Bearer ' + getToken(),
        'Accept': 'application/octet-stream'
      }
    });
    if (binRes.status === 401) {
      handleExpired();
      return;
    }
    if (!binRes.ok) {
      let msg = 'Ошибка загрузки';
      try { msg = (await binRes.json()).message || msg; } catch {}
      throw new Error(msg);
    }

    const blob = await binRes.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = res.filename || 'SnowClient.exe';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    showToast(tt('clientStarted'), 'success');
  } catch (err) {
    if (err.status === 401) return handleExpired();
    showToast(err.message, 'error');
  } finally {
    btn.classList.remove('loading');
  }
}

async function activateKey(e) {
  e.preventDefault();
  const input = document.getElementById('cabKeyInput');
  const btn = document.getElementById('cabKeyBtn');
  const key = input.value.trim();
  if (!key) return showToast(tt('cabKeyEmpty'), 'error');
  if (btn.classList.contains('loading')) return;

  btn.classList.add('loading');
  try {
    const r = await api('/api/keys/activate', { method: 'POST', body: { key } });
    const title = r.product?.title || r.data?.product?.title || '';
    input.value = '';
    showToast(tt('cabKeyOk') + title, 'success');
    cabConfetti();

    const me = await api('/api/auth/me');
    currentUser = me.data || me.user || currentUser;
    renderProfile();
    await loadPurchases();
  } catch (err) {
    if (err.status === 401) return handleExpired();
    showToast(err.message, 'error');
  } finally {
    btn.classList.remove('loading');
  }
}

const AVATAR_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
const AVATAR_MAX = 2 * 1024 * 1024;

function pickAvatar() {
  document.getElementById('avatarFile')?.click();
}

function setAvatarBusy(on) {
  document.getElementById('avatarUploadBtn')?.classList.toggle('loading', on);
  document.getElementById('cabAvatarBtn')?.classList.toggle('busy', on);
}

async function uploadAvatar(file) {
  if (!AVATAR_TYPES.includes(file.type) || file.size > AVATAR_MAX) {
    return showToast(tt('cabAvatarBad'), 'error');
  }
  setAvatarBusy(true);
  try {
    const fd = new FormData();
    fd.append('avatar', file);
    const res = await fetch('/api/profile/me/avatar', {
      method: 'POST',
      headers: { 'Authorization': 'Bearer ' + getToken() },
      body: fd
    });
    let data = {};
    try { data = await res.json(); } catch {}
    if (!res.ok) {
      const err = new Error(data.message || ('HTTP ' + res.status));
      err.status = res.status;
      throw err;
    }
    currentUser = data.user || (data.data && data.data.user) || currentUser;
    renderProfile();
    showToast(tt('cabAvatarSaved'), 'success');
  } catch (err) {
    if (err.status === 401) return handleExpired();
    showToast(err.message, 'error');
  } finally {
    setAvatarBusy(false);
  }
}

async function removeAvatar() {
  setAvatarBusy(true);
  try {
    const r = await api('/api/profile/me/avatar', { method: 'DELETE' });
    currentUser = r.user || (r.data && r.data.user) || currentUser;
    renderProfile();
    showToast(tt('cabAvatarRemoved'), 'success');
  } catch (err) {
    if (err.status === 401) return handleExpired();
    showToast(err.message, 'error');
  } finally {
    setAvatarBusy(false);
  }
}

let cabPassChallenge = null, cabPassUntil = 0, cabPassTimer = null;

async function sendCabPassCode() {
  const sendBtn = document.getElementById('setPassSendBtn');
  if (!sendBtn || sendBtn.disabled || Date.now() < cabPassUntil) return;
  sendBtn.disabled = true;
  try {
    const r = await api('/api/auth/password/send-code', { method: 'POST', timeout: 15000 });
    cabPassChallenge = r.challenge;
    cabPassUntil = Date.now() + (r.resendAfter || 60) * 1000;
    const wrap = document.getElementById('setPassCodeWrap');
    const hint = document.getElementById('setPassHint');
    if (wrap) { wrap.hidden = false; wrap.style.display = 'flex'; }
    if (hint) hint.textContent = 'Отправили код на ' + (r.email || 'вашу почту') + '. Код действует 10 минут.';
    const codeInput = document.getElementById('setPassCode');
    if (codeInput) codeInput.focus();
    clearInterval(cabPassTimer);
    const tick = () => {
      const left = Math.max(0, Math.ceil((cabPassUntil - Date.now()) / 1000));
      sendBtn.disabled = left > 0;
      const sp = sendBtn.querySelector('span');
      if (sp) sp.textContent = left ? 'Повторная отправка через ' + left + ' с' : 'Отправить код ещё раз';
      if (!left) clearInterval(cabPassTimer);
    };
    cabPassTimer = setInterval(tick, 1000);
    tick();
    showToast('Код отправлен на почту', 'success');
  } catch (err) {
    sendBtn.disabled = false;
    if (err.status === 401) return handleExpired();
    showToast(err.message, 'error');
  }
}

async function changePassword(e) {
  e.preventDefault();
  const btn = document.getElementById('changePassBtn');
  const curInput = document.getElementById('setCurPass');
  const newInput = document.getElementById('setNewPass');
  const codeInput = document.getElementById('setPassCode');
  const cur = curInput.value;
  const nw = newInput.value;
  const code = codeInput ? codeInput.value.trim() : '';

  if (!cur || !nw || (btn && btn.classList.contains('loading'))) return;
  if (nw.length < 8) {
    showToast(tt('authShort'), 'error');
    return;
  }
  if (!cabPassChallenge || !/^[0-9]{6}$/.test(code)) {
    showToast('Сначала запросите и введите 6-значный код из письма', 'error');
    return;
  }

  if (btn) btn.classList.add('loading');
  try {
    await api('/api/auth/password', { method: 'PUT', body: { currentPassword: cur, newPassword: nw, challenge: cabPassChallenge, code } });
    curInput.value = '';
    newInput.value = '';
    if (codeInput) codeInput.value = '';
    cabPassChallenge = null;
    cabPassUntil = 0;
    clearInterval(cabPassTimer);
    const wrap = document.getElementById('setPassCodeWrap');
    if (wrap) { wrap.hidden = true; wrap.style.display = ''; }
    const sendBtn = document.getElementById('setPassSendBtn');
    if (sendBtn) {
      sendBtn.disabled = false;
      const sp = sendBtn.querySelector('span');
      if (sp) sp.textContent = 'Получить код на почту';
    }
    showToast(tt('cabPassChanged'), 'success');
  } catch (err) {
    if (err.status === 401) return handleExpired();
    showToast(err.message, 'error');
  } finally {
    if (btn) btn.classList.remove('loading');
  }
}

function fallbackCopy(text, onSuccess) {
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    if (document.execCommand('copy')) onSuccess();
    ta.remove();
  } catch {}
}

async function logout() {
  try { await api('/api/auth/logout', { method: 'POST', body: {} }); } catch {}
  setToken(null);
  location.replace('/');
}

/* ── Языки ── */
function buildLangDropdown() {
  const dropdown = document.getElementById('langDropdown');
  if (!dropdown) return;
  dropdown.innerHTML = CONFIG.languages.map(l => `
    <div class="lang-option ${l.code === currentLang ? 'active' : ''}" onclick="setLanguage('${l.code}')">
      <svg class="line-icon lang-check" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#check"/></svg>
      <span>${l.full}</span>
      <span class="lang-code-badge">${l.label}</span>
    </div>
  `).join('');
}

function toggleLangDropdown() {
  document.getElementById('langBtn')?.classList.toggle('open');
  document.getElementById('langDropdown')?.classList.toggle('open');
}

function closeLangDropdown() {
  document.getElementById('langBtn')?.classList.remove('open');
  document.getElementById('langDropdown')?.classList.remove('open');
}

function setLanguage(lang) {
  currentLang = lang;
  try { localStorage.setItem('snow_lang', lang); } catch {}
  const found = CONFIG.languages.find(l => l.code === lang);
  document.getElementById('langLabel').textContent = found?.label ?? lang.toUpperCase();
  

  document.querySelectorAll('.lang-option').forEach((el, i) => {
    el.classList.toggle('active', CONFIG.languages[i]?.code === lang);
  });

  document.querySelectorAll('[data-i18n]').forEach(el => {
    const key = el.getAttribute('data-i18n');
    const val = tt(key);
    if (val && val !== key) el.textContent = val;
  });

  document.querySelectorAll('[data-i18n-title]').forEach(el => {
    el.title = tt(el.getAttribute('data-i18n-title'));
  });
  updateCrumb();

  const keyInput = document.getElementById('cabKeyInput');
  if (keyInput) keyInput.placeholder = tt('cabKeyPh');

  document.documentElement.lang = lang;
  closeLangDropdown();
  if (currentUser) {
    renderProfile();
    loadPurchases();
  }
}

let toastTimer = null;
function showToast(msg, type = 'success') {
  const toast = document.getElementById('toast');
  const toastMsg = document.getElementById('toastMsg');
  if (!toast || !toastMsg) return;
  toastMsg.textContent = msg;
  toast.className = `toast ${type} show`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 3500);
}

function watchPayment(orderId) {
  if (!orderId) return;
  try { localStorage.setItem('snw_order', orderId); } catch {}
  let tries = 0;
  const t = setInterval(async () => {
    if (++tries > 180) { clearInterval(t); return; }          // ~12 минут
    try {
      const r = await api('/api/payments/' + orderId);
      if (r.paid) {
        clearInterval(t);
        try { localStorage.removeItem('snw_order'); } catch {}
        showToast(orderId.startsWith('BAL-') ? 'Оплата получена' : (r.preorder ? 'Предзаказ 26.4 оплачен' : 'Оплата получена! Подписка активирована'), 'success');
        setTimeout(() => location.reload(), 1200);
      } else if (r.status === 'expired') {
        clearInterval(t);
        try { localStorage.removeItem('snw_order'); } catch {}
        showToast('Счёт истёк', 'error');
      }
    } catch {}
  }, 4000);
}


document.addEventListener('DOMContentLoaded', () => {
  try { const o = localStorage.getItem('snw_order'); if (o) watchPayment(o); } catch {}
});


/* ── Фишка: конфетти при активации ключа + подсветка рамки за курсором ── */
function cabConfetti() {
  const cv = document.getElementById('cabConfetti');
  if (!cv || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const ctx = cv.getContext('2d'), dpr = window.devicePixelRatio || 1;
  const w = innerWidth, h = innerHeight;
  cv.width = w * dpr; cv.height = h * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const colors = ['#ffffff', '#e4e4e7', '#a1a1aa', '#4e89b8', '#7fb2dc'];
  const ox = w / 2, oy = h * 0.4;
  const parts = Array.from({ length: 110 }, () => {
    const a = Math.random() * Math.PI * 2, sp = 3 + Math.random() * 8;
    return { x: ox, y: oy, vx: Math.cos(a) * sp, vy: Math.sin(a) * sp - 3, w: 4 + Math.random() * 5, h: 2.5 + Math.random() * 3,
      r: Math.random() * 6.28, vr: (Math.random() - .5) * .3, t: Math.random() * 3, vt: .08 + Math.random() * .14,
      c: colors[(Math.random() * colors.length) | 0], a: 1 };
  });
  const t0 = performance.now();
  (function frame(now) {
    ctx.clearRect(0, 0, w, h);
    let alive = false;
    for (const p of parts) {
      p.vx *= .97; p.vy = p.vy * .97 + .17; p.x += p.vx; p.y += p.vy; p.r += p.vr; p.t += p.vt;
      if (now - t0 > 900) p.a = Math.max(0, p.a - .02);
      if (p.a <= 0 || p.y > h + 20) continue;
      alive = true;
      ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(p.r); ctx.scale(1, Math.cos(p.t));
      ctx.globalAlpha = p.a; ctx.fillStyle = p.c; ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h); ctx.restore();
    }
    alive ? requestAnimationFrame(frame) : ctx.clearRect(0, 0, w, h);
  })(t0);
}

function setupCreators() {
  const panel = document.getElementById('panel-media');
  const form = document.getElementById('creatorForm');
  const channel = form.elements.channel;
  const output = form.querySelector('output');
  const submit = form.querySelector('[type=submit]');
  const fields = {YouTube:'', TikTok:''};
  let platform = 'YouTube';
  const controls = panel.querySelectorAll('[data-platform]');
  controls.forEach(btn => btn.onclick = () => {
    fields[platform] = channel.value;
    platform = btn.dataset.platform;
    controls.forEach(item => item.setAttribute('aria-pressed',item.dataset.platform === platform));
    channel.placeholder = platform === 'YouTube' ? 'youtube.com/@channel' : 'tiktok.com/@channel';
    channel.value = fields[platform];
    output.textContent = '';
  });
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const body = {platform, channel:channel.value.trim(), contact:form.elements.contact.value.trim()};
    output.textContent = 'Отправляем заявку…';
    const inputs = panel.querySelectorAll('button,input');
    inputs.forEach(el => el.disabled = true);
    try {
      const result = await api('/api/partnerships',{method:'POST',body});
      output.textContent = result.message;
      fields[platform] = '';
      form.reset();
    } catch (e) {
      output.textContent = e.message;
    } finally { inputs.forEach(el => el.disabled = false); }
  };
}
