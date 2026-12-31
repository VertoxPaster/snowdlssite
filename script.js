/* ============================================================
   SNOWCLIENT — MAIN SCRIPT  v6.1  (clean dark · auth · motion)
   ============================================================ */

'use strict';

let currentLang = SnowI18n.read();
const REDUCED = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const TOUCH   = window.matchMedia('(hover: none)').matches;

/* ════════════════════════════════════════
   INIT    
════════════════════════════════════════ */
document.addEventListener('DOMContentLoaded', () => {
  applyColors();
  splitTitle();
  buildLangDropdown();
  setLanguage(currentLang);
  populateContact();
  setupNavScroll();
  setupScrollMotion();
  setupReveal();
  setupCursorGlow();
  setupSmoothLinks();
  setupSpotlight();
  setupTilt();
  setupMagnetic();
  setupCardTilt();
  loadSession();
  loadPublicStats();
  if (location.pathname === '/login' || location.pathname === '/register') {
    history.replaceState(null, '', '/' + location.search + '#' + location.pathname.slice(1));
  }
  handleAuthQuery();
  handleAuthHash();
  try { const o = localStorage.getItem('snw_order'); if (o) watchPayment(o); } catch {}

  if (CONFIG.video.url) embedVideo(CONFIG.video.url);

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') closeAllModals();
  });
});

async function loadPublicStats() {
  const el = document.getElementById('zLaunches');
  const el2 = document.getElementById('zUsers');
  if (!el && !el2) return;
  try {
    const r = await fetch('/api/public/stats', { headers: { 'Accept': 'application/json' } });
    const d = (await r.json()).data || {};
    const fmt = n => (Number(n) || 0).toLocaleString('ru-RU');
    if (el)  el.textContent  = fmt(d.launches);
    if (el2) el2.textContent = fmt(d.users);
  } catch {}
}

function handleAuthQuery() {
  try {
    const params = new URLSearchParams(location.search);
    const mode = params.get('auth');
    if (mode === 'login' || mode === 'register') {
      if (params.get('next') === 'cabinet') {
        sessionStorage.setItem('auth_next', '/cabinet');
      }
      openAuth(mode);
      params.delete('auth');
      params.delete('next');
      const clean = params.toString();
      history.replaceState(null, '', location.pathname + (clean ? '?' + clean : '') + location.hash);
    }
  } catch {}
}

/* ════════════════════════════════════════
   COLORS → CSS Variables
════════════════════════════════════════ */
function applyColors() {
  if (window.THEME_CONFIG && window.THEME_CONFIG.isSpringTheme) return;
  const c = CONFIG.colors;
  const s = document.documentElement.style;
  s.setProperty('--primary',       c.primary);
  s.setProperty('--primary-light', c.primaryLight);
  s.setProperty('--primary-dark',  c.primaryDark);
  s.setProperty('--secondary',     c.secondary);
  if (c.accent) s.setProperty('--accent', c.accent);
  s.setProperty('--bg',            c.bg);
  s.setProperty('--bg-card',       c.bgCard);
  s.setProperty('--bg-card-hover', c.bgCardHover);
  s.setProperty('--text',          c.text);
  s.setProperty('--text-muted',    c.textMuted);
  s.setProperty('--border',        c.border);
  s.setProperty('--success',       c.success);
  s.setProperty('--glow',          c.glow);
}

/* ════════════════════════════════════════
   HERO TITLE — разбивка на буквы
════════════════════════════════════════ */
function splitTitle() {
  let idx = 0;
  document.querySelectorAll('[data-split]').forEach(el => {
    const text = el.getAttribute('data-split');
    el.setAttribute('aria-hidden', 'true');
    el.innerHTML = [...text].map(ch =>
      `<span class="char" style="--i:${idx++}">${ch}</span>`
    ).join('');
  });
}

/* ════════════════════════════════════════
   CURSOR GLOW
════════════════════════════════════════ */
function setupCursorGlow() {
  const glow = document.getElementById('cursorGlow');
  if (!glow || TOUCH || REDUCED) {
    if (glow) glow.style.display = 'none';
    return;
  }

  let mx = -9999, my = -9999;
  let cx = -9999, cy = -9999;

  document.addEventListener('mousemove', e => { mx = e.clientX; my = e.clientY; });

  (function tick() {
    cx += (mx - cx) * 0.08;
    cy += (my - cy) * 0.08;
    glow.style.left = cx + 'px';
    glow.style.top  = cy + 'px';
    requestAnimationFrame(tick);
  })();
}

/* ════════════════════════════════════════
   SPOTLIGHT — подсветка карточек за курсором
════════════════════════════════════════ */
function setupSpotlight() {
  if (TOUCH) return;
  document.addEventListener('mousemove', e => {
    const card = e.target.closest?.('.spot');
    if (!card) return;
    const r = card.getBoundingClientRect();
    card.style.setProperty('--mx', (e.clientX - r.left) + 'px');
    card.style.setProperty('--my', (e.clientY - r.top)  + 'px');
  }, { passive: true });
}

/* ════════════════════════════════════════
   TILT — 3D-наклон видео за курсором
════════════════════════════════════════ */
function setupTilt() {
  if (TOUCH || REDUCED) return;
  document.querySelectorAll('.tilt').forEach(el => {
    const host = el.closest('.hero-right') || el;
    host.addEventListener('mousemove', e => {
      const r = el.getBoundingClientRect();
      const px = (e.clientX - r.left) / r.width  - 0.5;
      const py = (e.clientY - r.top)  / r.height - 0.5;
      el.style.transform =
        `rotateX(${(-py * 9).toFixed(2)}deg) rotateY(${(px * 11).toFixed(2)}deg) scale(1.02)`;
    });
    host.addEventListener('mouseleave', () => {
      el.style.transform = '';
    });
  });
}

/* ════════════════════════════════════════
   MAGNETIC BUTTONS
════════════════════════════════════════ */
function setupMagnetic() {
  if (TOUCH || REDUCED) return;
  document.querySelectorAll('.magnetic').forEach(btn => {
    btn.addEventListener('mousemove', e => {
      const r = btn.getBoundingClientRect();
      const x = (e.clientX - (r.left + r.width / 2))  * 0.25;
      const y = (e.clientY - (r.top  + r.height / 2)) * 0.35;
      btn.style.transform = `translate(${x}px, ${y}px)`;
    });
    btn.addEventListener('mouseleave', () => { btn.style.transform = ''; });
  });
}

