(() => {
  const version = new URLSearchParams(location.search).get('version');
  if (!['1.21.11','26.4'].includes(version)) return;
  const preorder = version === '26.4';
  const root = document.querySelector('#snow-detail');
  root.hidden = false;
  document.body.classList.add('snow-product');
  document.querySelectorAll('a[href^="#"]').forEach(a => {
    if (['#pricing','#faq','#start','#spring-features'].includes(a.hash)) a.href = '/' + a.hash;
  });
  document.title = root.querySelector('h1').textContent = 'SnowClient ' + version;
  const shots = [
    ['clickgui','ClickGUI · Настройки модулей'],
    ['world','Игровой мир · Интерфейс HUD']
  ];
  if (preorder) shots.push(['chams','Chams · Подсветка игроков'],['chams2','Chams · Второй ракурс']);
  const thumbs = root.querySelector('#snow-thumbs');
  const preview = root.querySelector('#snow-preview');
  const viewer = root.querySelector('dialog');
  let active = 0;
  function show(index) {
    active = (index + shots.length) % shots.length;
    const [file,label] = shots[active];
    for (const img of root.querySelectorAll('#snow-preview img,dialog img')) {
      img.src = '/static/' + (preorder ? '26.4.1' : version) + file + '.png';
      img.alt = label;
    }
    [...thumbs.children].forEach((btn,i) => btn.setAttribute('aria-pressed', i === active));
    root.querySelector('#snow-caption').textContent = (active+1) + ' / ' + shots.length + '　' + label;
  }
  shots.forEach(([file,label],i) => {
    const btn = document.createElement('button');
    const img = new Image();
    img.src = '/static/' + (preorder ? '26.4.1' : version) + file + '.png';
    img.alt = label;
    btn.append(img);
    btn.onclick = () => show(i);
    thumbs.append(btn);
  });
  show(0);
  preview.onclick = () => viewer.showModal();
  viewer.onclick = () => viewer.close();
  viewer.onkeydown = e => {
    if (e.key === 'ArrowLeft') show(active-1);
    if (e.key === 'ArrowRight') show(active+1);
  };
  const order = root.querySelector('.snow-order');
  let chosen, plans, request = 0;
  async function renderOrder() {
    const id = ++request;
    let data;
    if (preorder) {
      try {
        data = await api('/api/preorders/26.4');
        if (id !== request) return;
      } catch (e) {
        if (id !== request) return;
        order.innerHTML = '<p>Не удалось загрузить тарифы.</p><button class="snow-action">Повторить</button>';
        order.querySelector('button').onclick = renderOrder;
        return;
      }
      if (data.owned) {
        order.innerHTML = '<h2>Заказ оформлен</h2><p></p><a class="snow-action" href="/cabinet">Перейти в кабинет →</a>';
        order.querySelector('p').textContent = data.plans.find(p => p.id === data.owned)?.title;
        return;
      }
      const labels = {'264-month':'30 дней', '264-life':'Навсегда', '264-early':'Ранний доступ'};
      plans = data.plans.map(p => ({id:p.slug, price:p.price, disabled:p.disabled, duration:{ru:labels[p.slug]}}));
    } else plans = CONFIG.pricing.plans;
    chosen = plans.find(p => p.id === chosen?.id && !p.disabled) || plans[0];
    order.innerHTML = '<h2></h2><p></p><div id="snow-plans"></div><p class="snow-note"></p><button class="snow-action"></button>';
    order.querySelector('h2').textContent = preorder ? 'Предзаказ 26.4' : 'Срок подписки';
    order.querySelector('p').textContent = !preorder ? 'Все модули входят в каждый тариф.'
      : data.sale ? 'Навсегда за 699 ₽ до 11 января включительно. С 12 января 2027, 00:00 МСК — 799 ₽.' : 'Выбери срок подписки или ранний доступ.';
    const buy = order.querySelector('.snow-action');
    const list = order.querySelector('#snow-plans');
    function select(plan) {
      chosen = plan;
      [...list.children].forEach((btn,i) => btn.setAttribute('aria-pressed', plans[i] === chosen));
      const early = plan.id === '264-early';
      buy.textContent = (preorder && !early ? 'Предзаказ за ' : 'Купить за ') + chosen.price + ' ₽';
      const note = order.querySelector('.snow-note');
      note.textContent = !preorder ? '' : early ? 'Доступ сразу после оплаты и навсегда.'
        : (plan.id === '264-month' ? '30 дней с даты релиза.' : 'Бессрочный доступ с даты релиза.')
          + (plans[2].disabled ? ' Ранний доступ открывает версию сразу и навсегда. Продажи раннего доступа пока закрыты.' : ' Ранний доступ открывает версию сразу и навсегда.');
    }
    for (const plan of plans) {
      const btn = document.createElement('button');
      btn.disabled = !!plan.disabled;
      btn.textContent = plan.duration[currentLang] || plan.duration.ru;
      const price = document.createElement('b');
      if (plan.id === '264-life' && data.sale) price.innerHTML = '<s>799 ₽</s> ';
      price.append(plan.price + ' ₽');
      btn.append(price);
      btn.onclick = () => select(plan);
      list.append(btn);
    }
    select(chosen);
    buy.onclick = () => {
      if (preorder && !currentUser) return openAuth('login');
      openPaymentModal(chosen.id, plans.filter(p => !p.disabled));
    };
    if (!preorder) order.insertAdjacentHTML('beforeend','<a class="snow-key" href="/cabinet#keys">Активировать ключ ↗</a>');
  }
  renderOrder();
  if (preorder) window.addEventListener('sessionchange', renderOrder);
  else window.addEventListener('pricingchange', renderOrder);
})();
