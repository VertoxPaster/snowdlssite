(function () {
  const CDN = 'https://d8j0ntlcm91z4.cloudfront.net/user_38xzZboKViGWJOttwIXH07lWA1P/';
  const HERO = CDN + 'hf_20260418_080021_d598092b-c4c2-4e53-8e46-94cf9064cd50.mp4';
  const CAPS = CDN + 'hf_20260418_094631_d30ab262-45ee-4b7d-99f3-5d5848c8ef13.mp4';
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* видео с плавным зацикливанием через requestAnimationFrame */
  function fadingVideo(parent, src, cls) {
    if (!parent || calm) return;
    const v = document.createElement('video');
    v.className = 'lg-video ' + cls;
    v.muted = v.autoplay = v.playsInline = true;
    v.preload = 'auto';
    v.setAttribute('aria-hidden', 'true');
    let raf, leaving = false;
    function fadeTo(target, ms = 500) {
      cancelAnimationFrame(raf);
      const from = parseFloat(v.style.opacity) || 0, t0 = performance.now();
      raf = requestAnimationFrame(function step(now) {
        const k = Math.min(1, Math.max(0, (now - t0) / ms));
        v.style.opacity = from + (target - from) * k;
        if (k < 1) raf = requestAnimationFrame(step);
      });
    }
    const play = () => v.play().catch(() => {});
    v.addEventListener('loadeddata', () => { v.style.opacity = 0; play(); fadeTo(1); });
    v.addEventListener('timeupdate', () => {
      const left = v.duration - v.currentTime;
      if (!leaving && left <= 0.55 && left > 0) { leaving = true; fadeTo(0); }
    });
    v.addEventListener('ended', () => {
      v.style.opacity = 0;
      setTimeout(() => { v.currentTime = 0; play(); leaving = false; fadeTo(1); }, 100);
    });
    v.src = src;
    parent.prepend(v);
  }

  /* заголовок по словам */
  const title = document.getElementById('heroTitle');
  if (title) {
    const text = 'Твоя зима в Minecraft';
    title.className = 'hero-z-h1 lg-h1';
    title.setAttribute('aria-label', text);
    title.textContent = '';
    text.split(' ').forEach((word, i) => {
      const s = document.createElement('span');
      s.className = 'lg-word';
      s.style.animationDelay = i * 100 + 'ms';
      s.textContent = word;
      title.append(s);
    });
    title.insertAdjacentHTML('afterend',
      '<p class="lg-sub">SnowClient для Fabric 1.21.11: визуалы, гибкие настройки и удобное меню.</p>');
  }
  document.querySelector('.hero-fabric')?.classList.add('lg');

  /* блок возможностей */
  const cards = [
    ['Визуалы', ['TargetESP', 'ChinaHat', 'JumpCircles', 'Трейлы'], 'Эффекты и худ, тему и расположение которых вы настраиваете сами.'],
    ['Настройки', ['Конфиги', 'Модули', 'Темы', 'Худ'], 'Меняйте параметры в одном меню и сохраняйте их в конфиги.'],
    ['Оптимизация', ['Стабильный FPS', 'Слабые ПК', 'Fabric', '1.21.11'], 'Работаем над производительностью, чтобы игра шла ровно.']
  ];
  const features = document.getElementById('features');
  if (features) {
    const sec = document.createElement('section');
    sec.id = 'capabilities';
    sec.innerHTML = '<div class="container"><div class="lg-kicker">// Возможности</div>' +
      '<h2 class="section-title">Всё под<br>твой стиль</h2><div class="lg-grid">' +
      cards.map(([name, tags, text]) =>
        '<article class="lg lg-card"><div class="lg-tags">' +
        tags.map(t => '<span class="lg">' + t + '</span>').join('') +
        '</div><div><h3>' + name + '</h3><p>' + text + '</p></div></article>').join('') +
      '</div></div>';
    features.before(sec);
    fadingVideo(sec, CAPS, 'lg-video-cap');
  }
  fadingVideo(document.getElementById('hero'), HERO, 'lg-video-hero');
})();
