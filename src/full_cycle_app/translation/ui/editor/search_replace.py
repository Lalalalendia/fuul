from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)
from full_cycle_app.translation.text_replace import TextReplaceOptions

class _SearchReplaceDialog(QDialog):
    def __init__(self, editor: "TranslatedChapterEditorDialog"):
        # Создаёт немодальный поиск/замену с текущей главой и всей книгой в качестве scope.
        super().__init__(editor)
        self._editor = editor
        self.setWindowTitle("Поиск и массовая замена")
        self.resize(620, 460)
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        root = QVBoxLayout(self)

        search_row = QHBoxLayout()
        search_row.addWidget(QLabel("Найти:"))
        self.search_edit = QLineEdit()
        self.search_edit.setClearButtonEnabled(True)
        search_row.addWidget(self.search_edit, 1)
        root.addLayout(search_row)

        replace_row = QHBoxLayout()
        replace_row.addWidget(QLabel("Заменить на:"))
        self.replace_edit = QLineEdit()
        self.replace_edit.setClearButtonEnabled(True)
        replace_row.addWidget(self.replace_edit, 1)
        root.addLayout(replace_row)

        options_row = QHBoxLayout()
        self.scope_combo = QComboBox()
        self.scope_combo.addItems(["Текущая глава", "Вся книга"])
        self.case_check = QCheckBox("Учитывать регистр")
        self.word_check = QCheckBox("Целое слово")
        self.regex_check = QCheckBox("Regex")
        options_row.addWidget(QLabel("Область:"))
        options_row.addWidget(self.scope_combo)
        options_row.addWidget(self.case_check)
        options_row.addWidget(self.word_check)
        options_row.addWidget(self.regex_check)
        options_row.addStretch(1)
        root.addLayout(options_row)

        actions = QHBoxLayout()
        self.find_all_button = QPushButton("🔎 Найти все")
        self.replace_all_button = QPushButton("🔁 Заменить все")
        self.close_button = QPushButton("Закрыть")
        self.find_all_button.clicked.connect(self._find_all)
        self.replace_all_button.clicked.connect(self._replace_all)
        self.close_button.clicked.connect(self.close)
        actions.addWidget(self.find_all_button)
        actions.addWidget(self.replace_all_button)
        actions.addStretch(1)
        actions.addWidget(self.close_button)
        root.addLayout(actions)

        self.summary_label = QLabel("Введите текст для поиска")
        self.summary_label.setWordWrap(True)
        root.addWidget(self.summary_label)
        self.results_list = QListWidget()
        self.results_list.itemDoubleClicked.connect(self._open_result)
        root.addWidget(self.results_list, 1)
        self.search_edit.returnPressed.connect(self._find_all)

    def _options(self) -> TextReplaceOptions:
        # Собирает immutable options snapshot из контролов диалога.
        return TextReplaceOptions(
            search=self.search_edit.text(),
            replacement=self.replace_edit.text(),
            case_sensitive=self.case_check.isChecked(),
            whole_word=self.word_check.isChecked(),
            regex=self.regex_check.isChecked(),
        )

    def _find_all(self) -> None:
        # Выполняет поиск без записи в БД и показывает количество совпадений по главам.
        try:
            result = self._editor._search_translation_matches(
                self._options(),
                entire_book=self.scope_combo.currentText() == "Вся книга",
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Поиск", str(exc))
            return
        self.results_list.clear()
        total = 0
        for row in result:
            chapter_index = int(row.get("chapter_index") or 0)
            count = int(row.get("count") or 0)
            total += count
            item = QListWidgetItem(f"#{chapter_index} · {count} совп. · {row.get('chapter_title') or ''}")
            item.setData(Qt.ItemDataRole.UserRole, chapter_index)
            self.results_list.addItem(item)
        self.summary_label.setText(
            f"Найдено: {total} совпадений в {len(result)} главах"
            if result
            else "Совпадений нет"
        )

    def _replace_all(self) -> None:
        # Передаёт замену редактору, который различает preview текущей главы и transaction всей книги.
        options = self._options()
        entire_book = self.scope_combo.currentText() == "Вся книга"
        try:
            result = self._editor._replace_translation_matches(options, entire_book=entire_book)
        except ValueError as exc:
            QMessageBox.warning(self, "Замена", str(exc))
            return
        if result is None:
            return
        self._find_all()
        self.summary_label.setText(str(result))

    def _open_result(self, item: QListWidgetItem) -> None:
        # Переходит к главе из результата поиска, оставляя окно поиска открытым.
        chapter_index = int(item.data(Qt.ItemDataRole.UserRole) or 0)
        if chapter_index > 0:
            self._editor._request_select_chapter(chapter_index)


__all__ = [name for name in globals() if not name.startswith('__')]
