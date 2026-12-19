const screens = document.querySelectorAll('.switches button');
screens.forEach((button,index) => {
  button.addEventListener('click', () => {
    const screen = document.getElementById('screen');
    screen.src = 'static/shot' + (index+1) + '.png';
    screen.alt = 'SnowClient — ' + (index+1);
    screens.forEach(item => item.setAttribute('aria-pressed',String(item===button)));
  });
});
