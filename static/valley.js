(() => {
  if (window.THEME_CONFIG && window.THEME_CONFIG.isSpringTheme) return;
  const root = document.documentElement;
  root.dataset.scene = 'aurora';
  root.style.setProperty('--valley', 'url("/static/winter-aurora-bg.jpg")');
})();
