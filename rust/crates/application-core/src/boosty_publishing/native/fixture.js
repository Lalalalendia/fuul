document.body.innerHTML = `
<input data-test-id="TITLE" maxlength="30">
<div data-test-id="ACCESSLEVELS:root">
  <label><input type="radio" name="access" checked>Открыт для всех</label>
  <label><input type="radio" name="access">Только подписчики</label>
</div>
<div data-test-id="SUBSCRIPTIONLEVELSSELECT:root">
  <button role="listbox" aria-controls="levels" aria-expanded="false">Базовый</button>
</div>
<div id="levels" role="menu" hidden>
  <button role="option" data-id="basic">Базовый<br>100 ₽</button>
  <button role="option" data-id="premium">Премиум<br>200 ₽</button>
</div>
<div data-test-id="RICHEDITOR:EDITOR_JS">
  <div class="codex-editor__redactor">
    <div class="ce-block"><div class="ce-paragraph" contenteditable="true" style="min-height:24px"></div></div>
  </div>
</div>`;
const levelBox = document.querySelector('[role=listbox]');
const levelMenu = document.getElementById('levels');
const showLevels = show => {
  levelMenu.hidden = !show;
  levelBox.setAttribute('aria-expanded', String(show));
};
levelBox.addEventListener('click', () => showLevels(levelMenu.hidden));
levelBox.addEventListener('keydown', e => {
  if (e.key === 'Escape') showLevels(false);
});
levelMenu.addEventListener('click', e => {
  const option = e.target.closest('[role=option]');
  if (!option) return;
  levelBox.textContent = option.innerText.split('\n')[0];
  showLevels(false);
});
const redactor = document.querySelector('.codex-editor__redactor');
redactor.addEventListener('keydown', e => {
  if (e.key !== 'Enter' || !e.target.matches('.ce-paragraph')) return;
  e.preventDefault();
  const block = document.createElement('div');
  block.className = 'ce-block';
  const para = document.createElement('div');
  para.className = 'ce-paragraph';
  para.contentEditable = 'true';
  para.style.minHeight = '24px';
  block.append(para);
  redactor.append(block);
  para.focus();
});
return true;
