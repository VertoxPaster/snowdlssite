(() => {
  if (window.THEME_CONFIG && window.THEME_CONFIG.isSpringTheme) return;
  const periods = [
    [0, 'night'], [5, 'twilight'], [6, 'dawn'], [8, 'day'],
    [16, 'evening'], [18, 'sunset'], [19, 'twilight'], [21, 'night']
  ];
  function updateScene() {
    const hour = new Date().getHours();
    let scene = 'night';
    for (const [start, name] of periods) {
      if (hour < start) break;
      scene = name;
    }
    const root = document.documentElement;
    if (root.dataset.scene === scene) return;
    root.dataset.scene = scene;
    root.style.setProperty('--valley', 'url("/static/valley-' + scene + '.jpg")');
  }
  updateScene();
  setInterval(updateScene, 60000);
  document.addEventListener('visibilitychange', updateScene);
  window.addEventListener('pageshow', updateScene);
})();
