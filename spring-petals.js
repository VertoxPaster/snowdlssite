/* SnowClient — lightweight spring atmosphere (sakura petals & rare fireflies).
   Runs ONLY when window.THEME_CONFIG.isSpringTheme === true.
   Automatically disables itself under prefers-reduced-motion: reduce. */
(function () {
  if (!window.THEME_CONFIG || !window.THEME_CONFIG.isSpringTheme) return;
  if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

  function init() {
    if (document.getElementById('springAtmosphere')) return;

    var canvas = document.createElement('canvas');
    canvas.id = 'springAtmosphere';
    canvas.className = 'spring-atmosphere';
    canvas.setAttribute('aria-hidden', 'true');
    document.body.insertBefore(canvas, document.body.firstChild);

    var ctx = canvas.getContext('2d');
    if (!ctx) return;

    var W = 0;
    var H = 0;
    var dpr = 1;
    var petals = [];
    var fireflies = [];
    var rafId = 0;
    var paused = document.hidden;
    var last = performance.now();

    function rand(min, max) {
      return min + Math.random() * (max - min);
    }

    function createPetal(initial) {
      var size = rand(4.5, 8.8);
      var tint = Math.random();
      var color = tint < 0.55
        ? '242,194,210'   // soft sakura blush
        : tint < 0.85
          ? '234,174,194' // deeper rose petal
          : '248,224,232'; // pale blossom highlight
      return {
        x: rand(-40, W + 40),
        y: initial ? rand(-20, H + 20) : rand(-60, -12),
        size: size,
        vy: rand(14, 28),
        vx: rand(-6, 12),
        swayAmp: rand(14, 34),
        swayFreq: rand(0.45, 0.95),
        phase: rand(0, Math.PI * 2),
        rot: rand(0, Math.PI * 2),
        rotSpeed: rand(-0.7, 0.7),
        tilt: rand(0, Math.PI * 2),
        tiltSpeed: rand(0.6, 1.45),
        alpha: rand(0.18, 0.42),
        color: color
      };
    }

    function createFirefly() {
      var warm = Math.random() < 0.6;
      return {
        x: rand(0, W),
        y: rand(0, H),
        r: rand(1.1, 2.2),
        vx: rand(-5, 5),
        vy: rand(-6, -1.5),
        phase: rand(0, Math.PI * 2),
        pulseSpeed: rand(0.6, 1.3),
        maxAlpha: rand(0.22, 0.46),
        rgb: warm ? '218,244,186' : '142,228,165'
      };
    }

    function resize() {
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      W = window.innerWidth;
      H = window.innerHeight;
      canvas.width = Math.floor(W * dpr);
      canvas.height = Math.floor(H * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      var area = W * H;
      var petalCount = Math.round(Math.min(28, Math.max(12, area / 62000)));
      var flyCount = Math.round(Math.min(14, Math.max(6, area / 120000)));

      petals = [];
      for (var i = 0; i < petalCount; i++) petals.push(createPetal(true));
      fireflies = [];
      for (var j = 0; j < flyCount; j++) fireflies.push(createFirefly());
    }

    function drawPetal(p, drawX) {
      var flip = Math.cos(p.tilt);
      var scaleX = 0.35 + Math.abs(flip) * 0.65;

      ctx.save();
      ctx.translate(drawX, p.y);
      ctx.rotate(p.rot);
      ctx.scale(scaleX, 1);

      var s = p.size;
      ctx.beginPath();
      ctx.moveTo(0, -s * 0.65);
      ctx.bezierCurveTo(s * 0.68, -s * 0.72, s * 0.78, s * 0.35, 0, s * 0.72);
      ctx.bezierCurveTo(-s * 0.78, s * 0.35, -s * 0.68, -s * 0.72, 0, -s * 0.65);
      ctx.closePath();

      ctx.fillStyle = 'rgba(' + p.color + ',' + p.alpha.toFixed(3) + ')';
      ctx.fill();
      ctx.restore();
    }

    function frame(now) {
      if (paused) return;
      var dt = Math.min(0.05, (now - last) / 1000);
      last = now;

      ctx.clearRect(0, 0, W, H);

      // Gentle sakura petals
      for (var i = 0; i < petals.length; i++) {
        var p = petals[i];
        p.y += p.vy * dt;
        p.x += p.vx * dt;
        p.phase += p.swayFreq * dt;
        p.rot += p.rotSpeed * dt;
        p.tilt += p.tiltSpeed * dt;

        var drawX = p.x + Math.sin(p.phase) * p.swayAmp;
        if (p.y > H + 30 || p.x < -80 || p.x > W + 80) {
          petals[i] = createPetal(false);
          continue;
        }
        drawPetal(p, drawX);
      }

      // Rare soft fireflies / pollen
      for (var j = 0; j < fireflies.length; j++) {
        var f = fireflies[j];
        f.x += f.vx * dt + Math.sin(f.phase * 0.7) * 2.5 * dt;
        f.y += f.vy * dt;
        f.phase += f.pulseSpeed * dt;

        if (f.y < -20 || f.x < -20 || f.x > W + 20) {
          f.x = rand(0, W);
          f.y = H + rand(10, 40);
        }

        var glow = (Math.sin(f.phase) * 0.5 + 0.5) * f.maxAlpha;
        if (glow < 0.02) continue;

        var rad = f.r * 5.2;
        var grad = ctx.createRadialGradient(f.x, f.y, 0, f.x, f.y, rad);
        grad.addColorStop(0, 'rgba(' + f.rgb + ',' + glow.toFixed(3) + ')');
        grad.addColorStop(0.35, 'rgba(' + f.rgb + ',' + (glow * 0.35).toFixed(3) + ')');
        grad.addColorStop(1, 'rgba(' + f.rgb + ',0)');
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(f.x, f.y, rad, 0, Math.PI * 2);
        ctx.fill();
      }

      rafId = requestAnimationFrame(frame);
    }

    var resizeTimer = 0;
    window.addEventListener('resize', function () {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(resize, 120);
    }, { passive: true });

    document.addEventListener('visibilitychange', function () {
      paused = document.hidden;
      if (!paused) {
        last = performance.now();
        cancelAnimationFrame(rafId);
        rafId = requestAnimationFrame(frame);
      }
    });

    resize();
    rafId = requestAnimationFrame(frame);
  }

  if (document.body) {
    init();
  } else {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  }
})();