/* ════════════════════════════════════════
   NAVBAR + SCROLL PROGRESS
════════════════════════════════════════ */
function setupNavScroll() {
  const nav = document.getElementById('navbar');
  const bar = document.getElementById('scrollProgress');
  let ticking = false;

  const update = () => {
    nav.classList.toggle('scrolled', window.scrollY > 36);
    if (bar) {
      const max = document.documentElement.scrollHeight - window.innerHeight;
      bar.style.transform = `scaleX(${max > 0 ? Math.min(window.scrollY / max, 1) : 0})`;
    }
    ticking = false;
  };
  window.addEventListener('scroll', () => {
    if (!ticking) { requestAnimationFrame(update); ticking = true; }
  }, { passive: true });
  update();
}

/* ════════════════════════════════════════
   SMOOTH SCROLL LINKS
════════════════════════════════════════ */
function setupSmoothLinks() {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  let frame = 0, targetY = 0, lastTime = 0;
  function cancel() {
    cancelAnimationFrame(frame);
    frame = 0;
  }
  function advance(now) {
    if (reduced.matches || document.body.classList.contains('auth-open')) return cancel();
    const dt = Math.min(60, Math.max(1, now - lastTime));
    lastTime = now;
    const distance = targetY - scrollY;
    const done = Math.abs(distance) < 1;
    const step = Math.sign(distance) * Math.max(1, Math.abs(distance) * (1 - Math.exp(-dt / 85)));
    window.scrollTo({top: done ? targetY : scrollY + step, behavior:'instant'});
    if (done || Math.abs(targetY - scrollY) >= Math.abs(distance)) return cancel();
    frame = requestAnimationFrame(advance);
  }
  // Leave native touch, precision trackpads, zoom, dialogs and nested scrollers alone.
  window.addEventListener('wheel', e => {
    if (e.defaultPrevented || !e.cancelable || e.ctrlKey || e.metaKey || e.shiftKey ||
        reduced.matches || e.deltaX || !e.deltaY || (!e.deltaMode && Math.abs(e.deltaY)<45) ||
        e.target.closest('input,textarea,select,dialog,.modal-overlay,.lang-dropdown,.mobile-menu') ||
        document.body.classList.contains('auth-open')) return cancel();
    for (let n=e.target; n && n!==document.body && n!==document.documentElement; n=n.parentElement) {
      if (n.scrollHeight > n.clientHeight && /auto|scroll/.test(getComputedStyle(n).overflowY)) return cancel();
    }
    const maxY = document.documentElement.scrollHeight - innerHeight;
    if (maxY <= 0) return;
    const delta = e.deltaY * (e.deltaMode === 1 ? 18 : e.deltaMode === 2 ? innerHeight : 1);
    if (!frame || (targetY-scrollY)*delta < 0) targetY = scrollY;
    targetY = Math.round(Math.max(0, Math.min(maxY, targetY + delta)));
    e.preventDefault();
    if (!frame) {
      lastTime=performance.now();
      frame=requestAnimationFrame(advance);
    }
  }, {passive:false});
  for (const event of ['pointerdown','touchstart','keydown','hashchange','resize']) {
    window.addEventListener(event,cancel,{passive:true});
  }

  document.querySelectorAll('a[href^="#"]').forEach(a => {
    a.addEventListener('click', e => {
      const href = a.getAttribute('href');
      if (!href.startsWith('#') || href === '#') return;
      const target = document.querySelector(href);
      if (target) {
        e.preventDefault();
        cancel();
        target.scrollIntoView({ behavior: reduced.matches ? 'instant' : 'smooth', block: 'start' });
      }
    });
  });
}

/* ════════════════════════════════════════
   REVEAL ON SCROLL
════════════════════════════════════════ */
let revealObs = null;

function setupReveal() {
  revealObs = new IntersectionObserver(entries => {
    // каскад: элементы, появившиеся одним пакетом, выезжают по очереди
    const vis = entries
      .filter(e => e.isIntersecting)
      .sort((x, y) => (x.boundingClientRect.top - y.boundingClientRect.top) || (x.boundingClientRect.left - y.boundingClientRect.left));

    vis.forEach((entry, i) => {
      const el = entry.target;
      const delay = REDUCED ? 0 : Math.min(i, 8) * 90;
      el.style.setProperty('--st', delay + 'ms');
      el.classList.add('visible');
      revealObs.unobserve(el);

      // после окончания появления убираем задержку, чтобы hover был быстрым
      setTimeout(() => el.classList.add('settled'), 1300 + delay);

      // анимация счётчика цены
      el.querySelectorAll('[data-count]').forEach(countUp);
    });
  }, { threshold: 0.07, rootMargin: '0px 0px -20px 0px' });

  observeRevealElements();
}

function observeRevealElements() {
  document.querySelectorAll('.reveal:not(.visible)').forEach(el => revealObs?.observe(el));
}

function countUp(el) {
  const target = parseFloat(el.getAttribute('data-count'));
  if (isNaN(target)) return;
  const isInt = Number.isInteger(target);
  if (REDUCED) { el.textContent = isInt ? String(target) : target.toFixed(2); return; }

  const dur = 1200;
  const t0 = performance.now();
  (function step(now) {
    const p = Math.min((now - t0) / dur, 1);
    const eased = 1 - Math.pow(1 - p, 4);
    const val = target * eased;
    el.textContent = isInt ? Math.round(val) : val.toFixed(2);
    if (p < 1) requestAnimationFrame(step);
  })(t0);
}

/* ════════════════════════════════════════
   LANGUAGE SYSTEM
════════════════════════════════════════ */
function buildLangDropdown() {
  const dropdown = document.getElementById('langDropdown');
  dropdown.innerHTML = CONFIG.languages.map(l => `
    <div class="lang-option ${l.code === currentLang ? 'active' : ''}" onclick="setLanguage('${l.code}')">
      <svg class="line-icon lang-check" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#check"/></svg>
      <span>${l.full}</span>
      <span class="lang-code-badge">${l.label}</span>
    </div>
  `).join('');
}

function toggleLangDropdown() {
  document.getElementById('langBtn').classList.toggle('open');
  document.getElementById('langDropdown').classList.toggle('open');
}

document.addEventListener('click', e => {
  const sel = document.getElementById('langSelector');
  if (sel && !sel.contains(e.target)) closeLangDropdown();
});

function closeLangDropdown() {
  document.getElementById('langBtn')?.classList.remove('open');
  document.getElementById('langDropdown')?.classList.remove('open');
}

