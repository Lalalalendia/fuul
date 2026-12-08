from __future__ import annotations

from copy import deepcopy

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.sources.parsers.site_profiles import ChapterTitleRules, SiteParserProfile, SiteParserProfileStore


class ParserProfilesDialog(QDialog):
    def __init__(self, *, store: SiteParserProfileStore | None = None, parent=None, embedded: bool = False):
        # Создаёт редактор site profiles как окно или встроенную страницу общих настроек.
        super().__init__(parent)
        self._embedded = bool(embedded)
        if not self._embedded:
            self.setWindowTitle("Настройки профилей сайтов")
            self.resize(1120, 760)
        self._store = store or SiteParserProfileStore()
        self._profiles = self._store.load_profiles()
        self._title_rules = self._store.load_title_rules()
        self._current_row = -1
        self._loading = False
        self._build_ui()
        self._refresh_list(select_row=0 if self._profiles else -1)

    def _build_ui(self) -> None:
        # Строит список профилей слева и расширенные selector/URL настройки справа.
        root = QVBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, 1)

        left = QWidget()
        left_root = QVBoxLayout(left)
        self.profile_list = QListWidget()
        self.profile_list.currentRowChanged.connect(self._on_row_changed)
        left_root.addWidget(self.profile_list, 1)
        left_buttons = QHBoxLayout()
        self.add_button = QPushButton("➕")
        self.add_button.setToolTip("Добавить профиль")
        self.clone_button = QPushButton("⧉")
        self.clone_button.setToolTip("Клонировать выбранный профиль")
        self.delete_button = QPushButton("🗑")
        self.delete_button.setToolTip("Удалить выбранный профиль")
        self.add_button.clicked.connect(self._add_profile)
        self.clone_button.clicked.connect(self._clone_profile)
        self.delete_button.clicked.connect(self._delete_profile)
        left_buttons.addWidget(self.add_button)
        left_buttons.addWidget(self.clone_button)
        left_buttons.addWidget(self.delete_button)
        left_root.addLayout(left_buttons)
        splitter.addWidget(left)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        form_host = QWidget()
        form_root = QVBoxLayout(form_host)
        intro = QLabel(
            "Встроенные сайты теперь описаны отдельными Python-профилями и являются read-only здесь. "
            "Чтобы изменить такой сайт, правь src/full_cycle_app/sources/parsers/builtin_sites/site_<domain>.py. "
            "Через это окно можно добавлять только пользовательские/экспериментальные домены."
        )
        intro.setWordWrap(True)
        form_root.addWidget(intro)

        identity_group = QGroupBox("Сайт и URL")
        identity_form = QFormLayout(identity_group)
        self.enabled_check = QCheckBox("Использовать профиль вместо legacy fallback")
        self.name_edit = QLineEdit()
        self.domains_edit = QLineEdit()
        self.domains_edit.setPlaceholderText("example.com | mirror.example.com")
        self.book_id_regex_edit = QLineEdit()
        self.book_id_regex_edit.setPlaceholderText(r"например: /novel/(?P<id>\d+)")
        self.book_url_edit = QLineEdit()
        self.book_url_edit.setPlaceholderText("https://example.com/book/{id}.html")
        self.toc_url_edit = QLineEdit()
        self.toc_url_edit.setPlaceholderText("https://example.com/book/{id}/index.html; пусто = URL книги")
        identity_form.addRow("", self.enabled_check)
        identity_form.addRow("Название профиля:", self.name_edit)
        identity_form.addRow("Домены:", self.domains_edit)
        identity_form.addRow("Regex ID книги:", self.book_id_regex_edit)
        identity_form.addRow("URL книги:", self.book_url_edit)
        identity_form.addRow("URL оглавления:", self.toc_url_edit)
        form_root.addWidget(identity_group)

        toc_group = QGroupBox("Оглавление")
        toc_form = QFormLayout(toc_group)
        self.book_wait_edit = QLineEdit()
        self.toc_wait_edit = QLineEdit()
        self.toc_links_edit = QLineEdit()
        self.toc_expand_edit = QLineEdit()
        self.book_wait_edit.setPlaceholderText("h1 | .book-info")
        self.toc_wait_edit.setPlaceholderText(".catalog a | #allchapter a")
        self.toc_links_edit.setPlaceholderText(".catalog li a | #allchapter li a")
        self.toc_expand_edit.setPlaceholderText("a.show-all | #loadmore; пусто = не раскрывать")
        toc_form.addRow("Ждать на странице книги:", self.book_wait_edit)
        toc_form.addRow("Ждать на странице TOC:", self.toc_wait_edit)
        toc_form.addRow("Ссылки глав CSS:", self.toc_links_edit)
        toc_form.addRow("Раскрыть полный TOC CSS:", self.toc_expand_edit)
        form_root.addWidget(toc_group)

        chapter_group = QGroupBox("Страница главы")
        chapter_form = QFormLayout(chapter_group)
        self.title_css_edit = QLineEdit()
        self.content_css_edit = QLineEdit()
        self.next_css_edit = QLineEdit()
        self.remove_css_edit = QLineEdit()
        self.min_text_spin = QSpinBox()
        self.min_text_spin.setRange(0, 100000)
        self.max_pages_spin = QSpinBox()
        self.max_pages_spin.setRange(1, 900)
        self.title_css_edit.setPlaceholderText("h1 | .chapter-title")
        self.content_css_edit.setPlaceholderText("#content | .page-content")
        self.next_css_edit.setPlaceholderText("a.next | #next_url")
        self.remove_css_edit.setPlaceholderText("script | style | .ads")
        chapter_form.addRow("Название CSS:", self.title_css_edit)
        chapter_form.addRow("Текст CSS:", self.content_css_edit)
        chapter_form.addRow("Следующая страница CSS:", self.next_css_edit)
        chapter_form.addRow("Удалить CSS:", self.remove_css_edit)
        chapter_form.addRow("\u041f\u0440\u0435\u0434\u0443\u043f\u0440\u0435\u0436\u0434\u0430\u0442\u044c, \u0435\u0441\u043b\u0438 \u043a\u043e\u0440\u043e\u0447\u0435:", self.min_text_spin)
        chapter_form.addRow("Макс. страниц одной главы:", self.max_pages_spin)
        form_root.addWidget(chapter_group)

        title_rules_group = QGroupBox("Особые названия глав — глобальные правила")
        title_rules_form = QFormLayout(title_rules_group)
        self.title_rules_enabled_check = QCheckBox("Искать бонусные, дополнительные, sponsor и служебные главы")
        title_rules_form.addRow("", self.title_rules_enabled_check)
        self.title_brackets_edit = QLineEdit()
        self.title_brackets_edit.setPlaceholderText("() | （） | [] | 【】 | 《》 | 「」")
        title_rules_form.addRow("Скобки / кавычки:", self.title_brackets_edit)
        self.title_rule_edits: dict[tuple[str, str], QLineEdit] = {}
        category_labels = {
            "sponsor_bonus": "За поддержку",
            "bonus": "Бонус",
            "extra_update": "Доп. глава",
            "side_story": "Side story",
            "suspicious": "Служебная?",
        }
        for category, label in category_labels.items():
            source_edit = QLineEdit()
            target_edit = QLineEdit()
            source_edit.setPlaceholderText("китайские маркеры через |")
            target_edit.setPlaceholderText("русские/латинские маркеры через |")
            self.title_rule_edits[(category, "source")] = source_edit
            self.title_rule_edits[(category, "target")] = target_edit
            title_rules_form.addRow(f"{label} · source:", source_edit)
            title_rules_form.addRow(f"{label} · target:", target_edit)
        rules_hint = QLabel("Скобки повышают диагностическую уверенность, но сами по себе не делают главу бонусной. Никакого автоматического пропуска при публикации нет.")
        rules_hint.setWordWrap(True)
        title_rules_form.addRow("", rules_hint)
        form_root.addWidget(title_rules_group)
        self._load_title_rules_form(self._title_rules)
        form_root.addStretch(1)
        scroll.setWidget(form_host)
        splitter.addWidget(scroll)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 7)

        bottom = QHBoxLayout()
        self.status_label = QLabel("")
        bottom.addWidget(self.status_label, 1)
        button_flags = QDialogButtonBox.StandardButton.Save
        if not self._embedded:
            button_flags |= QDialogButtonBox.StandardButton.Close
        buttons = QDialogButtonBox(button_flags)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("💾 Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Save).clicked.connect(self._save)
        if not self._embedded:
            buttons.button(QDialogButtonBox.StandardButton.Close).setText("Закрыть")
            buttons.rejected.connect(self.reject)
        bottom.addWidget(buttons)
        root.addLayout(bottom)

    def _refresh_list(self, *, select_row: int | None = None) -> None:
        # Обновляет подписи профилей и сохраняет выбранную строку.
        self._loading = True
        self.profile_list.clear()
        for profile in self._profiles:
            state = "✓" if profile.enabled else "○"
            domains = ", ".join(profile.domains) or "без домена"
            source = "[код] " if self._store.is_builtin_profile(profile) else ""
            self.profile_list.addItem(f"{state} {source}{profile.name} — {domains}")
        self._loading = False
        if select_row is not None and 0 <= int(select_row) < len(self._profiles):
            self.profile_list.setCurrentRow(int(select_row))
        elif not self._profiles:
            self._current_row = -1
            self._set_form_enabled(False)

    def _on_row_changed(self, row: int) -> None:
        # Сохраняет правки предыдущей строки в памяти и загружает новый профиль в форму.
        if self._loading:
            return
        if 0 <= self._current_row < len(self._profiles):
            previous = self._profiles[self._current_row]
            if not self._store.is_builtin_profile(previous):
                self._profiles[self._current_row] = self._profile_from_form()
        self._current_row = int(row)
        if 0 <= self._current_row < len(self._profiles):
            profile = self._profiles[self._current_row]
            self._load_profile(profile)
            builtin = self._store.is_builtin_profile(profile)
            self._set_form_enabled(True, read_only=builtin)
            if builtin:
                domain = profile.primary_domain
                module_name = self._store.builtin_module_name(domain)
                self.status_label.setText(f"Встроенный профиль: builtin_sites/{module_name}.py")
            else:
                self.status_label.setText("")
        else:
            self._set_form_enabled(False)

    def _load_profile(self, profile: SiteParserProfile) -> None:
        # Заполняет форму значениями выбранного профиля.
        self._loading = True
        self.enabled_check.setChecked(bool(profile.enabled))
        self.name_edit.setText(str(profile.name or ""))
        self.domains_edit.setText(_join_pipe(profile.domains))
        self.book_id_regex_edit.setText(str(profile.book_id_regex or ""))
        self.book_url_edit.setText(str(profile.book_url_template or ""))
        self.toc_url_edit.setText(str(profile.toc_url_template or ""))
        self.book_wait_edit.setText(_join_pipe(profile.book_wait_css))
        self.toc_wait_edit.setText(_join_pipe(profile.toc_wait_css))
        self.toc_links_edit.setText(_join_pipe(profile.toc_link_css))
        self.toc_expand_edit.setText(_join_pipe(profile.toc_expand_css))
        self.title_css_edit.setText(_join_pipe(profile.chapter_title_css))
        self.content_css_edit.setText(_join_pipe(profile.chapter_content_css))
        self.next_css_edit.setText(_join_pipe(profile.chapter_next_css))
        self.remove_css_edit.setText(_join_pipe(profile.chapter_remove_css))
        self.min_text_spin.setValue(int(profile.min_text_len))
        self.max_pages_spin.setValue(int(profile.max_pages))
        self._loading = False

    def _profile_from_form(self) -> SiteParserProfile:
        # Собирает текущую форму в профиль без записи на диск.
        return SiteParserProfile(
            name=self.name_edit.text().strip(),
            domains=_split_pipe(self.domains_edit.text()),
            enabled=self.enabled_check.isChecked(),
            book_id_regex=self.book_id_regex_edit.text().strip(),
            book_url_template=self.book_url_edit.text().strip(),
            toc_url_template=self.toc_url_edit.text().strip(),
            book_wait_css=_split_pipe(self.book_wait_edit.text()),
            toc_wait_css=_split_pipe(self.toc_wait_edit.text()),
            toc_link_css=_split_pipe(self.toc_links_edit.text()),
            toc_expand_css=_split_pipe(self.toc_expand_edit.text()),
            chapter_title_css=_split_pipe(self.title_css_edit.text()),
            chapter_content_css=_split_pipe(self.content_css_edit.text()),
            chapter_next_css=_split_pipe(self.next_css_edit.text()),
            chapter_remove_css=_split_pipe(self.remove_css_edit.text()),
            min_text_len=self.min_text_spin.value(),
            max_pages=self.max_pages_spin.value(),
        ).normalized()

    def _load_title_rules_form(self, rules: ChapterTitleRules) -> None:
        # Заполняет глобальные поля title detector сохранёнными двуязычными маркерами.
        normalized = rules.normalized()
        self.title_rules_enabled_check.setChecked(bool(normalized.enabled))
        self.title_brackets_edit.setText(_join_pipe(normalized.bracket_pairs))
        for key, edit in self.title_rule_edits.items():
            category, language = key
            edit.setText(_join_pipe(normalized.categories.get(category, {}).get(language, [])))

    def _title_rules_from_form(self) -> ChapterTitleRules:
        # Собирает глобальные правила особых названий из UI без автоматического изменения глав.
        categories: dict[str, dict[str, list[str]]] = {}
        for (category, language), edit in self.title_rule_edits.items():
            categories.setdefault(category, {})[language] = _split_pipe(edit.text())
        return ChapterTitleRules(
            enabled=self.title_rules_enabled_check.isChecked(),
            bracket_pairs=_split_pipe(self.title_brackets_edit.text()),
            categories=categories,
        ).normalized()

    def _set_form_enabled(self, enabled: bool, *, read_only: bool = False) -> None:
        # Встроенные профили можно смотреть, но менять их надо только в коде.
        editable = bool(enabled) and not bool(read_only)
        for widget in (
            self.enabled_check,
            self.name_edit,
            self.domains_edit,
            self.book_id_regex_edit,
            self.book_url_edit,
            self.toc_url_edit,
            self.book_wait_edit,
            self.toc_wait_edit,
            self.toc_links_edit,
            self.toc_expand_edit,
            self.title_css_edit,
            self.content_css_edit,
            self.next_css_edit,
            self.remove_css_edit,
            self.min_text_spin,
            self.max_pages_spin,
        ):
            widget.setEnabled(editable)

    def _add_profile(self) -> None:
        # Добавляет пустой профиль и сразу переводит фокус на него.
        if 0 <= self._current_row < len(self._profiles):
            self._profiles[self._current_row] = self._profile_from_form()
        self._profiles.append(SiteParserProfile(name="Новый профиль", domains=[], toc_expand_css=[]))
        self._refresh_list(select_row=len(self._profiles) - 1)

    def _clone_profile(self) -> None:
        # Клонирует выбранный профиль для быстрого создания похожего сайта.
        if not (0 <= self._current_row < len(self._profiles)):
            return
        self._profiles[self._current_row] = self._profile_from_form()
        clone = deepcopy(self._profiles[self._current_row])
        clone.name = f"{clone.name} — копия"
        clone.domains = []
        self._profiles.append(clone)
        self._refresh_list(select_row=len(self._profiles) - 1)

    def _delete_profile(self) -> None:
        # Удаляет выбранный профиль из редактируемого списка после подтверждения.
        if not (0 <= self._current_row < len(self._profiles)):
            return
        profile = self._profiles[self._current_row]
        if self._store.is_builtin_profile(profile):
            QMessageBox.information(
                self,
                "Встроенный профиль",
                "Этот профиль задаётся в коде и не удаляется из UI. Клонируй его, если нужен отдельный пользовательский профиль.",
            )
            return
        answer = QMessageBox.question(
            self,
            "Удалить профиль",
            f"Удалить профиль «{profile.name}»?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        row = self._current_row
        self._profiles.pop(row)
        self._current_row = -1
        self._refresh_list(select_row=min(row, len(self._profiles) - 1) if self._profiles else -1)

    def _save(self) -> None:
        # Валидирует все профили и сохраняет их одним атомарным JSON.
        if 0 <= self._current_row < len(self._profiles):
            current = self._profiles[self._current_row]
            if not self._store.is_builtin_profile(current):
                self._profiles[self._current_row] = self._profile_from_form()
        try:
            self._title_rules = self._title_rules_from_form()
            self._store.save_settings(self._profiles, self._title_rules)
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(self, "Профили парсера", str(exc))
            return
        custom_count = sum(1 for profile in self._profiles if not self._store.is_builtin_profile(profile))
        self.status_label.setText(f"Сохранено пользовательских профилей: {custom_count}")
        self._refresh_list(select_row=self._current_row)


def _split_pipe(value: str) -> list[str]:
    # Разбирает UI-строку selector1 | selector2 в список без пустых значений.
    result: list[str] = []
    for item in str(value or "").split("|"):
        text = item.strip()
        if text and text not in result:
            result.append(text)
    return result


def _join_pipe(values: list[str]) -> str:
    # Форматирует список селекторов в совместимую со старым parser UI строку.
    return " | ".join(str(value).strip() for value in values or [] if str(value).strip())
