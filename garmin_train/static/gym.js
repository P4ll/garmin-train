const player = document.querySelector('[data-player]');
const cards = [...player.querySelectorAll('[data-exercise]')];
const back = player.querySelector('[data-back]');
const next = player.querySelector('[data-next]');
const seconds = player.querySelector('[data-seconds]');
const timer = player.querySelector('[data-timer]');
const clock = player.querySelector('[data-time]');
let current = 0;
let interval;

function show(index) {
  current = index;
  cards.forEach((card, i) => { card.hidden = i !== current; });
  back.disabled = current === 0;
  next.disabled = current === cards.length - 1;
  seconds.value = cards[current].dataset.rest;
  if (!interval) clock.textContent = seconds.value === '0' ? 'Без отдыха' : 'Отдых';
}
back.addEventListener('click', () => show(current - 1));
next.addEventListener('click', () => show(current + 1));
for (const card of cards) {
  const input = card.querySelector('[data-alternative]');
  const heading = card.querySelector('h2');
  const original = heading.textContent;
  input.addEventListener('input', () => {
    const name = input.value.trim();
    heading.textContent = name || original;
    card.querySelector('[data-original]').hidden = Boolean(name);
    card.querySelector('[data-substitute]').hidden = !name;
  });
}
function stopTimer(message) {
  clearInterval(interval);
  interval = null;
  clock.textContent = message;
  timer.textContent = 'Начать отдых';
}
timer.addEventListener('click', () => {
  if (interval) return stopTimer('Отдых');
  if (!seconds.reportValidity() || !seconds.valueAsNumber) return;
  const until = Date.now() + seconds.valueAsNumber * 1000;
  timer.textContent = 'Остановить';
  const tick = () => {
    const left = Math.ceil((until - Date.now()) / 1000);
    if (left <= 0) return stopTimer('Отдых окончен');
    clock.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
  };
  tick();
  interval = setInterval(tick, 250);
});
show(0);
player.querySelector('[data-gym-controls]').hidden = false;
