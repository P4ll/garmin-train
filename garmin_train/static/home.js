const notify = document.getElementById('notify');
if ('Notification' in window && window.isSecureContext && Notification.permission !== 'denied') {
  const updateLabel = () => {
    notify.hidden = false;
    notify.textContent = localStorage.getItem('reminders') ?
      'Выключить напоминания' : 'Включить напоминания';
  };
  function remind() {
    if (Notification.permission !== 'granted' || !localStorage.getItem('reminders')) return;
    const due = document.querySelector('[data-due]');
    const review = document.querySelector('[data-review]');
    if (!due && !review) return;
    const key = [new Date().toDateString(), !!due, review?.querySelector('a').pathname].join(':');
    if (localStorage.getItem('last-reminder') === key) return;
    const body = [due && 'Сегодня тренировка по плану.', review && 'Есть подходы для проверки.'].filter(Boolean).join(' ');
    try {
      new Notification('garmin-train', { body, tag: 'daily' });
      localStorage.setItem('last-reminder', key);
    } catch {
      notify.textContent = body;
    }
  }
  notify.addEventListener('click', async () => {
    if (localStorage.getItem('reminders')) localStorage.removeItem('reminders');
    else if (await Notification.requestPermission() === 'granted') localStorage.setItem('reminders', '1');
    else {
      notify.textContent = 'Браузер не разрешил уведомления';
      return;
    }
    updateLabel();
    remind();
  });
  updateLabel();
  remind();
}
const syncForm = document.querySelector('[data-auto-sync]');
if (syncForm) {
  const data = new FormData(syncForm);
  const statusLine = document.querySelector('.sync-status');
  const original = statusLine.textContent;
  const button = syncForm.querySelector('button');
  data.set('auto', '1');
  button.disabled = true;
  statusLine.textContent = 'Проверяем обновления Garmin…';
  fetch(syncForm.action, { method: 'POST', body: data }).then(async response => {
    if (response.status === 204) statusLine.textContent = original;
    else if (response.ok && (await response.json()).refresh) location.reload();
    else statusLine.textContent = 'Не удалось обновить журнал. Попробуй вручную.';
  }).catch(() => {
    statusLine.textContent = 'Нет связи с приложением. Записи не обновлены.';
  }).finally(() => { button.disabled = false; });
}