function setLanguage(lang) {
  lang = SnowI18n.normalize(lang);
  currentLang = lang;
  try { localStorage.setItem('snow_lang', lang); } catch {}

  const t     = CONFIG.i18n[lang];
  const nav   = CONFIG.nav.links[lang];
  const found = CONFIG.languages.find(l => l.code === lang);

  document.getElementById('langLabel').textContent = found?.label ?? lang.toUpperCase();
  

  document.querySelectorAll('.lang-option').forEach((el, i) => {
    el.classList.toggle('active', CONFIG.languages[i]?.code === lang);
  });

  document.querySelectorAll('[data-i18n]').forEach(el => {
    const key = el.getAttribute('data-i18n');
    if (/^nav\d+$/.test(key)) {
      const idx = parseInt(key.slice(3));
      if (nav[idx] !== undefined) el.textContent = nav[idx];
    } else if (t[key] !== undefined) {
      el.textContent = t[key];
    }
  });

  document.querySelectorAll('[data-mob-i18n]').forEach(el => {
    const key = el.getAttribute('data-mob-i18n');
    if (/^nav\d+$/.test(key)) {
      const idx = parseInt(key.slice(3));
      if (nav[idx] !== undefined) el.textContent = nav[idx];
    }
  });

  const taglineEl = document.getElementById('heroTagline');
  const quoteEl   = document.getElementById('heroQuote');
  const hintEl    = document.getElementById('heroVideoHint');
  if (taglineEl) taglineEl.textContent = CONFIG.clientTagline[lang] ?? CONFIG.clientTagline.ru;
  if (quoteEl)   quoteEl.textContent   = CONFIG.heroQuote[lang]     ?? CONFIG.heroQuote.ru;
  if (hintEl)    hintEl.textContent    = CONFIG.video.placeholder[lang] ?? CONFIG.video.placeholder.ru;

  const heroBtnBuy = document.getElementById('heroBtnBuy');
  if (heroBtnBuy) heroBtnBuy.innerHTML = `
    <svg class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#bag"/></svg>
    ${t.buyNowHero}
  `;
  applyHeroShowcaseTexts(lang);
  const heroBtnLearn = document.getElementById('heroBtnLearn');
  if (heroBtnLearn) heroBtnLearn.textContent = t.learnMore;

  const footerTagline = document.getElementById('footerTagline');
  const footerCopy    = document.getElementById('footerCopy');
  if (footerTagline) footerTagline.textContent = CONFIG.clientTagline[lang] ?? CONFIG.clientTagline.ru;
  if (footerCopy)    footerCopy.textContent    = t.footerCopy;

  const vpt = document.getElementById('videoPlaceholderText');
  if (vpt) vpt.textContent = CONFIG.video.placeholder[lang] ?? CONFIG.video.placeholder.ru;

  document.documentElement.lang = lang;
  SnowI18n.apply(lang);

  closeLangDropdown();

  buildFeatures();
  buildPricing();
  updateAuthTexts();
  renderAuthUI();
  if (isModalOpen('cabinet')) renderCabinet();
}

/* ════════════════════════════════════════
   FEATURES
════════════════════════════════════════ */
const FEATURE_ICONS = [
  `<svg class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#home"/></svg>`,
  `<svg class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#edit"/></svg>`,
  `<svg class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#activity"/></svg>`,
  `<svg class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#refresh"/></svg>`,
  `<svg class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#chat"/></svg>`,
  `<svg class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#privacy"/></svg>`
];

function buildFeatures() {
  const grid  = document.getElementById('featuresGrid');
  if (!grid) return; // сетки карточек больше нет — секция «Интерфейс» статична
  const items = CONFIG.features[currentLang] ?? CONFIG.features.ru;

  grid.innerHTML = items.map((f, i) => `
    <div class="feature-card spot reveal reveal-d${(i % 6) + 1}">
      <span class="feature-num">${String(i + 1).padStart(2, '0')}</span>
      <div class="feature-icon-wrap">
        ${FEATURE_ICONS[i] ?? FEATURE_ICONS[0]}
      </div>
      <div class="feature-title">${f.title}</div>
      <div class="feature-desc">${f.desc}</div>
    </div>
  `).join('');

  observeRevealElements();
}

