for (const controls of document.querySelectorAll('.chart-controls')) {
  const chart = controls.closest('figure');
  const svg = chart.querySelector('svg');
  const marker = svg.querySelector('line');
  const points = svg.querySelectorAll('circle');
  const [previous, next] = controls.querySelectorAll('button');
  const value = chart.querySelector('output strong');
  const date = chart.querySelector('output time');
  const last = points.length - 1;
  let current = last;

  function inspect(index) {
    if (index === current || index < 0 || index > last) return;
    points[current].classList.remove('is-current');
    current = index;
    const point = points[index];
    point.classList.add('is-current');
    marker.setAttribute('x1', point.getAttribute('cx'));
    marker.setAttribute('x2', point.getAttribute('cx'));
    value.textContent = point.dataset.value;
    date.dateTime = point.dataset.day;
    date.textContent = point.dataset.day.split('-').reverse().join('.');
    previous.setAttribute('aria-disabled', String(index === 0));
    next.setAttribute('aria-disabled', String(index === last));
  }

  function inspectAt(event) {
    const bounds = svg.getBoundingClientRect();
    const x = (event.clientX - bounds.left) * svg.viewBox.baseVal.width / bounds.width;
    let left = 0, right = last;
    while (left < right) {
      const mid = Math.floor((left + right) / 2);
      if (x < (points[mid].cx.baseVal.value + points[mid + 1].cx.baseVal.value) / 2) right = mid;
      else left = mid + 1;
    }
    inspect(left);
  }

  svg.addEventListener('pointermove', inspectAt);
  svg.addEventListener('pointerdown', inspectAt);
  previous.addEventListener('click', () => inspect(current - 1));
  next.addEventListener('click', () => inspect(current + 1));
  controls.addEventListener('keydown', (event) => {
    const positions = { ArrowLeft: current - 1, ArrowRight: current + 1, Home: 0, End: last };
    if (!(event.key in positions)) return;
    event.preventDefault();
    inspect(positions[event.key]);
  });
  controls.hidden = false;
}
