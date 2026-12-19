(() => {
  const view = document.querySelector('.laptop-view');
  if (!view || !window.ResizeObserver || !CSS.supports('transform-style','preserve-3d')) return;
  const image = view.querySelector('img');
  const model = document.createElement('div');
  model.className = 'laptop-model';
  model.setAttribute('aria-hidden', 'true');
  for (const part of ['lid', 'base']) {
    const box = document.createElement('div');
    box.className = 'laptop-part laptop-' + part;
    box.innerHTML = '<span class="laptop-face"></span><span class="laptop-back"></span>';
    box.firstChild.append(image.cloneNode());
    if (part === 'lid') box.lastChild.textContent = 'SnowClient';
    for (const side of ['left', 'right', 'near', 'far']) {
      const edge = document.createElement('span');
      edge.className = 'laptop-edge laptop-' + side;
      box.append(edge);
    }
    model.append(box);
  }
  const initial = 14;
  let angle = initial;
  let drag;
  function turn(degrees) {
    angle = degrees;
    model.style.setProperty('--turn', angle + 'deg');
    view.setAttribute('aria-valuenow', Math.round((angle % 360 + 360) % 360) % 360);
  }
  function fit() {
    model.style.setProperty('--scale', view.clientWidth / 1752);
  }
  fit();
  new ResizeObserver(fit).observe(view);
  view.setAttribute('role','slider');
  view.setAttribute('aria-valuemin','0');
  view.setAttribute('aria-valuemax','359');
  view.setAttribute('aria-label',image.alt + '. Поворот в градусах');
  view.title = 'Перетащите для поворота. Двойной щелчок — исходный вид';
  view.tabIndex = 0;
  turn(initial);
  image.replaceWith(model);
  view.addEventListener('pointerdown', e => {
    if (e.button !== 0 || drag) return;
    view.setPointerCapture(e.pointerId);
    drag = {id:e.pointerId, x:e.clientX, start:angle};
  });
  view.addEventListener('pointermove', e => {
    if (e.pointerId === drag?.id) turn(drag.start + (e.clientX - drag.x) * 270 / view.clientWidth);
  });
  view.addEventListener('lostpointercapture', e => {
    if (e.pointerId === drag?.id) drag = null;
  });
  view.addEventListener('dblclick', () => turn(initial));
  view.addEventListener('keydown', e => {
    const keys = {ArrowLeft:angle-10, ArrowRight:angle+10, ArrowUp:angle+10, ArrowDown:angle-10, Home:0, End:359, Enter:initial};
    if (!Object.hasOwn(keys,e.key)) return;
    e.preventDefault();
    turn(keys[e.key]);
  });
})();