/* ════════════════════════════════════════
   PRICING
════════════════════════════════════════ */
function buildPricing() {
  const from = document.getElementById('snow-from');
  if (from) from.textContent = 'от ' + Math.min(...CONFIG.pricing.plans.map(p => p.price)) + ' ' + CONFIG.pricing.currency;
  window.dispatchEvent(new Event('pricingchange'));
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

/* ════════════════════════════════════════
   VIDEO EMBED (только через config.js)
════════════════════════════════════════ */
function embedVideo(url) {
  const videoId = extractYouTubeId(url);
  if (!videoId) return;

  const src = `https://www.youtube.com/embed/${videoId}?rel=0&modestbranding=1&color=white`;
  const iframe = `<iframe
    src="${src}"
    allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
    allowfullscreen
    loading="lazy"
    title="SnowClient — Gameplay"
  ></iframe>`;

  const heroFrame    = document.getElementById('heroVideoFrame');
  const sectionEmbed = document.getElementById('videoContainer');
  if (heroFrame)    heroFrame.innerHTML    = iframe;
  if (sectionEmbed) sectionEmbed.innerHTML = iframe;
}

function extractYouTubeId(url) {
  if (!url) return null;
  const patterns = [
    /[?&]v=([a-zA-Z0-9_-]{11})/,
    /youtu\.be\/([a-zA-Z0-9_-]{11})/,
    /embed\/([a-zA-Z0-9_-]{11})/,
    /shorts\/([a-zA-Z0-9_-]{11})/,
    /^([a-zA-Z0-9_-]{11})$/
  ];
  for (const re of patterns) {
    const m = url.match(re);
    if (m) return m[1];
  }
  return null;
}

/* ════════════════════════════════════════
   CONTACTS
════════════════════════════════════════ */
function populateContact() {
  const { email, hours, discord, telegram } = CONFIG.contact;

  const emailCard = document.getElementById('supportEmailCard');
  if (emailCard) emailCard.href = `mailto:${email}`;

  const emailVal = document.getElementById('supportEmailVal');
  if (emailVal) emailVal.textContent = email;

  const hoursVal = document.getElementById('supportHoursVal');
  if (hoursVal) hoursVal.textContent = hours;

  const discordCard = document.getElementById('supportDiscordCard');
  if (discordCard) discordCard.href = discord;

  const tgCard = document.getElementById('supportTelegramCard');
  if (tgCard) tgCard.href = telegram;

  const scD = document.getElementById('scDiscord');  if (scD) scD.href = discord;
  const scT = document.getElementById('scTelegram'); if (scT) scT.href = telegram;
  const scY = document.getElementById('scYoutube');
  if (scY && CONFIG.contact.youtube) { scY.href = CONFIG.contact.youtube; scY.style.display = ''; }

  const footerDiscord  = document.getElementById('footerDiscord');
  const footerTelegram = document.getElementById('footerTelegram');
  if (footerDiscord)  footerDiscord.href  = discord;
  if (footerTelegram) footerTelegram.href = telegram;
}

/* ════════════════════════════════════════
   MOBILE MENU
════════════════════════════════════════ */
function toggleMobileMenu() {
  document.getElementById('mobileMenu').classList.toggle('open');
  document.getElementById('hamburger').classList.toggle('open');
}
function closeMobileMenu() {
  document.getElementById('mobileMenu').classList.remove('open');
  document.getElementById('hamburger').classList.remove('open');
}

/* ════════════════════════════════════════
   MODALS
════════════════════════════════════════ */
const MODAL_IDS = {
  auth:    'modalAuth',
  cabinet: 'modalCabinet'
};

function openModal(key) {
  closeAllModals();
  const id = MODAL_IDS[key];
  if (!id) return;
  document.getElementById(id)?.classList.add('open');
  document.body.style.overflow = 'hidden';
  document.body.classList.toggle('auth-open', key === 'auth');
  if (key === 'auth') {
    closeMobileMenu();
    document.getElementById('modalAuth').scrollTop = 0;
    document.querySelectorAll('body > main,body > footer').forEach(el => el.inert = true);
  }
}

function isModalOpen(key) {
  return !!document.getElementById(MODAL_IDS[key])?.classList.contains('open');
}

function closeModal(key) {
  const id = MODAL_IDS[key];
  if (!id) return;
  document.getElementById(id)?.classList.remove('open');
  document.body.style.overflow = '';
  if (key === 'auth') authPageClosed();
}

function authPageClosed() {
  clearInterval(mailTimer);
  mailStep = null;
  authVersion++;
  for (const id of ['mailCode','authPassword','authPassword2']) {
    const field = document.getElementById(id);
    if (field) field.value = '';
  }
  document.body.classList.remove('auth-open');
  document.querySelectorAll('body > main,body > footer').forEach(el => el.inert = false);
  if (/^#(login|register)$/.test(location.hash)) history.replaceState(null, '', location.pathname + location.search);
}

function closeAllModals() {
  Object.values(MODAL_IDS).forEach(id => {
    document.getElementById(id)?.classList.remove('open');
  });
  document.body.style.overflow = '';
  authPageClosed();
}

function closeModalOutside(event, modalId) {
  if (event.target.id !== modalId) return;
  document.getElementById(modalId)?.classList.remove('open');
  document.body.style.overflow = '';
}


/* ════════════════════════════════════════
   CARD TILT — 3D-наклон + магнитное притяжение карточек
════════════════════════════════════════ */
function setupCardTilt() {
  if (TOUCH || REDUCED) return;
  const SEL = '.feature-card, .pricing-card';
  let active = null;

  document.addEventListener('mousemove', e => {
    const card = e.target.closest?.(SEL);
    if (active && active !== card) resetTilt(active);
    if (!card || !card.classList.contains('visible')) return;
    active = card;
    const r = card.getBoundingClientRect();
    const px = (e.clientX - r.left) / r.width  - 0.5;
    const py = (e.clientY - r.top)  / r.height - 0.5;
    card.classList.add('tilting');
    card.style.setProperty('--tilt',
      `perspective(900px) translate3d(${(px * 6).toFixed(1)}px, ${(py * 6 - 6).toFixed(1)}px, 0) rotateX(${(-py * 7).toFixed(2)}deg) rotateY(${(px * 9).toFixed(2)}deg)`);
  }, { passive: true });

  document.addEventListener('mouseleave', () => active && resetTilt(active));

  function resetTilt(el) {
    el.classList.remove('tilting');
    el.style.removeProperty('--tilt');
    if (active === el) active = null;
  }
}

/* ════════════════════════════════════════
   AUTH — интеграция с server.py
════════════════════════════════════════ */
const TOKEN_KEY = CONFIG.auth?.tokenKey || 'vortex_token';

let currentUser = null;
let authTab     = 'login';
let authBusy    = false;
let mailStep = null, mailTimer, authVersion = 0;

const tt  = key => (CONFIG.i18n[currentLang] && CONFIG.i18n[currentLang][key]) ?? CONFIG.i18n.ru[key] ?? key;
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));

function getToken() { try { return localStorage.getItem(TOKEN_KEY); } catch { return null; } }
function setToken(t) { try { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY); } catch {} }

/* Универсальный запрос к API */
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

/* ── Сессия ── */
async function loadSession() {
  const token = getToken();
  if (!token) { renderAuthUI(); return; }
  try {
    const r = await api('/api/auth/me');
    currentUser = r.data || r.user || null;
    renderAuthUI();
  } catch (e) {
    if (e.status === 401) setToken(null);   // токен протух — чистим
    currentUser = null;
    renderAuthUI();
  }
}

function handleExpired() {
  setToken(null); currentUser = null;
  renderAuthUI();
  closeModal('cabinet');
}

/* ── Кнопка в шапке ── */
/* аватар по умолчанию: первая буква ника на чёрном фоне */
function fillAvatar(el, avatar, uname) {
  if (!el) return;
  const letter = (String(uname || '?').trim().charAt(0) || '?').toUpperCase();
  const custom = avatar && /^\/uploads\/local\/[\w.-]+$/.test(String(avatar));
  if (!custom) {
    el.textContent = letter;
    el.classList.add('avatar-initial');
    return;
  }
  el.classList.remove('avatar-initial');
  const img = document.createElement('img');
  img.alt = '';
  img.addEventListener('error', () => {
    img.remove();
    el.textContent = letter;
    el.classList.add('avatar-initial');
  }, { once: true });
  img.src = avatar;
  el.textContent = '';
  el.append(img);
}

function renderAuthUI() {
  window.dispatchEvent(new Event('sessionchange'));
  const btn   = document.getElementById('navAuth');
  const name  = document.getElementById('navAuthName');
  const av    = document.getElementById('navAuthAvatar');
  const mob   = document.getElementById('mobileAuthLabel');
  if (!btn) return;

  if (currentUser) {
    const uname = currentUser.username || currentUser.display_name || '?';
    btn.classList.add('logged');
    btn.title = uname;
    btn.setAttribute('aria-label', uname);
    name.removeAttribute('data-i18n');
    name.textContent = uname;
    fillAvatar(av, currentUser.avatar, uname);
    if (mob) { mob.removeAttribute('data-i18n'); mob.textContent = uname; }
  } else {
    btn.classList.remove('logged');
    btn.removeAttribute('title');
    btn.removeAttribute('aria-label');
    name.setAttribute('data-i18n', 'navLogin');
    name.textContent = tt('navLogin');
    av.innerHTML = '<svg class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#person"/></svg>';
    if (mob) { mob.setAttribute('data-i18n', 'navLogin'); mob.textContent = tt('navLogin'); }
  }
}


