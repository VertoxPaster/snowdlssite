/* Сюда добавляй ТОЛЬКО настоящие отзывы покупателей (с их согласия).
   Формат одной записи:
   { name: "ник", text: "что написал", rating: 5,          // 1–5
     scores: { "FPS": 5, "Интерфейс": 4, "Поддержка": 5 } } // необязательно
   Блок «Оценки игроков» считает всё сам: % удовлетворённости, звёзды,
   категории и число отзывов — из этого списка. */
const SNOW_REVIEWS = [];

(function () {
  const $ = id => document.getElementById(id);
  const fmt = n => Math.round(n).toLocaleString('ru-RU');
  const make = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };

  /* плавный счётчик для живых цифр (аккаунты / запуски приходят из script.js) */
  function countUp(el) {
    const to = parseInt(String(el.textContent).replace(/\D/g, ''), 10);
    if (!to || el.dataset.done === String(to)) return;
    el.dataset.done = to;
    const t0 = performance.now(), dur = 1400;
    (function step(now) {
      const k = Math.min(1, (now - t0) / dur), e = 1 - Math.pow(1 - k, 3);
      el.textContent = fmt(to * e);
      if (k < 1) requestAnimationFrame(step); else el.textContent = fmt(to);
    })(t0);
  }
  ['zUsers', 'zLaunches'].forEach(id => {
    const el = $(id); if (!el) return;
    new MutationObserver(() => { if (!el.dataset.busy) { el.dataset.busy = 1; countUp(el); setTimeout(() => delete el.dataset.busy, 1500); } })
      .observe(el, { childList: true, characterData: true, subtree: true });
  });

  /* галерея: битые картинки скрываем */
  document.querySelectorAll('.rd-gallery img').forEach(img => {
    const drop = () => { const box = img.parentNode; img.remove(); if (box && !box.children.length) { const s = $('gallerySec'); if (s) s.hidden = true; } };
    if (img.complete && !img.naturalWidth) drop(); else img.addEventListener('error', drop);
    img.loading = 'eager';
  });

  const list = SNOW_REVIEWS;
  if (!list.length || !$('rdRating')) return;
  const avg = a => a.reduce((s, n) => s + n, 0) / a.length;
  const mean = avg(list.map(r => r.rating));

  $('rdEmpty').hidden = true;
  $('rdRating').hidden = false;
  $('rdCount').textContent = 'НА ОСНОВЕ ' + list.length + ' ' + (list.length % 10 === 1 && list.length % 100 !== 11 ? 'ОТЗЫВА' : 'ОТЗЫВОВ');
  $('rdScore').textContent = (mean * 20).toFixed(1) + '%';
  $('rdWord').textContent = 'Оценка «' + (mean >= 4.5 ? 'Отлично' : mean >= 3.5 ? 'Хорошо' : 'Нормально') + '»';
  $('rdStars').style.width = (mean / 5 * 100) + '%';
  $('rdHappy').textContent = fmt(list.filter(r => r.rating >= 4).length);
  $('rdTotal').textContent = fmt(list.length);

  const cats = {};
  list.forEach(r => Object.entries(r.scores || {}).forEach(([k, v]) => (cats[k] = cats[k] || []).push(v)));
  Object.entries(cats).forEach(([name, values]) => {
    const pct = Math.round(avg(values) * 20);
    const row = make('div', 'rd-cat'); row.append(make('span', '', name), make('span', '', pct + '%'));
    const bar = make('div', 'rd-bar'), fill = make('i'); bar.append(fill);
    $('rdCats').append(row, bar);
    requestAnimationFrame(() => requestAnimationFrame(() => { fill.style.width = pct + '%'; }));
  });
  list.slice(-4).reverse().forEach(r => {
    const f = make('figure'); f.append(make('blockquote', '', '«' + r.text + '»'), make('figcaption', '', '— @' + r.name));
    $('rdQuotes').append(f);
  });
})();
