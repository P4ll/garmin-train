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
      checkbox.closest('.edit-row').querySelector('[data-exercise-search]').value = exercise;
      checkbox.checked = false;
    }
    message.textContent = `Подходов изменено: ${checked.length}. Сохрани, чтобы отправить правки в Garmin.`;
  });
}

const results = editor?.querySelector('[data-exercise-results]');
if (results) {
  const status = results.querySelector('[data-search-status]');
  const options = results.querySelector('[data-search-options]');
  let input, timer, request;

  function closeResults() {
    clearTimeout(timer);
    request?.abort();
    results.hidden = true;
    input = null;
  }

  editor.addEventListener('input', ({ target, isComposing }) => {
    if (!target.matches('[data-exercise-search]') || isComposing) return;
    closeResults();
    const query = target.value.trim();
    if (!query) return;
    input = target;
    input.after(results);
    options.replaceChildren();
    results.scrollTop = 0;
    status.textContent = 'Поиск…';
    results.hidden = false;
    timer = setTimeout(async () => {
      request = new AbortController();
      const { signal } = request;
      try {
        const response = await fetch(`${results.dataset.exerciseResults}?${new URLSearchParams({ q: query })}`, { signal });
        if (!response.ok) throw new Error(response.statusText);
        const { matches, more } = await response.json();
        if (signal.aborted) return;
        status.textContent = !matches.length ? 'Ничего не найдено. Попробуй другое название.' :
          more ? 'Первые 12 результатов. Уточни запрос, если нужного нет.' : '';
        for (const { name, code, aliases, value } of matches) {
          const button = document.createElement('button');
          const detail = document.createElement('small');
          button.type = 'button';
          button.value = value;
          button.textContent = name;
          detail.textContent = aliases ? `${aliases} · ${code}` : code;
          button.append(detail);
          options.append(button);
        }
      } catch {
        if (!signal.aborted) status.textContent = 'Не удалось загрузить каталог. Введи запрос ещё раз.';
      }
    }, 120);
  });

  editor.addEventListener('focusout', ({ relatedTarget }) => {
    if (input && relatedTarget !== input && !results.contains(relatedTarget)) closeResults();
  });
  results.addEventListener('pointerdown', (event) => {
    if (event.target.closest('button')) event.preventDefault();
  });
  results.addEventListener('click', (event) => {
    const button = event.target.closest('button');
    if (!button || !input) return;
    input.value = button.value;
    input.focus();
    closeResults();
  });
  editor.addEventListener('keydown', (event) => {
    const { key, target, isComposing } = event;
    if (!input || isComposing || (target !== input && !options.contains(target))) return;
    if (key === 'Escape') {
      input.focus();
      closeResults();
    } else if (key === 'ArrowDown') {
      (target === input ? options.firstElementChild : target.nextElementSibling)?.focus();
    } else if (key === 'ArrowUp' && target !== input) {
      (target.previousElementSibling ?? input).focus();
    } else if (key !== 'Enter' || target !== input) {
      return;
    }
    event.preventDefault();
  });
}