/* ════════════════════════════════════════
   HERO-КНОПКИ И СЕКЦИЯ «ИНТЕРФЕЙС» (тексты по языкам)
════════════════════════════════════════ */
const SHOWCASE_TEXTS = {
  ru: { home:'Главная', pricing:'Тарифы', cabinet:'Кабинет', docs:'Документы', rights:'Все права защищены',
        prices:'Посмотреть цены', reg:'Создать аккаунт',
        eyebrow:'Подробнее об интерфейсе', title:'Настройки там, где они нужны.',
        sub:'Листайте модули, меняйте параметры и переключайтесь между режимами отображения в одном меню.',
        updates:'Обновления и превью' },
  en: { home:'Home', pricing:'Pricing', cabinet:'Cabinet', docs:'Documents', rights:'All Rights Reserved',
        prices:'View pricing', reg:'Create account',
        eyebrow:'A closer look at the interface', title:'Settings where you need them.',
        sub:'Browse modules, change settings and switch between display options in one menu.',
        updates:'Updates and previews' },
  uk: { home:'Головна', pricing:'Тарифи', cabinet:'Кабінет', docs:'Документи', rights:'Усі права захищені',
        prices:'Переглянути ціни', reg:'Створити акаунт',
        eyebrow:'Детальніше про інтерфейс', title:'Налаштування там, де вони потрібні.',
        sub:'Гортайте модулі, змінюйте параметри та перемикайтеся між режимами відображення в одному меню.',
        updates:'Оновлення та прев’ю' },
  pl: { home:'Główna', pricing:'Cennik', cabinet:'Panel', docs:'Dokumenty', rights:'Wszelkie prawa zastrzeżone',
        prices:'Zobacz ceny', reg:'Utwórz konto',
        eyebrow:'Bliższe spojrzenie na interfejs', title:'Ustawienia tam, gdzie ich potrzebujesz.',
        sub:'Przeglądaj moduły, zmieniaj ustawienia i przełączaj tryby wyświetlania w jednym menu.',
        updates:'Aktualizacje i podglądy' },
  tr: { home:'Ana sayfa', pricing:'Fiyatlar', cabinet:'Panel', docs:'Belgeler', rights:'Tüm hakları saklıdır',
        prices:'Fiyatları gör', reg:'Hesap oluştur',
        eyebrow:'Arayüze yakından bakış', title:'Ayarlar tam ihtiyacınız olan yerde.',
        sub:'Modüllere göz atın, ayarları değiştirin ve görünüm seçenekleri arasında tek menüden geçiş yapın.',
        updates:'Güncellemeler ve önizlemeler' }
};
function applyHeroShowcaseTexts(lang) {
  const x = SHOWCASE_TEXTS[lang] || SHOWCASE_TEXTS.ru;
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
  set('heroBtnPrices', x.prices);   set('heroBtnRegister', x.reg);
  set('scEyebrow', x.eyebrow);      set('scTitle', x.title);
  set('scSub', x.sub);              set('scUpdates', x.updates);
  set('ftHome', x.home); set('ftPricing', x.pricing); set('ftCabinet', x.cabinet); set('ftDocs', x.docs);
  set('ftRights', x.rights); set('ftCopy', '© ' + new Date().getFullYear() + ' SnowClient');
}
function heroRegister() {
  if (typeof currentUser !== 'undefined' && currentUser) { location.href = '/cabinet'; return; }
  openAuth('register');
}

/* ════════════════════════════════════════
   СТРАНИЦА АВТОРИЗАЦИИ: тексты, Turnstile, навигация
════════════════════════════════════════ */
const AP_TEXTS = {
  ru: { eyebrowLogin:'Вход в SnowClient', eyebrowReg:'Присоединяйтесь к SnowClient',
        titleLogin:'С возвращением.', titleReg:'Создайте аккаунт.',
        user:'Имя пользователя', userPh:'Придумайте никнейм',
        identPh:'Введите никнейм или email', emailPh:'Введите email',
        passPh:'Введите пароль', pass2:'Подтвердите пароль', pass2Ph:'Повторите пароль',
        cont:'Продолжить', toReg:'Нет аккаунта? Зарегистрироваться.', toLogin:'Уже есть аккаунт? Войти.',
        mismatch:'Пароли не совпадают', captchaNeed:'Подтвердите, что вы не робот' },
  en: { eyebrowLogin:'Sign in to SnowClient', eyebrowReg:'Join SnowClient',
        titleLogin:'Welcome back.', titleReg:'Create your account.',
        user:'Username', userPh:'Choose a username',
        identPh:'Enter your username or email', emailPh:'Enter your email',
        passPh:'Enter your password', pass2:'Confirm password', pass2Ph:'Repeat your password',
        cont:'Continue', toReg:'No account? Sign up.', toLogin:'Already have an account? Sign in.',
        mismatch:'Passwords do not match', captchaNeed:'Please verify you are human' },
  uk: { eyebrowLogin:'Вхід у SnowClient', eyebrowReg:'Приєднуйтесь до SnowClient',
        titleLogin:'З поверненням.', titleReg:'Створіть акаунт.',
        user:'Ім’я користувача', userPh:'Придумайте нікнейм',
        identPh:'Введіть нікнейм або email', emailPh:'Введіть email',
        passPh:'Введіть пароль', pass2:'Підтвердіть пароль', pass2Ph:'Повторіть пароль',
        cont:'Продовжити', toReg:'Немає акаунта? Зареєструватися.', toLogin:'Вже є акаунт? Увійти.',
        mismatch:'Паролі не збігаються', captchaNeed:'Підтвердьте, що ви не робот' },
  pl: { eyebrowLogin:'Zaloguj się do SnowClient', eyebrowReg:'Dołącz do SnowClient',
        titleLogin:'Witaj ponownie.', titleReg:'Utwórz konto.',
        user:'Nazwa użytkownika', userPh:'Wybierz nazwę użytkownika',
        identPh:'Podaj nazwę użytkownika lub email', emailPh:'Podaj email',
        passPh:'Podaj hasło', pass2:'Potwierdź hasło', pass2Ph:'Powtórz hasło',
        cont:'Kontynuuj', toReg:'Nie masz konta? Zarejestruj się.', toLogin:'Masz już konto? Zaloguj się.',
        mismatch:'Hasła nie są takie same', captchaNeed:'Potwierdź, że nie jesteś robotem' },
  tr: { eyebrowLogin:'SnowClient’a giriş yap', eyebrowReg:'SnowClient’a katıl',
        titleLogin:'Tekrar hoş geldin.', titleReg:'Hesabını oluştur.',
        user:'Kullanıcı adı', userPh:'Bir kullanıcı adı seç',
        identPh:'Kullanıcı adı veya e-posta', emailPh:'E-posta adresin',
        passPh:'Şifreni gir', pass2:'Şifreyi onayla', pass2Ph:'Şifreyi tekrar gir',
        cont:'Devam', toReg:'Hesabın yok mu? Kayıt ol.', toLogin:'Zaten hesabın var mı? Giriş yap.',
        mismatch:'Şifreler eşleşmiyor', captchaNeed:'Lütfen robot olmadığını doğrula' }
};
function apt(k) { return (AP_TEXTS[currentLang] || AP_TEXTS.ru)[k]; }

