/* Сюда добавляй ТОЛЬКО настоящие отзывы покупателей (с их согласия).
   Формат одной записи:
   { name: "ник", text: "что написал", rating: 5,          // 1–5
     scores: { "FPS": 5, "Интерфейс": 4, "Поддержка": 5 } } // необязательно
*/
const SNOW_REVIEWS = [];

(function () {
  const list = SNOW_REVIEWS;
  const $ = id => document.getElementById(id);
  document.querySelectorAll('.rd-gallery img').forEach(img => {
    const drop = () => { const box = img.parentNode; img.remove(); if (box && !box.children.length) $('gallery').hidden = true; };
    if (img.complete && !img.naturalWidth) drop(); else img.addEventListener('error', drop);
    img.loading = 'eager';
  });
  if (!list.length || !$('rdRating')) return;

  const avg = a => a.reduce((s, n) => s + n, 0) / a.length;
  const make = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };

  $('rdEmpty').hidden = true;
  $('rdRating').hidden = false;
  $('rdCount').textContent = 'Отзывов: ' + list.length;
  $('rdScore').textContent = avg(list.map(r => r.rating)).toFixed(1);

  const cats = {};
  list.forEach(r => Object.entries(r.scores || {}).forEach(([k, v]) => (cats[k] = cats[k] || []).push(v)));
  Object.entries(cats).forEach(([name, values]) => {
    const pct = Math.round(avg(values) * 20);
    const row = make('div', 'rd-cat'); row.append(make('span', '', name), make('span', '', pct + '%'));
    const bar = make('div', 'rd-bar'), fill = make('i'); fill.style.width = pct + '%'; bar.append(fill);
    $('rdCats').append(row, bar);
  });
  list.slice(-4).reverse().forEach(r => {
    const f = make('figure'); f.append(make('blockquote', '', '«' + r.text + '»'), make('figcaption', '', '— ' + r.name + ' · ' + r.rating + '/5'));
    $('rdQuotes').append(f);
  });
})();
