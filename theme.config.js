// ============================================================
//            ЕДИНЫЙ ПЕРЕКЛЮЧАТЕЛЬ ТЕМЫ SNOWCLIENT
//   false = зимняя тема (по умолчанию, текущая версия)
//   true  = весенняя тема (новый фон, сакура, светлячки, палитра)
// ============================================================

window.THEME_CONFIG = {
  isSpringTheme: false
};

(function applyInitialTheme() {
  var isSpring = Boolean(window.THEME_CONFIG && window.THEME_CONFIG.isSpringTheme);
  var root = document.documentElement;
  root.dataset.theme = isSpring ? 'spring' : 'winter';
  root.classList.toggle('theme-spring', isSpring);
  root.classList.toggle('theme-winter', !isSpring);
})();