let tsWidget = null, tsToken = '';
function tsRequired() {
  return typeof CONFIG !== 'undefined' && !!(CONFIG.turnstile && CONFIG.turnstile.siteKey);
}
function updateSubmitState() {
  const b = document.getElementById('authSubmit');
  if (b) b.disabled = authBusy || (!mailStep && tsRequired() && !tsToken);
}
function initTurnstile() {
  if (!tsRequired()) {
    tsToken = '';
    updateSubmitState();
    return;
  }
  const box = document.getElementById('tsBox');
  if (!box) return;

  if (window.turnstile) {
    renderTurnstile();
    updateSubmitState();
    return;
  }
  if (!document.getElementById('tsScript')) {
    const sc = document.createElement('script');
    sc.id = 'tsScript';
    sc.async = true;
    sc.defer = true;
    sc.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit&onload=onTurnstileLoad';
    sc.addEventListener('error', () => {
      sc.remove();
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'ts-retry';
      retry.textContent = currentLang === 'ru' ? 'Cloudflare не загрузился. Повторить' : 'Cloudflare unavailable. Retry';
      retry.addEventListener('click', () => { box.replaceChildren(); initTurnstile(); });
      box.replaceChildren(retry);
    }, {once: true});
    document.head.appendChild(sc);
  }
  updateSubmitState();
}
window.onTurnstileLoad = function () {
  renderTurnstile();
  updateSubmitState();
};
function renderTurnstile() {
  const box = document.getElementById('tsBox');
  if (!box || !window.turnstile || !tsRequired()) return;
  tsToken = '';
  box.innerHTML = '';
  tsWidget = turnstile.render(box, {
    sitekey: CONFIG.turnstile.siteKey,
    theme: 'dark',
    size: 'flexible',
    language: currentLang || 'auto',
    callback: t => { tsToken = t; updateSubmitState(); clearAuthError(); },
    'expired-callback': () => { tsToken = ''; updateSubmitState(); },
    'error-callback':   () => { tsToken = ''; updateSubmitState(); }
  });
}
function resetTurnstile() {
  tsToken = '';
  if (window.turnstile && tsWidget !== null) {
    try { turnstile.reset(tsWidget); } catch { renderTurnstile(); }
  } else if (window.turnstile) {
    renderTurnstile();
  }
  updateSubmitState();
}

