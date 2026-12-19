(() => {
  const player = document.querySelector('[data-player]');
  const work = player.querySelector('[data-work]');
  const cards = work.querySelectorAll('[data-exercise]');
  const rows = work.querySelectorAll('[data-set]');
  const goals = work.querySelectorAll('[data-goal]');
  const track = player.querySelector('[data-track]');
  const jump = player.querySelector('[data-jump]');
  const back = work.querySelector('[data-back]');
  const next = work.querySelector('[data-next]');
  const complete = work.querySelector('[data-complete]');
  const seconds = work.querySelector('[data-seconds]');
  const timer = work.querySelector('[data-timer]');
  const rest = player.querySelector('[data-resting]');
  const finish = player.querySelector('[data-finish]');
  const status = player.querySelector('[data-status]');
  let current = 0;
  let card = cards[0];

  function focusStep(section) {
    section.querySelector('h2').focus({ preventScroll: true });
    if (player.getBoundingClientRect().top < 0) player.scrollIntoView();
  }

  function updateRest() {
    timer.disabled = seconds.valueAsNumber === 0;
    timer.textContent = timer.disabled ? 'Без отдыха' : 'Начать отдых';
    if (seconds.validity.valid) card.dataset.rest = seconds.value;
  }

  function show(index) {
    status.textContent = '';
    finish.hidden = true;
    work.hidden = false;
    card.hidden = true;
    rows[current].removeAttribute('aria-current');
    goals[current].hidden = true;
    current = index;
    const row = rows[index];
    card = row.closest('[data-exercise]');
    card.hidden = false;
    goals[index].hidden = false;
    row.setAttribute('aria-current', 'step');
    const number = Number(card.dataset.number);
    jump.selectedIndex = number - 1;
    player.querySelector('[data-position]').textContent = number;
    track.querySelector('.current')?.classList.remove('current');
    track.children[number - 1].classList.add('current');
    card.querySelector('[data-label]').textContent = `Подход ${row.sectionRowIndex + 1} из ${card.querySelectorAll('[data-set]').length}`;
    const upcoming = cards[number];
    work.querySelector('[data-next-name]').textContent = upcoming ? `Далее: ${upcoming.querySelector('h2').textContent}` : '';
    back.disabled = index === 0;
    next.setAttribute('aria-label', index === rows.length - 1 ? 'Завершить просмотр' : 'Далее на один подход');
    complete.textContent = row.classList.contains('done') ? 'Снять отметку' : 'Подход выполнен';
    seconds.value = card.dataset.rest;
    updateRest();
  }

  function endWorkout() {
    const done = work.querySelectorAll('[data-set].done').length;
    work.hidden = true;
    finish.hidden = false;
    finish.querySelector('h2').textContent = done === rows.length ? 'Тренировка завершена' : 'Конец плана';
    finish.querySelector('[data-total]').textContent = `Отмечено подходов: ${done} из ${rows.length}`;
    focusStep(finish);
  }

  function move(index, delay = 0) {
    if (index === rows.length) return endWorkout();
    show(index);
    if (delay) startRest(delay);
    else focusStep(card);
  }

  back.addEventListener('click', () => move(current - 1));
  next.addEventListener('click', () => move(current + 1));
  complete.addEventListener('click', () => {
    const row = rows[current];
    if (row.classList.contains('done')) {
      row.classList.remove('done');
      row.cells[0].removeAttribute('aria-label');
      complete.textContent = 'Подход выполнен';
      return;
    }
    if (!seconds.reportValidity()) return;
    row.classList.add('done');
    row.cells[0].setAttribute('aria-label', `Подход ${row.sectionRowIndex + 1} выполнен`);
    let index = current + 1;
    while (index < rows.length && rows[index].classList.contains('done')) index++;
    move(index, seconds.valueAsNumber);
  });
  finish.querySelector('[data-return]').addEventListener('click', () => {
    const missing = Array.prototype.findIndex.call(rows, row => !row.classList.contains('done'));
    move(missing < 0 ? current : missing);
  });
  jump.addEventListener('change', () => move(Array.prototype.indexOf.call(rows, cards[jump.selectedIndex].querySelector('[data-set]'))));

  cards.forEach((exercise, index) => {
    exercise.hidden = true;
    const input = exercise.querySelector('[data-alternative]');
    const heading = exercise.querySelector('h2');
    const original = heading.textContent;
    input.addEventListener('input', () => {
      const name = input.value.trim();
      heading.textContent = name || original;
      jump.options[index].textContent = `${index + 1}. ${heading.textContent}`;
      for (const part of exercise.querySelectorAll('[data-original]')) part.hidden = Boolean(name);
      exercise.querySelector('[data-substitute]').hidden = !name;
    });
  });

  const clock = rest.querySelector('[data-time]');
  const arc = rest.querySelector('[data-arc]');
  let deadline, duration, timeout;
  const format = value => `${Math.floor(value / 60)}:${String(value % 60).padStart(2, '0')}`;

  function stopRest() {
    clearTimeout(timeout);
    rest.hidden = true;
    work.hidden = false;
    jump.disabled = false;
    status.textContent = 'Отдых окончен';
    focusStep(card);
  }

  function tick() {
    clearTimeout(timeout);
    const remaining = deadline - Date.now();
    if (remaining <= 0) return stopRest();
    const left = Math.ceil(remaining / 1000);
    clock.textContent = format(left);
    arc.setAttribute('stroke-dashoffset', 100 * (1 - left / duration));
    timeout = setTimeout(tick, remaining - (left - 1) * 1000);
  }

  function adjust(delta) {
    deadline += delta * 1000;
    duration += delta;
    rest.querySelector('[data-duration]').textContent = format(Math.max(0, duration));
    tick();
  }

  function startRest(value) {
    work.hidden = true;
    rest.hidden = false;
    jump.disabled = true;
    status.textContent = '';
    const label = card.querySelector('[data-label]').textContent;
    rest.querySelector('[data-upcoming]').textContent = `${card.querySelector('h2').textContent} · ${label}`;
    rest.querySelector('[data-preview]').textContent = card.querySelector('[data-substitute]').hidden
      ? goals[current].querySelector('.gym-load').textContent.trim() : 'Временная замена';
    deadline = Date.now();
    duration = 0;
    adjust(value);
    focusStep(rest);
  }

  seconds.addEventListener('input', updateRest);
  timer.addEventListener('click', () => {
    if (seconds.reportValidity()) startRest(seconds.valueAsNumber);
  });
  for (const button of rest.querySelectorAll('[data-adjust]')) {
    button.addEventListener('click', () => adjust(Number(button.dataset.adjust)));
  }
  rest.querySelector('[data-skip]').addEventListener('click', stopRest);
  show(0);
  for (const item of player.querySelectorAll('[data-js]')) item.hidden = false;

  const watch = document.getElementById('watch');
  if (watch && location.hash === '#watch') {
    watch.open = true;
    watch.scrollIntoView();
  }
})();
