// Brand artwork served locally so checkout does not depend on third party CDNs.
const PaymentBrands = (() => {
  const brands = new Map([
    ['cryptobot', ['CryptoBot', 'svg']], ['funpay', ['FunPay', 'svg']],
    ['btc', ['Bitcoin', 'svg']], ['eth', ['Ethereum', 'svg']],
    ['usdt', ['USDT', 'svg']], ['ton', ['TON', 'svg']],
    ['ltc', ['Litecoin', 'svg']], ['trx', ['TRON', 'svg']], ['usdc', ['USDC', 'svg']]
  ]);

  function icon(id, labelled = false) {
    const item = brands.get(id);
    if (!item) return '';
    const [name, ext] = item;
    return `<img class="brand-logo brand-${id}" width="24" height="24"
      src="/static/payments/${id}.${ext}" alt="${labelled ? name : ''}" title="${name}">`;
  }

  function selected(id) {
    const row = document.querySelector('.chosen-brand');
    if (!row || !brands.has(id)) return;
    row.innerHTML = icon(id) + '<span>' + brands.get(id)[0] + '</span>';
  }

  function history(order) {
    const id = order.payment_method || (order.source === 'pay' ? 'cryptobot' : order.source);
    if (!brands.has(id)) return '';
    return `<span class="purchase-brand">${icon(id)}${brands.get(id)[0]}</span>`;
  }

  document.querySelectorAll('.payment-strip').forEach(row => {
    row.innerHTML = [...brands.keys()].map(id => icon(id, true)).join('');
  });
  return {icon, selected, history};
})();
