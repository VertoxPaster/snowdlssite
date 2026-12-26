/* ============================================================
   SNOWCLIENT — MAIN SCRIPT  v6.1  (clean dark · auth · motion)
   ============================================================ */

'use strict';

let currentLang = localStorage.getItem('snow_lang') || CONFIG.defaultLanguage;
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
  document.querySelectorAll('a[href^="#"]').forEach(a => {
    a.addEventListener('click', e => {
      const href = a.getAttribute('href');
      if (href === '#') return;
      const target = document.querySelector(href);
      if (target) {
        e.preventDefault();
        target.scrollIntoView({ behavior: 'smooth', block: 'start' });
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
  const grid  = document.getElementById('pricingGrid');
  const t     = CONFIG.i18n[currentLang];
  const cur   = CONFIG.pricing.currency;
  const valueLabel = {ru:'Выгодно',en:'Best value',uk:'Вигідно',pl:'Opłaca się',tr:'Avantajlı'}[currentLang] || 'Выгодно';
  const winterCover = {month:'fox', '6months':'village', lifetime:'gift'};
  grid.innerHTML = CONFIG.pricing.plans.map(plan => {
    const dur = plan.duration[currentLang] ?? plan.duration.ru;
    const price = Number.isInteger(plan.price) ? String(plan.price) : plan.price.toFixed(2);
    return `
      <button class="edition" type="button" data-plan="${plan.id}"
        aria-label="${t.btnBuy} — ${dur}, ${price} ${cur}"
        onclick="handleBuy('${plan.id}', '${dur}', '${price} ${cur}')">
        <span aria-hidden="true" class="plan-cover cover-${winterCover[plan.id]}"></span>
        <strong>${dur}</strong>
        ${plan.id === 'lifetime' ? `<span class="value-badge">${valueLabel}</span>` : ''}
        <span class="plan-cost">${price} <small>${cur}</small></span>
        <span class="plan-action">${t.btnBuy}</span>
        <i aria-hidden="true"><svg class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#external"/></svg></i>
      </button>`;
  }).join('');

  observeRevealElements();
}

/* ════════════════════════════════════════
   ПОКУПКА — логика из config.js → payment
════════════════════════════════════════ */
/* ════════════════════════════════════════
   ПОКУПКА — МОДАЛЬНОЕ ОКНО ВЫБОРА ОПЛАТЫ
════════════════════════════════════════ */
let selectedPayPlanId   = 'month';
let selectedPayMethodId = 'cryptobot';
let payPromoDiscount    = 0;
let payAppliedPromo     = '';



function handleBuy(planId) {
  openPaymentModal(planId || 'month');
}

function openPaymentModal(planId = 'month') {
  const plans = CONFIG.pricing?.plans || [];
  selectedPayPlanId = plans.some(p => p.id === planId) ? planId : (plans[0]?.id || 'month');
  const methods = CONFIG.payment?.methods || [];
  if (!methods.some(m => m.id === selectedPayMethodId)) {
    selectedPayMethodId = methods[0]?.id || 'cryptobot';
  }
  payPromoDiscount = 0;
  payAppliedPromo = '';
  const promoInput = document.getElementById('payPromoInput');
  if (promoInput) promoInput.value = '';

  renderPaymentModal();
  openModal('payment');
}

function selectPayMethod(methodId) {
  selectedPayMethodId = methodId;
  renderPaymentModal();
}

function selectPayPlan(planId) {
  selectedPayPlanId = planId;
  renderPaymentModal();
}

function renderPaymentModal() {
  const methodsGrid = document.getElementById('payMethodsGrid');
  const plansTabs   = document.getElementById('payPlansTabs');
  const titleEl     = document.getElementById('paySummaryTitle');
  const priceEl     = document.getElementById('payTotalPrice');
  const oldPriceEl  = document.getElementById('payTotalOld');
  const funpayBtn   = document.getElementById('payFunpayBtn');
  if (!methodsGrid || !plansTabs) return;

  const methods = CONFIG.payment?.methods || [];
  PaymentBrands.selected(selectedPayMethodId);
  methodsGrid.innerHTML = methods.map(m => `
    <button type="button" aria-pressed="${m.id === selectedPayMethodId}" class="pay-method-card ${m.id === selectedPayMethodId ? 'active' : ''}" onclick="selectPayMethod('${m.id}')">
      <span class="pay-method-badge" style="background:${m.badgeColor || '#2563eb'}">${esc(m.badge)}</span>
      <span class="pay-method-ico">${PaymentBrands.icon(m.id)}</span>
      <span class="pay-method-name">${esc(m.name)}</span>
    </button>
  `).join('');

  const plans = CONFIG.pricing?.plans || [];
  const cur   = CONFIG.pricing?.currency || '₽';
  plansTabs.innerHTML = plans.map(p => {
    const dur = p.duration[currentLang] || p.duration.ru;
    return `
      <button type="button" class="pay-plan-tab ${p.id === selectedPayPlanId ? 'active' : ''}" onclick="selectPayPlan('${p.id}')">
        ${esc(dur)}
      </button>
    `;
  }).join('');

  const plan = plans.find(p => p.id === selectedPayPlanId) || plans[0];
  if (plan) {
    const dur = plan.duration[currentLang] || plan.duration.ru;
    const basePrice = Number(plan.price) || 0;
    const finalPrice = payPromoDiscount > 0
      ? Math.max(1, Math.round(basePrice * (1 - payPromoDiscount / 100)))
      : basePrice;

    if (titleEl) titleEl.textContent = `Покупка «${CONFIG.clientName} — ${dur}»`;
    if (priceEl) priceEl.textContent = `${finalPrice} ${cur}`;
    if (oldPriceEl) {
      oldPriceEl.hidden = payPromoDiscount <= 0;
      oldPriceEl.textContent = `${basePrice} ${cur}`;
    }
  }

  if (funpayBtn) {
    funpayBtn.href = CONFIG.payment?.redirectUrls?.[selectedPayPlanId]
      || CONFIG.payment?.funpayUrl
      || 'https://funpay.com/lots/offer?id=78533148';
  }
}

async function applyPayPromo() {
  const input = document.getElementById('payPromoInput');
  const code = (input?.value || '').trim();
  if (!code) {
    payPromoDiscount = 0;
    payAppliedPromo = '';
    renderPaymentModal();
    return;
  }
  try {
    const r = await api('/api/orders/check-promo', { method: 'POST', body: { code, planId: selectedPayPlanId } });
    if (r.valid && Number(r.discount) > 0) {
      payPromoDiscount = Number(r.discount);
      payAppliedPromo = code;
      renderPaymentModal();
      showToast(`Промокод применён: -${payPromoDiscount}%`, 'success');
    } else {
      payPromoDiscount = 0;
      payAppliedPromo = '';
      renderPaymentModal();
      showToast('Промокод не найден или неактивен', 'error');
    }
  } catch (e) {
    showToast(e.message, 'error');
  }
}

async function submitPayment() {
  if (!currentUser) {
    closeModal('payment');
    openAuth('login');
    showToast('Войдите в аккаунт для автоматической выдачи подписки', 'info');
    return;
  }
  const btn = document.getElementById('payContinueBtn');
  if (!btn || btn.classList.contains('loading')) return;

  btn.classList.add('loading');
  try {
    const r = await api('/api/payments/create', {
      method: 'POST',
      body: {
        planId: selectedPayPlanId,
        method: selectedPayMethodId,
        promoCode: payAppliedPromo
      }
    });
    if (r.payUrl) {
      closeModal('payment');
      showToast('Счёт создан. Оплатите в Crypto Bot — подписка выдастся автоматически', 'info');
      watchPayment(r.orderId);
      if (!window.open(r.payUrl, '_blank', 'noopener')) location.href = r.payUrl;
      return;
    }
    showToast(r.message || 'Счёт сформирован', 'success');
    closeModal('payment');
  } catch (err) {
    if (err.status === 401) handleExpired();
    showToast(err.message, 'error');
  } finally {
    btn.classList.remove('loading');
  }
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
        showToast(orderId.startsWith('BAL-') ? 'Баланс пополнен' : 'Оплата получена! Подписка активирована', 'success');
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
  payment: 'modalPayment',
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
const CUR       = CONFIG.auth?.balanceCurrency || '₽';

let currentUser = null;
let userBalance = null;
let authTab     = 'login';
let authBusy    = false;

const tt  = key => (CONFIG.i18n[currentLang] && CONFIG.i18n[currentLang][key]) ?? CONFIG.i18n.ru[key] ?? key;
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));
const fmtMoney = n => (Number(n) || 0).toFixed(2) + ' ' + CUR;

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
    refreshBalance();
  } catch (e) {
    if (e.status === 401) setToken(null);   // токен протух — чистим
    currentUser = null;
    renderAuthUI();
  }
}

async function refreshBalance() {
  if (!currentUser) return;
  try {
    const r = await api('/api/balance');
    userBalance = Number((r.data && r.data.balance) ?? r.balance ?? 0);
    renderAuthUI();
    if (isModalOpen('cabinet')) renderCabinetBalance();
  } catch (e) {
    if (e.status === 401) handleExpired();
  }
}

function handleExpired() {
  setToken(null); currentUser = null; userBalance = null;
  renderAuthUI();
  closeModal('cabinet');
}

/* ── Кнопка в шапке ── */
/* аватар по умолчанию: static/ava.png, если свой не загружен (или не открылся) */
const DEFAULT_AVATAR = '/static/ava.png';
function fillAvatar(el, avatar, uname) {
  if (!el) return;
  const custom = avatar && /^\/uploads\/local\/[\w.-]+$/.test(String(avatar));
  const img = document.createElement('img');
  img.alt = '';
  let fell = false;
  img.addEventListener('error', () => {
    if (custom && !fell) { fell = true; img.src = DEFAULT_AVATAR; }
    else { img.remove(); el.textContent = uname.charAt(0); }
  });
  img.src = custom ? avatar : DEFAULT_AVATAR;
  el.textContent = '';
  el.append(img);
}

function renderAuthUI() {
  const btn   = document.getElementById('navAuth');
  const name  = document.getElementById('navAuthName');
  const bal   = document.getElementById('navAuthBal');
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
    bal.hidden = userBalance === null;
    if (userBalance !== null) bal.textContent = fmtMoney(userBalance);
    if (mob) { mob.removeAttribute('data-i18n'); mob.textContent = `${uname}${userBalance !== null ? ' · ' + fmtMoney(userBalance) : ''}`; }
  } else {
    btn.classList.remove('logged');
    btn.removeAttribute('title');
    btn.removeAttribute('aria-label');
    name.setAttribute('data-i18n', 'navLogin');
    name.textContent = tt('navLogin');
    av.innerHTML = '<svg class="line-icon " viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="/static/snow-icons.svg#person"/></svg>';
    bal.hidden = true;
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
  if (b) b.disabled = tsRequired() && !tsToken;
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
  if (location.hash !== '#' + tab) history.pushState(null, '', location.pathname + location.search + '#' + tab);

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
  if (document.body.classList.contains('auth-open')) history.replaceState(null, '', location.pathname + location.search + '#' + tab);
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

async function submitAuth(e) {
  e.preventDefault();
  if (authBusy) return;
  const reg   = authTab === 'register';
  const ident = document.getElementById('authIdent').value.trim();
  const pass  = document.getElementById('authPassword').value;
  const uname = document.getElementById('authUsername').value.trim();

  if (!ident || !pass || (reg && !uname)) return showAuthError(tt('authFill'));
  if (reg && (!/^[A-Za-z0-9_]{3,20}$/.test(uname) || pass.length < 6)) return showAuthError(tt('authShort'));
  if (reg && pass !== (document.getElementById('authPassword2')?.value ?? pass)) return showAuthError(apt('mismatch'));
  if (reg && !document.getElementById('authAgree')?.checked) return showAuthError(tt('authAgreeNeed'));
  if (tsRequired() && !tsToken) return showAuthError(apt('captchaNeed'));

  const submit = document.getElementById('authSubmit');
  authBusy = true; submit.classList.add('loading'); clearAuthError();

  try {
    const payload = reg
      ? { username: uname, email: ident, password: pass, acceptTerms: true, turnstileToken: tsToken }
      : { email: ident, password: pass, turnstileToken: tsToken };   // email принимает и email, и ник
    const r = await api(reg ? '/api/auth/register' : '/api/auth/login', { method: 'POST', body: payload, token: null });

    const token = r.token || r.data?.token;
    const user  = r.user  || r.data?.user;
    if (!token) throw new Error('No token');

    setToken(token);
    currentUser = user || null;
    userBalance = user && typeof user.balance === 'number' ? user.balance : null;

    document.getElementById('authPassword').value = '';
    const p2 = document.getElementById('authPassword2'); if (p2) p2.value = '';
    resetTurnstile();
    closeModal('auth');
    renderAuthUI();
    showToast((reg ? tt('authRegistered') : tt('authWelcome')) + (currentUser?.username || ''), 'success');
    refreshBalance();

    const nextUrl = sessionStorage.getItem('auth_next');
    if (nextUrl) {
      sessionStorage.removeItem('auth_next');
      location.href = nextUrl;
      return;
    }
  } catch (err) {
    showAuthError(err.message);
    resetTurnstile();      // токен одноразовый — после ошибки нужна новая проверка
  } finally {
    authBusy = false; submit.classList.remove('loading');
  }
}

/* ── Личный кабинет ── */
function roleLabel(role) {
  return ({ admin: tt('roleAdmin'), moderator: tt('roleModerator'), beta_tester: tt('roleBeta') })[role] || tt('roleUser');
}

function renderCabinetBalance() {
  const el = document.getElementById('cabBalance');
  if (el && userBalance !== null) el.textContent = fmtMoney(userBalance);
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
  renderCabinetBalance();
  const bal = document.getElementById('cabBalance');
  if (bal) bal.textContent = '…';
}

async function openCabinet() {
  if (!currentUser) return openAuth('login');
  openModal('cabinet');
  renderCabinet();
  loadPurchases();
  refreshBalance();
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
  currentUser = null; userBalance = null;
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
    closeModal('payment');
    openAuth('login');
    showToast('Сессия завершена, войдите заново', 'error');
  }
}
setInterval(checkSessionAlive, 10000);
document.addEventListener('visibilitychange', checkSessionAlive);