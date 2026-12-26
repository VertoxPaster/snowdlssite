(() => {
  if (window.THEME_CONFIG && window.THEME_CONFIG.isSpringTheme) return;
  const periods = [
    [0, 'night'], [5, 'twilight'], [6, 'dawn'], [8, 'day'],
    [16, 'evening'], [18, 'sunset'], [19, 'twilight'], [21, 'night']
  ];
  function updateScene() {
    if (window.THEME_CONFIG && window.THEME_CONFIG.isSpringTheme) return;
    const hour = new Date().getHours();
    let scene = 'night';
    for (const [start, name] of periods) {
      if (hour < start) break;
      scene = name;
    }
    const root = document.documentElement;
    if (root.dataset.scene === scene) return;
    const previous = root.dataset.scene;
    root.dataset.scene = scene;
    const path = '/static/valley-' + scene + '.jpg?v=red1';
    const next = 'url("' + path + '")';
    if (!previous || previous === 'aurora' || matchMedia('(prefers-reduced-motion: reduce)').matches) {
      root.style.setProperty('--valley', next);
      return;
    }

    const photo = new Image();
    photo.src = path;
    photo.decode().then(() => {
      if (root.dataset.scene !== scene) return;
      const from = 'url("/static/valley-' + previous + '.jpg?v=red1")';
      const start = performance.now();
      function blend(now) {
        if (root.dataset.scene !== scene) return;
        const t = Math.min(1, Math.max(0, (now - start) / 1400));
        const mix = t * t * (3 - 2 * t);
        if (t < 1) {
          root.style.setProperty('--valley', `-webkit-cross-fade(${from}, ${next}, ${mix})`);
          requestAnimationFrame(blend);
        } else {
          root.style.setProperty('--valley', next);
        }
      }
      requestAnimationFrame(blend);
    }).catch(() => {
      if (root.dataset.scene === scene) root.style.setProperty('--valley', next);
    });
  }
  updateScene();
  setInterval(updateScene, 60000);
  document.addEventListener('visibilitychange', updateScene);
  window.addEventListener('pageshow', updateScene);
})();
