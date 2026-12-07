const syncForm = document.querySelector('form[data-loading]');
if (syncForm) {
  const button = syncForm.querySelector('button');
  const label = button.querySelector('span');
  const idle = label.textContent;
  syncForm.addEventListener('submit', () => {
    button.disabled = true;
    syncForm.setAttribute('aria-busy', 'true');
    label.textContent = syncForm.dataset.loading;
  });
  window.addEventListener('pageshow', () => {
    button.disabled = false;
    syncForm.removeAttribute('aria-busy');
    label.textContent = idle;
  });
}
