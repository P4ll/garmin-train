const question = document.getElementById('chat-question');
const examples = document.querySelector('.chat-examples');
if (examples && question) {
  examples.hidden = false;
  examples.addEventListener('click', ({ target }) => {
    if (!target.matches('button')) return;
    question.value = target.textContent;
    question.focus();
  });
  question.addEventListener('input', () => { examples.hidden = Boolean(question.value); });
}

const draftPrefix = (activity) => `garmin-train:editor:${activity}:`;
const savedActivity = document.querySelector('[data-saved-activity]')?.dataset.savedActivity;
if (savedActivity) {
  try {
    for (const key of Object.keys(localStorage)) {
      if (key.startsWith(draftPrefix(savedActivity))) localStorage.removeItem(key);
    }
  } catch { /* Local drafts are optional. */ }
}

const editor = document.querySelector('[data-edit-workout]');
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

  async function search(query) {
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
    timer = setTimeout(() => search(query), 120);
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
    const chosen = input;
    chosen.value = button.value;
    chosen.focus();
    closeResults();
    chosen.dispatchEvent(new Event('change', { bubbles: true }));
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

function setFields(row) {
  return row.querySelectorAll('[data-default]');
}

class WorkoutEditor {
  constructor(form) {
    this.form = form;
    this.groups = form.querySelectorAll('.editor-group');
    this.rows = form.querySelectorAll('[data-set]');
    this.fields = form.querySelectorAll('[data-default]');
    this.filter = form.querySelector('[data-doubt-filter]');
    this.draftStatus = form.querySelector('[data-draft-status]');
    this.key = `${draftPrefix(form.dataset.editWorkout)}${form.dataset.program}`;
    this.version = form.elements.version.value;
    this.program = Boolean(form.dataset.program);
  }

  setup() {
    const { form } = this;
    for (const control of form.querySelectorAll('[data-editor-tools], [data-bulk-editor], [data-row-check], [data-select-group], [data-use-suggestion], [data-copy-set]')) {
      control.hidden = false;
    }
    if (form.hasAttribute('data-submitted')) this.storeDraft();
    else this.restoreDraft();
    this.filterRows();
    this.filter.addEventListener('change', () => this.filterRows());
    form.addEventListener('input', ({ target, isComposing }) => {
      if (target.matches('[data-default]') && !isComposing && !target.options) this.storeDraft();
    });
    form.addEventListener('change', ({ target }) => {
      if (!target.matches('[data-default]')) return;
      this.storeDraft();
      if (target.options) this.filterRows();
    });
    form.addEventListener('click', (event) => this.handleClick(event));
    this.setupReview();
  }

  filterRows() {
    let doubtful = 0;
    for (const group of this.groups) {
      let visible = false;
      for (const row of group.querySelectorAll('[data-set]')) {
        const doubt = row.hasAttribute('data-doubtful') || (this.program && !setFields(row)[0].value);
        if (doubt) doubtful++;
        row.hidden = this.filter.checked && !doubt;
        if (row.hidden) row.querySelector('[data-select-set]').checked = false;
        else visible = true;
      }
      group.hidden = !visible;
    }
    this.form.querySelector('[data-doubt-count]').textContent = `(${doubtful})`;
    this.form.querySelector('[data-filter-empty]').hidden = !this.filter.checked || doubtful > 0;
  }

  change(field) {
    const before = field.dataset.before;
    let after = field.value.trim();
    if (field.name.startsWith('exercise-')) {
      if (!after) return;
      if (this.program) {
        if (after === '0') return;
        after = field.selectedOptions[0].textContent.trim();
      } else if (before.endsWith(` · ${after.toUpperCase()}`)) return;
    } else {
      if (after === '.') return;
      if (after === '-') after = '';
      const numeric = field.name.startsWith('reps-') ? /^\d+$/ : /^\d+(?:[.,]\d+)?$/;
      if (before && numeric.test(after) && Number(after.replace(',', '.')) === Number(before)) return;
    }
    if (after !== before) return `${before || '—'} → ${after || '—'}`;
  }

  highlightChanges() {
    for (const field of this.fields) field.classList.toggle('changed', Boolean(this.change(field)));
  }

  tellDraft(message) {
    if (this.draftStatus.textContent !== message) this.draftStatus.textContent = message;
  }

  storeDraft() {
    this.highlightChanges();
    const { key, version, fields } = this;
    const values = {};
    for (const field of fields) {
      if (field.value !== field.dataset.default) values[field.name] = field.value;
    }
    try {
      if (Object.keys(values).length) {
        localStorage.setItem(key, JSON.stringify({ version, values }));
        this.tellDraft('Черновик сохранён в этом браузере.');
      } else {
        localStorage.removeItem(key);
        this.tellDraft('');
      }
    } catch {
      this.tellDraft('Браузер не смог сохранить черновик.');
    }
  }

  restoreDraft() {
    const { key, version, fields } = this;
    try {
      const draft = JSON.parse(localStorage.getItem(key));
      if (draft?.version === version && draft.values) {
        for (const field of fields) {
          const value = draft.values[field.name];
          if (typeof value === 'string' && (!field.options || [...field.options].some((option) => option.value === value))) {
            field.value = value;
          }
        }
        this.tellDraft('Восстановлен черновик из этого браузера.');
      } else if (draft) {
        this.tellDraft('Старый черновик не восстановлен: тренировка или программа изменилась.');
      }
    } catch {
      this.tellDraft('Не удалось загрузить черновик из этого браузера.');
    }
    this.highlightChanges();
  }

  applyBulk() {
    const { form } = this;
    const bulkMessage = form.querySelector('[data-bulk-message]');
    const values = ['exercise', 'reps', 'weight'].map((name) => form.querySelector(`#bulk-${name}`).value.trim());
    const checked = form.querySelectorAll('[data-select-set]:checked');
    if (!values.some(Boolean) || !checked.length) {
      bulkMessage.textContent = 'Отметь подходы и заполни хотя бы одно поле.';
      return false;
    }
    for (const check of checked) {
      setFields(check.closest('[data-set]')).forEach((field, i) => {
        if (values[i]) field.value = values[i] === '-' && i ? '' : values[i];
      });
      check.checked = false;
    }
    bulkMessage.textContent = `Подходов обновлено в черновике: ${checked.length}.`;
    return true;
  }

  copySet(button) {
    const row = button.closest('[data-set]');
    const previous = setFields(this.rows[Number(row.dataset.set) - 2]);
    setFields(row).forEach((field, i) => {
      const source = previous[i];
      const useBefore = i === 0 ? !this.program && !source.value.trim() : source.value.trim() === '.';
      field.value = useBefore ? source.dataset.before : source.value;
    });
  }

  handleClick(event) {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.matches('[data-select-group]')) {
      const checks = [...button.closest('.editor-group').querySelectorAll('[data-set]:not([hidden]) [data-select-set]')];
      const select = checks.some((check) => !check.checked);
      for (const check of checks) check.checked = select;
    } else if (button.matches('[data-apply-bulk]')) {
      if (!this.applyBulk()) return;
    } else if (button.matches('[data-copy-set]')) {
      this.copySet(button);
    } else if (button.matches('[data-use-suggestion]')) {
      setFields(button.closest('[data-set]'))[0].value = button.dataset.useSuggestion;
    } else {
      return;
    }
    this.storeDraft();
    this.filterRows();
  }

  showReview(dialog) {
    const changes = dialog.querySelector('[data-change-list]');
    changes.replaceChildren();
    const labels = ['Упражнение', 'Повторы', 'Вес, кг'];
    for (const row of this.rows) {
      const edits = [];
      setFields(row).forEach((field, i) => {
        const difference = this.change(field);
        if (!difference) return;
        const line = document.createElement('li');
        line.textContent = `${labels[i]}: ${difference}`;
        edits.push(line);
      });
      if (edits.length) {
        const entry = document.createElement('li');
        const heading = document.createElement('strong');
        const list = document.createElement('ul');
        heading.textContent = `Подход № ${row.dataset.set}`;
        list.append(...edits);
        entry.append(heading, list);
        changes.append(entry);
      }
    }
    dialog.querySelector('[data-no-changes]').hidden = Boolean(changes.childElementCount);
    dialog.showModal();
  }

  setupReview() {
    const { form } = this;
    const dialog = document.querySelector('[data-review-dialog]');
    let confirmed = false;
    let submitter;
    form.addEventListener('submit', (event) => {
      if (confirmed || form.getAttribute('aria-busy') === 'true') return;
      event.preventDefault();
      submitter = event.submitter;
      this.showReview(dialog);
    });
    dialog.querySelector('[data-close-review]').addEventListener('click', () => dialog.close());
    dialog.querySelector('[data-confirm-review]').addEventListener('click', () => {
      dialog.close();
      this.storeDraft();
      confirmed = true;
      try {
        form.requestSubmit(submitter ?? undefined);
      } finally {
        confirmed = false;
      }
    });
  }
}

if (editor?.querySelector('[data-editor-tools]')) new WorkoutEditor(editor).setup();

for (const form of document.querySelectorAll('form[data-loading]')) {
  const button = form.querySelector('button[type=submit]');
  if (!button) continue;
  const label = button.querySelector('span') ?? button;
  const idle = label.textContent;
  form.addEventListener('submit', (event) => {
    if (event.defaultPrevented) return;
    if (form.getAttribute('aria-busy') === 'true') {
      event.preventDefault();
      return;
    }
    button.disabled = true;
    form.setAttribute('aria-busy', 'true');
    label.textContent = form.dataset.loading;
  });
  window.addEventListener('pageshow', () => {
    if (form.getAttribute('aria-busy') !== 'true') return;
    button.disabled = false;
    form.removeAttribute('aria-busy');
    label.textContent = idle;
  });
}