/* страница входа открывается по #login / #register и закрывается по кнопке «назад» и ссылкам меню */
function handleAuthHash() {
  const m = location.hash.match(/^#(login|register)$/);
  if (m && !isModalOpen('auth')) openAuth(m[1]);
}
addEventListener('popstate', () => {
  const m = location.hash.match(/^#(login|register)$/);
  if (m) { if (!isModalOpen('auth')) openAuth(m[1]); }
  else if (isModalOpen('auth')) closeModal('auth');
});
document.addEventListener('click', e => {
  if (isModalOpen('auth') && e.target.closest('.navbar a, .mobile-menu a')) closeModal('auth');
});

function onAuthClick() {
  if (currentUser) {
    location.href = '/cabinet';
  } else {
    openAuth('login');
  }
}

/* ── Модалка входа / регистрации ── */
function openAuth(tab = 'login') {
  const alreadyOpen = isModalOpen('auth');
  openModal('auth');
  switchAuthTab(tab, true);
  clearAuthError();
  if (location.hash !== '#' + tab) history.pushState(null, '', location.pathname + location.search + '#' + (tab === 'forgot' ? 'login' : tab));

  if (!window.turnstile) {
    initTurnstile();
  } else if (tsWidget !== null || alreadyOpen) {
    resetTurnstile();
  } else {
    initTurnstile();
  }

  setTimeout(() => document.getElementById(authTab === 'register' ? 'authUsername' : 'authIdent')?.focus({preventScroll:true}), 350);
}

function switchAuthTab(tab, instant = false) {
  authVersion++;
  if (mailStep) resetTurnstile();
  mailStep = null;
  clearInterval(mailTimer);
  document.getElementById('mailCode').value = '';
  authTab = tab;
  const form = document.getElementById('authForm');
  const tabs = document.getElementById('authTabs');
  const reg  = tab === 'register';

  document.getElementById('tabLogin')?.classList.toggle('active', !reg);
  document.getElementById('tabRegister')?.classList.toggle('active', reg);
  tabs?.classList.toggle('is-register', reg);
  form?.classList.toggle('is-register', reg);

  if (!instant && form && !REDUCED) {
    form.classList.remove('switching'); void form.offsetWidth; form.classList.add('switching');
    setTimeout(() => form.classList.remove('switching'), 480);
  }
  updateAuthTexts();
  clearAuthError();
  if (document.body.classList.contains('auth-open')) history.replaceState(null, '', location.pathname + location.search + '#' + (tab === 'forgot' ? 'login' : tab));
}

function updateAuthTexts() {
  const reg = authTab === 'register';
  const set = (id, key) => { const el = document.getElementById(id); if (el) el.textContent = tt(key); };
  set('authIdentLabel',    reg ? 'authEmail'        : 'authIdent');
  set('authPasswordLabel', reg ? 'authPasswordMin' : 'authPassword');
  set('authSubmitLabel',   reg ? 'authSubmitRegister' : 'authSubmitLogin');
  set('authSub',           reg ? 'authSubRegister' : 'authSubLogin');

  const ident = document.getElementById('authIdent');
  const pass  = document.getElementById('authPassword');
  if (ident) { ident.type = reg ? 'email' : 'text'; ident.autocomplete = reg ? 'email' : 'username'; }
  if (pass)  pass.autocomplete = reg ? 'new-password' : 'current-password';

  const key = document.getElementById('cabKeyInput');
  if (key) key.placeholder = tt('cabKeyPh');

  // страница авторизации
  const setT = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
  setT('apEyebrow',  apt(reg ? 'eyebrowReg' : 'eyebrowLogin'));
  setT('authZTitle', apt(reg ? 'titleReg'   : 'titleLogin'));
  setT('apLblUser',  apt('user'));
  setT('apLblPass2', apt('pass2'));
  setT('apContinue', apt('cont'));
  setT('apSwitch',   apt(reg ? 'toLogin' : 'toReg'));
  const ph = (id, v) => { const el = document.getElementById(id); if (el) el.placeholder = v; };
  ph('authUsername', apt('userPh'));
  ph('authIdent',    apt(reg ? 'emailPh' : 'identPh'));
  ph('authPassword', apt('passPh'));
  ph('authPassword2', apt('pass2Ph'));
  const forgot = authTab === 'forgot';
  const code = !!mailStep;
  const show = (id, visible) => document.getElementById(id).hidden = !visible;
  show('fieldIdent', !code);
  show('fieldUsername', reg && !code);
  show('fieldPassword', forgot ? code : !code);
  show('fieldPassword2', (reg && !code) || (forgot && code));
  show('fieldAgree', reg && !code);
  show('forgotBtn', authTab === 'login');
  show('tsBox', !code);
  for (const id of ['mailField','mailHint','resendBtn']) show(id, code);
  document.getElementById('authForm').classList.toggle('is-register', (reg && !code) || (forgot && code));
  if (forgot) {
    setT('apEyebrow', 'Восстановление пароля');
    setT('authZTitle', code ? 'Новый пароль' : 'Забыли пароль?');
    setT('authPasswordLabel','Новый пароль (от 8 символов)');
    setT('authIdentLabel','Email');
    setT('apSwitch','Вернуться ко входу');
    ident.type = 'email'; ident.autocomplete = 'email'; ident.placeholder = apt('emailPh');
    pass.autocomplete = 'new-password';
  }
  if (reg || forgot) setT('authSubmitLabel', 'Получить код');
  if (code) {
    if (reg) setT('authZTitle', 'Подтвердите почту');
    else if (!forgot) setT('authZTitle', 'Подтвердите вход');
    setT('authSubmitLabel', reg ? 'Подтвердить регистрацию' : forgot ? 'Сменить пароль' : 'Войти');
    setT('mailHint', (forgot ? 'Если аккаунт существует, код придёт на ' : 'Отправили код на ') + mailStep.email + '. Код действует 10 минут.');
  }
  updateSubmitState();
}

function showAuthError(msg) {
  const el = document.getElementById('authError');
  if (!el) return;
  el.textContent = msg;
  el.classList.add('show');
  const form = document.getElementById('authForm');
  if (form && !REDUCED) { form.classList.remove('shake'); void form.offsetWidth; form.classList.add('shake'); }
}
function clearAuthError() {
  const el = document.getElementById('authError');
  if (el) { el.classList.remove('show'); }
}

function beginMail(result, email) {
  mailStep = {challenge:result.challenge, email, until:Date.now()+result.resendAfter*1000};
  for (const id of ['authPassword','authPassword2','mailCode']) document.getElementById(id).value = '';
  clearAuthError();
  updateAuthTexts();
  document.getElementById('mailCode').focus();
  clearInterval(mailTimer);
  const tick = () => {
    if (!mailStep) return;
    const left = Math.max(0, Math.ceil((mailStep.until-Date.now())/1000));
    const b = document.getElementById('resendBtn');
    b.disabled = left > 0;
    b.textContent = left ? 'Повторная отправка через ' + left + ' с' : 'Отправить код ещё раз';
    if (!left) clearInterval(mailTimer);
  };
  mailTimer = setInterval(tick, 1000);
  tick();
}

async function resendMail() {
  if (authBusy || !mailStep || Date.now()<mailStep.until) return;
  const step = mailStep;
  authBusy = true;
  updateSubmitState();
  try {
    const r = await api('/api/auth/resend-code',{method:'POST',token:null,timeout:15000,body:{challenge:step.challenge}});
    if (step === mailStep) beginMail(r,step.email);
  } catch (e) {
    if (step === mailStep) showAuthError(e.message);
  } finally {authBusy = false; updateSubmitState();}
}

async function submitAuth(e) {
  e.preventDefault();
  if (authBusy) return;
  const reg   = authTab === 'register';
  const ident = document.getElementById('authIdent').value.trim();
  const pass  = document.getElementById('authPassword').value;
  const uname = document.getElementById('authUsername').value.trim();

  const forgot = authTab === 'forgot';
  const code = document.getElementById('mailCode').value.trim();
  const version = authVersion;
  if (mailStep && !/^[0-9]{6}$/.test(code)) return showAuthError('Введите 6 цифр из письма.');
  if (!mailStep && (!ident || (!forgot && !pass) || (reg && !uname))) return showAuthError(tt('authFill'));
  if (!mailStep && reg && (!/^[A-Za-z0-9_]{3,20}$/.test(uname) || pass.length < 8)) return showAuthError(tt('authShort'));
  if (mailStep && forgot && pass.length < 8) return showAuthError('Минимум 8 символов в пароле.');
  if (((!mailStep && reg) || (mailStep && forgot)) && pass !== document.getElementById('authPassword2').value) return showAuthError(apt('mismatch'));
  if (!mailStep && reg && !document.getElementById('authAgree').checked) return showAuthError(tt('authAgreeNeed'));
  if (!mailStep && tsRequired() && !tsToken) return showAuthError(apt('captchaNeed'));

  const submit = document.getElementById('authSubmit');
  authBusy = true; submit.classList.add('loading'); clearAuthError(); updateSubmitState();
  try {
    const path = mailStep ? 'verify-code' : forgot ? 'forgot-password' : reg ? 'register' : 'login';
    const payload = mailStep
      ? {challenge:mailStep.challenge, code, purpose:reg?'register':forgot?'reset':'login', ...(forgot ? {password:pass} : {})}
      : {email:ident,turnstileToken:tsToken,...(forgot ? {} : {password:pass}),...(reg ? {username:uname,acceptTerms:true} : {})};
    const r = await api('/api/auth/'+path,{method:'POST',body:payload,token:null,timeout:20000});
    if (version !== authVersion) return;
    if (r.challenge) return beginMail(r, r.email || ident);
    if (forgot) {
      document.getElementById('authPassword').value = '';
      document.getElementById('authPassword2').value = '';
      switchAuthTab('login');
      showToast('Пароль изменён. Войдите с новым паролем.', 'success');
      return;
    }
    clearInterval(mailTimer);
    mailStep = null;
    const token = r.token || r.data?.token;
    const user  = r.user  || r.data?.user;
    if (!token) throw new Error('No token');

    setToken(token);
    currentUser = user || null;

    document.getElementById('authPassword').value = '';
    const p2 = document.getElementById('authPassword2'); if (p2) p2.value = '';
    resetTurnstile();
    closeModal('auth');
    renderAuthUI();
    showToast((reg ? tt('authRegistered') : tt('authWelcome')) + (currentUser?.username || ''), 'success');

    const nextUrl = sessionStorage.getItem('auth_next');
    if (nextUrl) {
      sessionStorage.removeItem('auth_next');
      location.href = nextUrl;
      return;
    }
  } catch (err) {
    if (version !== authVersion) return;
    showAuthError(err.message);
    if (!mailStep) resetTurnstile();
  } finally {
    authBusy = false; submit.classList.remove('loading'); updateSubmitState();
  }
}

/* ── Личный кабинет ── */
function roleLabel(role) {
  return ({ admin: tt('roleAdmin'), moderator: tt('roleModerator'), beta_tester: tt('roleBeta') })[role] || tt('roleUser');
}

function renderCabinet() {
  const u = currentUser;
  if (!u) return;
  const uname = u.username || '?';
  const av = document.getElementById('cabAvatar');
  fillAvatar(av, u.avatar, uname);
  document.getElementById('cabName').textContent  = u.display_name || uname;
  document.getElementById('cabEmail').textContent = u.email || '';
  const role = document.getElementById('cabRole');
  role.textContent = roleLabel(u.role);
  role.classList.toggle('admin', u.role === 'admin');
  document.getElementById('cabAdminBtn').hidden = u.role !== 'admin';
  document.getElementById('cabAdminBtn').href   = CONFIG.auth?.adminUrl || '/admin';
}

async function openCabinet() {
  if (!currentUser) return openAuth('login');
  openModal('cabinet');
  renderCabinet();
  loadPurchases();
  // подтягиваем свежий профиль (роль могла измениться)
  try {
    const r = await api('/api/auth/me');
    currentUser = r.data || r.user || currentUser;
    renderCabinet(); renderAuthUI();
  } catch (e) { if (e.status === 401) handleExpired(); }
}

function fmtDate(iso) {
  const d = new Date(iso);
  return isNaN(d) ? '' : d.toLocaleDateString(currentLang === 'uk' ? 'uk-UA' : currentLang === 'en' ? 'en-GB' : currentLang, { day: '2-digit', month: 'short', year: 'numeric' });
}

async function loadPurchases() {
  const ul = document.getElementById('cabPurchases');
  if (!ul) return;
  try {
    const r = await api('/api/users/products');
    const list = r.data || [];
    if (!list.length) { ul.innerHTML = `<li class="cab-empty">${esc(tt('cabNoPurchases'))}</li>`; return; }
    ul.innerHTML = list.map((p, i) => `
      <li class="cab-purchase" style="--st:${Math.min(i, 8) * 70}ms">
        <div>
          <div class="cab-purchase-title">${esc(p.title || ('#' + p.product_id))}</div>
          <div class="cab-purchase-meta">${esc(fmtDate(p.purchased_at))}</div>
        </div>
        <span class="cab-purchase-badge">${p.expires_at ? esc(tt('cabUntil') + fmtDate(p.expires_at)) : esc(tt('cabForever'))}</span>
      </li>`).join('');
  } catch (e) {
    if (e.status === 401) return handleExpired();
    ul.innerHTML = `<li class="cab-empty">${esc(e.message)}</li>`;
  }
}

async function activateKey(e) {
  e.preventDefault();
  const input = document.getElementById('cabKeyInput');
  const btn   = document.getElementById('cabKeyBtn');
  const key   = input.value.trim();
  if (!key) return showToast(tt('cabKeyEmpty'), 'error');
  if (btn.classList.contains('loading')) return;

  btn.classList.add('loading');
  try {
    const r = await api('/api/keys/activate', { method: 'POST', body: { key } });
    const title = r.product?.title || r.data?.product?.title || '';
    input.value = '';
    showToast(tt('cabKeyOk') + title, 'success');
    loadPurchases();
  } catch (err) {
    if (err.status === 401) handleExpired();
    showToast(err.message, 'error');
  } finally {
    btn.classList.remove('loading');
  }
}

async function logout() {
  try { await api('/api/auth/logout', { method: 'POST', body: {} }); } catch {}
  setToken(null);
  currentUser = null;
  closeModal('cabinet');
  renderAuthUI();
  showToast(tt('authLoggedOut'), 'info');
}

/* ════════════════════════════════════════
   TOAST
════════════════════════════════════════ */
let toastTimer = null;

function showToast(msg, type = 'success') {
  const toast    = document.getElementById('toast');
  const toastMsg = document.getElementById('toastMsg');
  if (!toast || !toastMsg) return;

  toastMsg.textContent = msg;
  toast.className = `toast ${type} show`;

  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 3500);
}

/* ════════════════════════════════════════
   SCROLL MOTION — параллакс героя, прячущаяся шапка
════════════════════════════════════════ */
function setupScrollMotion() {
  if (REDUCED) return;
  const nav   = document.getElementById('navbar');
  const left  = document.querySelector('.hero-left');
  const float = document.querySelector('.hero-float');
  let lastY = window.scrollY, ticking = false;

  const update = () => {
    const y = window.scrollY;
    const k = Math.min(y, 900);
    if (left)  { left.style.transform  = `translate3d(0, ${(k * 0.14).toFixed(1)}px, 0)`; left.style.opacity = String(Math.max(0, 1 - k / 650)); }
    if (float) { float.style.transform = `translate3d(0, ${(k * 0.28).toFixed(1)}px, 0)`; }
    if (nav) {
      const down = y > lastY + 4, up = y < lastY - 4;
      if (y > 320 && down) nav.classList.add('nav-hide');
      else if (up || y <= 320) nav.classList.remove('nav-hide');
    }
    lastY = y;
    ticking = false;
  };
  window.addEventListener('scroll', () => {
    if (!ticking) { requestAnimationFrame(update); ticking = true; }
  }, { passive: true });
  update();
}

/* ── Проверка, что сессию не завершили ── */
async function checkSessionAlive() {
  const token = getToken();
  if (!token || document.hidden) return;
  try {
    await api('/api/auth/me');
  } catch (e) {
    if (e.status !== 401 || getToken() !== token) return;
    handleExpired();
    closeModal('cabinet');
    openAuth('login');
    showToast('Сессия завершена, войдите заново', 'error');
  }
}
setInterval(checkSessionAlive, 10000);
document.addEventListener('visibilitychange', checkSessionAlive);

