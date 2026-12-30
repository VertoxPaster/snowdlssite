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
  const methods = CONFIG.payment?.methods || [];
  if (!methods.length) {
    order.innerHTML = '<h2>Способ оплаты</h2><p role="alert">Способы оплаты не загрузились. Обнови страницу.</p><button class="snow-action">Повторить</button>';
    order.querySelector('button').onclick = () => location.reload();
    return;
  }
  let planId, methodId = methods[0].id, request = 0;
  let account = currentUser?.id;

  async function renderOrder() {
    const id = ++request;
    let plans = CONFIG.pricing.plans;
    let sale = false;
    if (preorder) {
      try {
        const data = await api('/api/preorders/26.4');
        if (id !== request) return;
        if (data.owned) {
          order.innerHTML = '<h2>Заказ оформлен</h2><p></p><a class="snow-action" href="/cabinet">Перейти в кабинет</a>';
          order.querySelector('p').textContent = data.plans.find(p => p.id === data.owned)?.title;
          return;
        }
        sale = data.sale;
        const labels = {'264-month':'30 дней', '264-life':'Навсегда', '264-early':'Ранний доступ'};
        plans = data.plans.map(p => ({id:p.slug, price:p.price, disabled:p.disabled, duration:{ru:labels[p.slug]}}));
      } catch {
        if (id !== request) return;
        order.innerHTML = '<p>Не удалось загрузить тарифы.</p><button class="snow-action">Повторить</button>';
        order.querySelector('button').onclick = renderOrder;
        return;
      }
    }
    let chosen = plans.find(p => p.id === planId && !p.disabled) || plans[0];
    let promo = '', discount = 0, checking = false, paying = false;
    order.innerHTML = `
      <h2>${preorder ? 'Предзаказ 26.4' : 'Срок подписки'}</h2>
      <p class="snow-description">${sale ? 'С 12 января 2027, 00:00 МСК бессрочный доступ будет стоить 799 ₽.' : preorder ? 'Выбери срок или ранний доступ.' : 'Все модули входят в каждый тариф.'}</p>
      <div id="snow-plans" role="group" aria-label="Тариф"></div>
      <p class="snow-note"></p>
      <h3>Способ оплаты</h3>
      <div class="snow-methods" role="group" aria-label="Способ оплаты"></div>
      <form class="snow-promo">
        <input aria-label="Промокод" placeholder="Промокод" maxlength="24" autocomplete="off">
        <button type="submit">Применить</button>
      </form>
      <div class="snow-message" role="status"></div>
      <div class="snow-total">К оплате <strong aria-live="polite"></strong></div>
      <button class="snow-action" id="payContinueBtn" type="button"></button>
      ${preorder ? '' : '<a class="snow-fun" target="_blank" rel="noopener"><img src="/static/payments/funpay.png" width="20" height="20" alt="">Купить через FunPay</a><a class="snow-key" href="/cabinet#keys">Активировать ключ</a>'}`;
    const list = order.querySelector('#snow-plans');
    const ways = order.querySelector('.snow-methods');
    const buy = order.querySelector('#payContinueBtn');
    const form = order.querySelector('form');
    const input = form.querySelector('input');
    const apply = form.querySelector('button');
    const message = order.querySelector('.snow-message');
    const total = () => Math.max(1,Math.round(chosen.price * (100-discount)/100));
    function update() {
      const early = chosen.id === '264-early';
      [...list.children].forEach((btn,i) => {
        btn.disabled = paying || !!plans[i].disabled;
        btn.setAttribute('aria-pressed', plans[i] === chosen);
      });
      [...ways.children].forEach((btn,i) => {
        btn.disabled = paying;
        btn.setAttribute('aria-pressed', methods[i].id === methodId);
      });
      if (preorder) {
        const info = early ? 'Сразу после оплаты и навсегда.' : chosen.id === '264-month' ? '30 дней с даты релиза.' : 'Навсегда с даты релиза.';
        order.querySelector('.snow-note').textContent = info + (plans.find(p=>p.id === '264-early')?.disabled ? ' Продажи раннего доступа пока закрыты.' : '');
      } else {
        order.querySelector('.snow-fun').href = CONFIG.payment.redirectUrls[chosen.id] || CONFIG.payment.funpayUrl;
      }
      order.querySelector('.snow-total strong').textContent = total() + ' ₽';
      buy.textContent = paying ? 'Создаём счёт…' : preorder && !early ? 'Оформить предзаказ' : 'Купить';
      buy.disabled = checking || paying;
      apply.disabled = checking || paying || !input.value.trim();
      apply.textContent = checking ? 'Проверяем…' : promo ? 'Убрать' : 'Применить';
      input.disabled = paying || checking;
    }
    plans.forEach(plan => {
      const btn = document.createElement('button');
      btn.textContent = plan.duration[currentLang] || plan.duration.ru;
      const price = document.createElement('b');
      if (plan.id === '264-life' && sale) price.innerHTML = '<s>799 ₽</s> ';
      price.append(plan.price + ' ₽');
      btn.append(price);
      btn.onclick = () => { chosen = plan; planId = plan.id; update(); };
      list.append(btn);
    });
    methods.forEach(method => {
      const btn = document.createElement('button');
      if (typeof PaymentBrands !== 'undefined') btn.innerHTML = PaymentBrands.icon(method.id);
      btn.append(method.name);
      btn.onclick = () => { methodId = method.id; update(); };
      ways.append(btn);
    });
    input.oninput = () => {
      promo = ''; discount = 0;
      message.textContent = '';
      update();
    };
    form.onsubmit = async event => {
      event.preventDefault();
      if (checking || paying || !input.value.trim()) return;
      if (promo) { input.value = ''; input.oninput(); return; }
      if (!currentUser) return openAuth('login');
      checking = true;
      update();
      const code = input.value.trim();
      try {
        const result = await api('/api/orders/check-promo', {method:'POST',body:{code,planId:chosen.id}});
        if (result.valid && result.discount > 0) {
          promo = code;
          discount = Number(result.discount);
          message.textContent = 'Скидка по промокоду ' + discount + '%';
        } else message.textContent = result.message || 'Промокод недоступен';
      } catch (e) { message.textContent = e.message; }
      finally { checking = false; update(); }
    };
    buy.onclick = async () => {
      if (paying || checking) return;
      if (!currentUser) return openAuth('login');
      if (input.value.trim() && !promo) {
        message.textContent = 'Примени промокод или очисти поле.';
        input.focus();
        return;
      }
      paying = true;
      update();
      try {
        const result = await api('/api/payments/create', {method:'POST', body:{
          planId:chosen.id, method:methodId, promoCode:promo, expectedAmount:total()
        }});
        if (!result.payUrl) throw new Error(result.message || 'Не удалось создать счёт');
        watchPayment(result.orderId);
        location.assign(result.payUrl);
      } catch (e) {
        paying = false;
        update();
        if (e.status === 401) { handleExpired(); openAuth('login'); }
        else message.textContent = e.message;
      }
    };
    update();
  }
  renderOrder();
  window.addEventListener('sessionchange', () => {
    if (account === currentUser?.id) return;
    account = currentUser?.id;
    renderOrder();
  });
  window.addEventListener('pricingchange', () => { if (!preorder) renderOrder(); });
  window.addEventListener('pageshow', event => { if (event.persisted) renderOrder(); });
})();

