const busyForm = document.querySelector('form[data-loading]');
if (busyForm) {
  const button = busyForm.querySelector('button[type=submit]');
  const label = button.querySelector('span');
  const idle = label.textContent;
  busyForm.addEventListener('submit', () => {
    button.disabled = true;
    busyForm.setAttribute('aria-busy', 'true');
    label.textContent = busyForm.dataset.loading;
  });
  window.addEventListener('pageshow', () => {
    button.disabled = false;
    busyForm.removeAttribute('aria-busy');
    label.textContent = idle;
  });
}

const editor = document.querySelector('[data-edit-workout]');
const bulk = editor?.querySelector('[data-bulk-editor]');
if (bulk) {
  bulk.hidden = false;
  for (const label of editor.querySelectorAll('[data-row-check]')) label.hidden = false;
  editor.querySelector('[data-apply-exercise]').addEventListener('click', () => {
    const exercise = editor.querySelector('#bulk-exercise').value.trim();
    const checked = editor.querySelectorAll('[data-select-set]:checked');
    const message = editor.querySelector('[data-bulk-message]');
    if (!exercise || !checked.length) {
      message.textContent = 'Выбери подходы и укажи упражнение.';
      return;
    }
    for (const checkbox of checked) {
      checkbox.closest('.edit-row').querySelector('[data-set-exercise]').value = exercise;
    }
    message.textContent = `Подходов изменено: ${checked.length}. Сохрани, чтобы отправить правки в Garmin.`;
  });
}
