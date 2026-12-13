(() => {
  const form = document.querySelector('[data-program-builder]');
  if (!form) return;

  const list = form.querySelector('[data-exercises]');
  const add = form.querySelector('[data-add]');
  const save = form.querySelector('[data-save]');
  const orderStatus = form.querySelector('[data-order-status]');
  const exerciseTemplate = document.querySelector('[data-exercise-template]');
  const setTemplate = document.querySelector('[data-set-template]');
  const dialog = document.querySelector('[data-search-dialog]');
  const query = dialog.querySelector('[data-query]');
  const searchStatus = dialog.querySelector('[data-search-status]');
  const results = dialog.querySelector('[data-search-results]');
  const custom = dialog.querySelector('[data-custom]');
  let replacement, timer, search, dragged, dropTarget, insertAfter;

  function refreshSets(card) {
    const count = card.querySelector('[data-set-count]');
    if (!count.validity.valid) return;
    const sets = card.querySelector('[data-sets]');
    while (sets.children.length > count.valueAsNumber) sets.lastElementChild.remove();
    while (sets.children.length < count.valueAsNumber) sets.append(setTemplate.content.cloneNode(true));
    Array.from(sets.children).forEach((set, index) => {
      const number = index + 1;
      set.querySelector('[data-set-number]').textContent = String(number);
      set.querySelector('[data-reps]').setAttribute('aria-label', `Подход ${number}: повторы`);
      set.querySelector('[data-weight]').setAttribute('aria-label', `Подход ${number}: вес, кг`);
    });
  }

  function refreshOrder(announcement) {
    Array.from(list.children).forEach((card, index) => {
      card.querySelector('[data-position]').textContent = String(index + 1).padStart(2, '0');
      card.querySelector('[data-move="up"]').setAttribute('aria-disabled', String(index === 0));
      card.querySelector('[data-move="down"]').setAttribute('aria-disabled', String(index === list.children.length - 1));
    });
    form.querySelector('[data-empty]').hidden = list.children.length > 0;
    add.disabled = list.children.length >= Number(form.dataset.maxExercises);
    save.disabled = list.children.length === 0;
    if (announcement) orderStatus.textContent = announcement;
  }

  function move(card, target, after) {
    if (card === target || (after ? target.nextElementSibling : target.previousElementSibling) === card) return;
    const focused = card.contains(document.activeElement) ? document.activeElement : null;
    list.insertBefore(card, after ? target.nextElementSibling : target);
    focused?.focus({ preventScroll: true });
    const name = card.querySelector('[data-exercise-name]').value;
    refreshOrder(`${name}: позиция ${Array.from(list.children).indexOf(card) + 1}.`);
  }

  function openSearch(card) {
    replacement = card;
    query.value = '';
    dialog.querySelector('[data-search-title]').textContent = card ? 'Заменить упражнение' : 'Добавить упражнение';
    dialog.showModal();
    resetQuery();
  }

  function choose(name, code) {
    const card = replacement || exerciseTemplate.content.firstElementChild.cloneNode(true);
    const nameInput = card.querySelector('[data-exercise-name]');
    const codeLabel = card.querySelector('[data-code]');
    nameInput.value = name;
    codeLabel.dataset.code = code;
    codeLabel.textContent = code === '-' ? 'Только название, без кода Garmin' : code;
    if (!replacement) {
      list.append(card);
      refreshSets(card);
      refreshOrder(`Добавлено упражнение: ${name}.`);
    }
    dialog.close();
    nameInput.focus();
  }

  function cancelSearch() {
    clearTimeout(timer);
    search?.abort();
    search = null;
  }

  async function searchCatalog(value) {
    const controller = new AbortController();
    search = controller;
    try {
      const url = new URL(dialog.dataset.searchUrl, window.location.href);
      url.searchParams.set('q', value);
      const response = await fetch(url, { signal: controller.signal });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const { matches, more } = await response.json();
      if (search !== controller) return;
      for (const { name, code } of matches) {
        const item = document.createElement('li');
        const button = document.createElement('button');
        const details = document.createElement('small');
        button.type = 'button';
        button.textContent = name || code;
        details.textContent = code;
        button.append(details);
        button.addEventListener('click', () => choose(name || code, code));
        item.append(button);
        results.append(item);
      }
      searchStatus.textContent = !matches.length ? 'Ничего не найдено.' : more ? 'Уточни запрос для других вариантов.' : '';
    } catch (error) {
      if (search === controller) searchStatus.textContent = 'Поиск не удался. Измени запрос или укажи своё название.';
    }
  }

  function resetQuery() {
    cancelSearch();
    const value = query.value.trim();
    results.replaceChildren();
    custom.hidden = !value;
    searchStatus.textContent = value ? 'Поиск в каталоге…' : 'Начни вводить название.';
    if (value) timer = setTimeout(() => searchCatalog(value), 180);
  }

  function markDrop(target, after) {
    if (target === dropTarget && after === insertAfter) return;
    dropTarget?.classList.remove('is-drop-after', 'is-drop-before');
    dropTarget = target;
    insertAfter = after;
    target?.classList.add(after ? 'is-drop-after' : 'is-drop-before');
  }

  add.addEventListener('click', () => openSearch(null));
  dialog.querySelector('[data-close-search]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', cancelSearch);
  query.addEventListener('input', resetQuery);
  custom.addEventListener('click', () => choose(query.value.trim(), '-'));
  list.addEventListener('click', (event) => {
    const card = event.target.closest('[data-exercise]');
    if (!card) return;
    if (event.target.closest('[data-replace]')) openSearch(card);
    if (event.target.closest('[data-remove]')) {
      const next = card.nextElementSibling || card.previousElementSibling;
      const name = card.querySelector('[data-exercise-name]').value;
      card.remove();
      refreshOrder(`Удалено упражнение: ${name}.`);
      (next?.querySelector('[data-remove]') || add).focus();
    }
    const button = event.target.closest('[data-move]');
    if (button && button.getAttribute('aria-disabled') !== 'true') {
      const down = button.dataset.move === 'down';
      move(card, down ? card.nextElementSibling : card.previousElementSibling, down);
    }
  });
  list.addEventListener('change', (event) => {
    if (event.target.matches('[data-set-count]')) refreshSets(event.target.closest('[data-exercise]'));
  });
  list.addEventListener('dragstart', (event) => {
    if (!event.target.matches('.programs-grip')) return;
    dragged = event.target.closest('[data-exercise]');
    event.dataTransfer.setData('text/plain', dragged.querySelector('[data-position]').textContent);
    event.dataTransfer.effectAllowed = 'move';
    dragged.classList.add('is-dragging');
  });
  list.addEventListener('dragover', (event) => {
    if (!dragged) return;
    const target = event.target.closest('[data-exercise]');
    if (!target || target === dragged) {
      markDrop(null);
      return;
    }
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
    const bounds = target.getBoundingClientRect();
    markDrop(target, event.clientY >= bounds.top + bounds.height / 2);
  });
  list.addEventListener('dragleave', (event) => {
    if (!list.contains(event.relatedTarget)) markDrop(null);
  });
  list.addEventListener('drop', (event) => {
    if (!dragged || !dropTarget) return;
    event.preventDefault();
    move(dragged, dropTarget, insertAfter);
  });
  list.addEventListener('dragend', () => {
    dragged?.classList.remove('is-dragging');
    dragged = null;
    markDrop(null);
  });
  form.addEventListener('submit', (event) => {
    if (!list.children.length) {
      event.preventDefault();
      add.focus();
      return;
    }
    form.querySelector('[data-payload]').value = JSON.stringify(Array.from(list.children, (card) => {
      refreshSets(card);
      return {
        name: card.querySelector('[data-exercise-name]').value,
        code: card.querySelector('[data-code]').dataset.code,
        rest: card.querySelector('[data-rest]').value,
        sets: Array.from(card.querySelector('[data-sets]').children, (set) => [
          set.querySelector('[data-reps]').value, set.querySelector('[data-weight]').value,
        ]),
      };
    }));
  });

  Array.from(list.children).forEach(refreshSets);
  refreshOrder();
  add.hidden = false;
  save.hidden = false;
})();
