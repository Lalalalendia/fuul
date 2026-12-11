document.body.innerHTML = `
<input data-test-id="TITLE" maxlength="30">
<div data-test-id="ACCESSLEVELS:root">
  <label><input type="radio" name="access" checked>Открыт для всех</label>
  <label><input type="radio" name="access">Только подписчики</label>
  <label><input type="radio" name="access">Подписчики или разовая оплата</label>
  <label><input type="radio" name="access">Только разовая оплата</label>
</div>
<div data-test-id="SUBSCRIPTIONLEVELSSELECT:root">
  <button role="listbox" aria-controls="levels" aria-expanded="false">Базовый</button>
</div>
<div id="levels" role="menu" hidden>
  <button role="option" data-id="basic">Базовый<br>100 ₽</button>
  <button role="option" data-id="premium">Премиум<br>200 ₽</button>
</div>
<input placeholder="Введите теги" maxlength="40">
<div id="tag-chips"></div>
<div data-test-id="COMMON_DATENOWORDEFERREDSELECTOR:ROOT">
  <button id="date-toggle">СЕЙЧАС</button>
  <div id="calendar" hidden>
    <button class="react-calendar__navigation__prev-button">←</button>
    <button class="react-calendar__navigation__label">ЯНВАРЬ 2027</button>
    <button class="react-calendar__navigation__next-button">→</button>
    <button id="date-day" aria-label="10 января 2027">10</button>
    <button id="hour" role="listbox" aria-controls="hours" aria-expanded="false">12</button>
    <button id="minute" role="listbox" aria-controls="minutes" aria-expanded="false">00</button>
    <button id="date-apply">ПРИМЕНИТЬ</button>
  </div>
</div>
<div id="hours" role="menu" hidden><button role="option">18</button></div>
<div id="minutes" role="menu" hidden><button role="option">05</button></div>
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
const tagInput = document.querySelector('input[placeholder*="теги"]');
tagInput.addEventListener('keydown', e => {
  if (e.key !== 'Enter') return;
  e.preventDefault();
  document.getElementById('tag-chips').textContent = tagInput.value;
  tagInput.value = '';
});
const calendar = document.getElementById('calendar');
const toggle = document.getElementById('date-toggle');
const header = calendar.querySelector('.react-calendar__navigation__label');
const day = document.getElementById('date-day');
const names = ['ЯНВАРЬ','ФЕВРАЛЬ'];
const genitive = ['января','февраля'];
let month = 0, selected = null;
toggle.addEventListener('click', () => { calendar.hidden = false; toggle.hidden = true; });
function moveMonth(delta) {
  month = Math.min(1, Math.max(0, month + delta));
  header.textContent = names[month] + ' 2027';
  day.setAttribute('aria-label', '10 ' + genitive[month] + ' 2027');
}
calendar.querySelector('.react-calendar__navigation__next-button').onclick = () => moveMonth(1);
calendar.querySelector('.react-calendar__navigation__prev-button').onclick = () => moveMonth(-1);
day.onclick = () => { selected = month; };
for (const [boxId, menuId] of [['hour','hours'],['minute','minutes']]) {
  const box = document.getElementById(boxId), menu = document.getElementById(menuId);
  box.onclick = () => { menu.hidden = false; box.setAttribute('aria-expanded','true'); };
  menu.onclick = e => {
    const option = e.target.closest('[role=option]');
    if (!option) return;
    box.textContent = option.innerText;
    menu.hidden = true;
    box.setAttribute('aria-expanded','false');
  };
}
document.getElementById('date-apply').onclick = () => {
  if (selected === null) return;
  const h = document.getElementById('hour').innerText;
  const m = document.getElementById('minute').innerText;
  toggle.textContent = '10.0' + (selected + 1) + '.2027, ' + h + ':' + m;
  calendar.hidden = true;
  toggle.hidden = false;
};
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
