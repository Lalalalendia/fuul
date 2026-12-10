document.body.innerHTML = `
<input data-test-id="TITLE" maxlength="30">
<div data-test-id="ACCESSLEVELS:root">
  <label><input type="radio" name="access" checked>Открыт для всех</label>
  <label><input type="radio" name="access">Только подписчики</label>
</div>
<div data-test-id="RICHEDITOR:EDITOR_JS">
  <div class="codex-editor__redactor">
    <div class="ce-block"><div class="ce-paragraph" contenteditable="true" style="min-height:24px"></div></div>
  </div>
</div>`;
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
