from __future__ import annotations

from PyQt6 import QtCore, QtGui
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.translation.gemini.api import config as api_config
from full_cycle_app.translation.api_keys import (
    is_valid_gemini_api_key,
    parse_gemini_api_key_text,
    gemini_api_key_kind,
)
from full_cycle_app.translation.gemini.utils.settings import SettingsManager
from full_cycle_app.translation.adaptive_spend import usable_gemini_keys
from full_cycle_app.translation.usage import estimate_key_capacity, format_usage_estimate
from full_cycle_app.translation.ai_studio_web import AI_STUDIO_MODELS, list_ai_studio_profiles
from full_cycle_app.ui.preferences import ui_preferences


def _parse_api_key_text(content: str) -> list[str]:
    # Возвращает только structurally valid Gemini/Google API keys из произвольной вставки.
    return list(parse_gemini_api_key_text(content).keys)


_API_DIALOG_STYLE = """
QDialog, QWidget {
    background-color: #2d2f33;
    color: #e6e6e6;
}
QTabWidget::pane {
    border: 1px solid #55585e;
    background: #2d2f33;
}
QTabBar::tab {
    background: #3a3d42;
    color: #e6e6e6;
    padding: 6px 12px;
    border: 1px solid #55585e;
}
QTabBar::tab:selected {
    background: #4a4e55;
}
QGroupBox {
    border: 1px solid #55585e;
    border-radius: 4px;
    margin-top: 9px;
    padding-top: 5px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 8px;
    padding: 0 4px;
}
QListWidget, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: #202226;
    color: #f0f0f0;
    border: 1px solid #55585e;
    selection-background-color: #515965;
}
QPushButton {
    background-color: #44484f;
    color: #f0f0f0;
    border: 1px solid #62666d;
    border-radius: 3px;
    padding: 5px 9px;
}
QPushButton:hover { background-color: #525760; }
QPushButton:pressed { background-color: #383c42; }
QPushButton:disabled { color: #8c8c8c; background-color: #35383d; }
QLabel, QCheckBox { background: transparent; }
"""


class KeyInputDialog(QDialog):
    def __init__(self, parent=None):
        # Создаёт компактный многострочный ввод Gemini API keys.
        super().__init__(parent)
        self.setWindowTitle("Добавить Gemini API keys")
        self.setStyleSheet(_API_DIALOG_STYLE)
        self.resize(560, 300)
        root = QVBoxLayout(self)
        root.addWidget(QLabel("Вставьте ключи или любой текст с ними — приложение найдёт AIza… и новые AQ.… authorization keys:"))
        self.edit = QPlainTextEdit()
        self.edit.setPlaceholderText("AIza...\nAQ....")
        root.addWidget(self.edit, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Добавить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def keys(self) -> list[str]:
        # Возвращает только валидные Gemini/Google API keys, мусор никогда не попадает в SettingsManager.
        return _parse_api_key_text(self.edit.toPlainText())

    def accept(self) -> None:
        # Не закрывает dialog, если пользователь вставил текст без единого корректного ключа.
        report = parse_gemini_api_key_text(self.edit.toPlainText())
        if not report.keys:
            QMessageBox.warning(
                self,
                "Некорректный API-ключ",
                "Корректных Gemini API-ключей не найдено.\n\n"
                "Ожидается Gemini key формата AIza… (39 символов) либо новый authorization key AQ.… .",
            )
            return
        super().accept()


class AiStudioTranslationSettingsDialog(QDialog):
    """Small direct-web settings dialog: one persistent Chrome profile and raw DB chapter text."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI Studio Web — перевод")
        self.setStyleSheet(_API_DIALOG_STYLE)
        self.resize(760, 560)
        root = QVBoxLayout(self)

        form = QFormLayout()
        self.profile_combo = QComboBox()
        self.profile_combo.setEditable(True)
        self.profile_combo.addItems(list_ai_studio_profiles())
        saved_profile = str(ui_preferences.get("ai_studio.profile", "Default") or "Default")
        if self.profile_combo.findText(saved_profile) < 0:
            self.profile_combo.addItem(saved_profile)
        self.profile_combo.setCurrentText(saved_profile)
        form.addRow("Chrome-профиль:", self.profile_combo)

        self.model_combo = QComboBox()
        self.model_combo.addItems(list(AI_STUDIO_MODELS))
        saved_model = str(ui_preferences.get("ai_studio.model", "Gemini 2.5 Pro") or "Gemini 2.5 Pro")
        if self.model_combo.findText(saved_model) >= 0:
            self.model_combo.setCurrentText(saved_model)
        form.addRow("Модель:", self.model_combo)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(60, 1800)
        self.timeout_spin.setSingleStep(30)
        self.timeout_spin.setSuffix(" с")
        self.timeout_spin.setValue(max(60, min(1800, ui_preferences.get_int("ai_studio.response_timeout", 600))))
        form.addRow("Макс. ожидание ответа:", self.timeout_spin)

        self.clear_turns_check = QCheckBox("Удалять сообщения главы после сохранения перевода")
        self.clear_turns_check.setChecked(ui_preferences.get_bool("ai_studio.clear_turns", True))
        form.addRow("Чат:", self.clear_turns_check)
        root.addLayout(form)

        hint = QLabel(
            "AI Studio откроется в отдельном persistent Chrome-профиле. При первом запуске войдите в Google прямо в открытом браузере. "
            "Каждая выбранная глава читается из SQLite, отправляется в чат и после готового ответа сразу сохраняется обратно в SQLite."
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        group = QGroupBox("System Instructions")
        group_layout = QVBoxLayout(group)
        self.system_instruction_edit = QPlainTextEdit()
        self.system_instruction_edit.setPlaceholderText(
            "Вставьте тот же системный промпт, который использовался в N21/AI Studio. Он устанавливается один раз на чат, а главы отправляются отдельными сообщениями."
        )
        self.system_instruction_edit.setPlainText(str(ui_preferences.get("ai_studio.system_instruction", "") or ""))
        group_layout.addWidget(self.system_instruction_edit, 1)
        root.addWidget(group, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Запустить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def accept(self) -> None:
        profile = self.profile_combo.currentText().strip() or "Default"
        system_instruction = self.system_instruction_edit.toPlainText().strip()
        if not system_instruction:
            QMessageBox.warning(
                self,
                "AI Studio Web",
                "System Instructions пусты. Для прямого режима укажите системный промпт перевода.",
            )
            return
        ui_preferences.update({
            "ai_studio.profile": profile,
            "ai_studio.model": self.model_combo.currentText(),
            "ai_studio.response_timeout": self.timeout_spin.value(),
            "ai_studio.clear_turns": self.clear_turns_check.isChecked(),
            "ai_studio.system_instruction": system_instruction,
        })
        super().accept()

    def get_options(self) -> dict:
        return {
            "profile_name": self.profile_combo.currentText().strip() or "Default",
            "model_name": self.model_combo.currentText(),
            "response_timeout": self.timeout_spin.value(),
            "clear_turns": self.clear_turns_check.isChecked(),
            "system_instruction": self.system_instruction_edit.toPlainText().strip(),
        }


class GeminiKeyPoolWidget(QWidget):
    REQUEST_COUNT_ROLE = QtCore.Qt.ItemDataRole.UserRole + 1
    active_keys_changed = QtCore.pyqtSignal()

    def __init__(self, *, settings_manager: SettingsManager, model_name: str, parent=None):
        # Строит application-style пул доступных и активных Gemini keys для одной сессии.
        super().__init__(parent)
        self.settings_manager = settings_manager
        self.provider_id = "gemini"
        self.current_model_name = model_name
        self.current_model_id = self._model_id(model_name)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        # Строит две панели ключей и центральные кнопки управления для управления translation provider.
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        provider = api_config.api_providers().get(self.provider_id, {})
        provider_name = str(provider.get("display_name") or "Google Gemini Free")
        self.available_group = QGroupBox(f"2. Доступные ключи ({provider_name})")
        available_layout = QVBoxLayout(self.available_group)
        self.key_count_label = QLabel("Ключи: 0 (✅ 0 / ❌ 0)")
        self.available_list = QListWidget()
        self.available_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.available_list.itemDoubleClicked.connect(lambda _item: self._move_selected_to_active())
        available_layout.addWidget(self.key_count_label)
        available_layout.addWidget(self.available_list, 1)
        root.addWidget(self.available_group, 1)

        controls = QWidget()
        controls_layout = QVBoxLayout(controls)
        controls_layout.setContentsMargins(0, 6, 0, 6)
        controls_layout.addStretch(1)
        self.add_selected_btn = QPushButton(">")
        self.remove_selected_btn = QPushButton("<")
        self.add_all_btn = QPushButton(">>")
        self.remove_all_btn = QPushButton("<<")
        for button in (self.add_selected_btn, self.remove_selected_btn, self.add_all_btn, self.remove_all_btn):
            button.setMinimumWidth(72)
            controls_layout.addWidget(button)
        controls_layout.addSpacing(6)
        self.add_btn = QPushButton("Добавить…")
        self.reset_btn = QPushButton("'Отбелить'…")
        self.exhaust_btn = QPushButton("'Покрасить'…")
        self.delete_btn = QPushButton("Удалить…")
        for button in (self.add_btn, self.reset_btn, self.exhaust_btn, self.delete_btn):
            button.setMinimumWidth(90)
            controls_layout.addWidget(button)
        controls_layout.addStretch(1)
        root.addWidget(controls)

        self.active_group = QGroupBox("3. Активные ключи для сессии")
        active_layout = QVBoxLayout(self.active_group)
        self.active_count_label = QLabel("Выбрано: 0")
        self.active_count_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
        self.active_list = QListWidget()
        self.active_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.active_list.itemDoubleClicked.connect(lambda _item: self._move_selected_to_available())
        active_layout.addWidget(self.active_count_label)
        active_layout.addWidget(self.active_list, 1)
        root.addWidget(self.active_group, 1)

        self.add_selected_btn.clicked.connect(self._move_selected_to_active)
        self.remove_selected_btn.clicked.connect(self._move_selected_to_available)
        self.add_all_btn.clicked.connect(self._move_all_active_to_session)
        self.remove_all_btn.clicked.connect(self._move_all_to_available)
        self.add_btn.clicked.connect(self._add_keys)
        self.reset_btn.clicked.connect(self._reset_selected_statuses)
        self.exhaust_btn.clicked.connect(self._exhaust_selected_statuses)
        self.delete_btn.clicked.connect(self._delete_selected_keys)

    def set_model(self, model_name: str) -> None:
        # Переключает модель и мгновенно пересчитывает RPD/status для обоих списков.
        self.current_model_name = str(model_name or "")
        self.current_model_id = self._model_id(self.current_model_name)
        self.refresh()

    def active_keys(self) -> list[str]:
        # Runtime получает только structural-valid keys, не отклонённые реальным Gemini provider auth.
        result = []
        for i in range(self.active_list.count()):
            key = str(self.active_list.item(i).data(QtCore.Qt.ItemDataRole.UserRole) or "")
            if not key or not is_valid_gemini_api_key(key):
                continue
            key_info = self.settings_manager.get_key_info(key)
            if key_info and not getattr(self.settings_manager, "is_key_auth_usable", lambda _info: True)(key_info):
                continue
            result.append(key)
        return result

    def refresh(self) -> None:
        # Перестраивает оба списка из SettingsManager, сохраняя текущий session selection.
        active_keys = set(self.active_keys())
        statuses = [item for item in self.settings_manager.load_key_statuses() if item.get("provider") == self.provider_id]
        known_keys = {
            str(item.get("key") or "")
            for item in statuses
            if item.get("key") and is_valid_gemini_api_key(item.get("key"))
            and getattr(self.settings_manager, "is_key_auth_usable", lambda _info: True)(item)
        }
        active_keys.intersection_update(known_keys)
        self.available_list.clear()
        self.active_list.clear()
        for key_info in statuses:
            key = str(key_info.get("key") or "")
            if not key:
                continue
            item = self._key_item(key_info)
            if key in active_keys:
                self.active_list.addItem(item)
            else:
                self.available_list.addItem(item)
        self._sort_available()
        self._update_counts(statuses)
        self.active_keys_changed.emit()

    def _model_id(self, model_name: str) -> str:
        # Возвращает provider model-id, используемый existing SettingsManager для RPD/status bookkeeping.
        config = api_config.all_models().get(str(model_name or ""), {})
        return str(config.get("id") or "")

    def _rpd_limit(self) -> int:
        # Возвращает дневной лимит выбранной Gemini-модели для текста «Попыток used/limit».
        config = api_config.all_models().get(self.current_model_name, {})
        try:
            return max(0, int(config.get("rpd", 0) or 0))
        except (TypeError, ValueError):
            return 0

    def _request_label(self, count: int) -> str:
        # Форматирует счётчик запросов в стиле старого KeyManagementWidget.
        used = max(0, int(count or 0))
        limit = self._rpd_limit()
        return f"Попыток: {used}/{limit}" if limit else f"Попыток: {used}"

    def _key_item(self, key_info: dict) -> QListWidgetItem:
        # Показывает формат credential, provider-auth state и model quota как независимые состояния.
        key = str(key_info.get("key") or "")
        count = self.settings_manager.get_request_count(key_info, self.current_model_id)
        short = f"…{key[-4:]}" if len(key) > 4 else key
        item = QListWidgetItem(f"{short} ({self._request_label(count)})")
        item.setData(QtCore.Qt.ItemDataRole.UserRole, key)
        item.setData(self.REQUEST_COUNT_ROLE, int(count or 0))
        kind = gemini_api_key_kind(key)
        if not kind:
            item.setText(f"{short} (⚠ неверный формат)")
            item.setForeground(QtGui.QColor("#FFB86C"))
            item.setToolTip("Не распознан как Gemini AIza… или AQ.… API key. Запись не используется.")
            return item
        kind_label = "AQ auth" if kind == "authorization" else "AIza standard"
        auth = getattr(self.settings_manager, "get_key_auth_status", lambda _info: {"state": "unverified"})(key_info)
        auth_state = str(auth.get("state") or "unverified")
        if auth_state == "rejected":
            reason = str(auth.get("reason") or "Gemini отклонил credential")
            item.setText(f"{short} (⛔ auth error · {kind_label})")
            item.setForeground(QtGui.QColor("#FF9B71"))
            item.setToolTip(f"Полный ключ: {key}\nТип: {kind_label}\nGemini отклонил credential.\n{reason}\nНажмите 'Отбелить', чтобы разрешить повторную проверку.")
            return item
        active_limit = self.settings_manager.is_key_limit_active(key_info, self.current_model_id)
        auth_label = "проверен" if auth_state == "verified" else "ещё не проверен provider-ом"
        if not active_limit:
            item.setForeground(QtGui.QColor("#90EE90"))
            item.setToolTip(f"Полный ключ: {key}\nТип: {kind_label}\nAuth: {auth_label}\nСтатус для модели: Активен")
        else:
            model_status = self.settings_manager._get_status_for_model(key_info, self.current_model_id)
            level = int(model_status.get("exhausted_level", 0) or 0)
            label = "Временная пауза" if level == 1 else "Исчерпан"
            reset = self.settings_manager.get_key_reset_time_str(key_info, self.current_model_id)
            item.setForeground(QtGui.QColor("#FF6B6B"))
            item.setToolTip(f"Полный ключ: {key}\nТип: {kind_label}\nAuth: {auth_label}\nСтатус для модели: {label}\n{reset}")
        return item

    def _sort_available(self) -> None:
        # Сортирует доступный пул сначала по использованию, затем по tail ключа.
        items = [self.available_list.takeItem(0) for _ in range(self.available_list.count())]
        items.sort(key=lambda item: (int(item.data(self.REQUEST_COUNT_ROLE) or 0), item.text()))
        for item in items:
            self.available_list.addItem(item)

    def _update_counts(self, statuses: list[dict]) -> None:
        # Separate syntax garbage, provider-auth rejection and model quota.
        structural = [info for info in statuses if is_valid_gemini_api_key(info.get("key"))]
        usable = [info for info in structural if getattr(self.settings_manager, "is_key_auth_usable", lambda _info: True)(info)]
        auth_bad = len(structural) - len(usable)
        green = sum(1 for info in usable if not self.settings_manager.is_key_limit_active(info, self.current_model_id))
        exhausted = len(usable) - green
        invalid = len(statuses) - len(structural)
        suffix = ""
        if auth_bad:
            suffix += f" / ⛔auth {auth_bad}"
        if invalid:
            suffix += f" / ⚠ {invalid}"
        self.key_count_label.setText(f"Ключи: {len(statuses)} (✅ {green} / ❌ {exhausted}{suffix})")
        self.active_count_label.setText(f"Выбрано: {self.active_list.count()}")

    def _move_selected_to_active(self) -> None:
        # Перемещает только валидные ключи; старые мусорные записи остаются в доступном пуле.
        skipped_invalid = 0
        for item in list(self.available_list.selectedItems()):
            key = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
            key_info = self.settings_manager.get_key_info(key)
            if not is_valid_gemini_api_key(key) or (key_info and not getattr(self.settings_manager, "is_key_auth_usable", lambda _info: True)(key_info)):
                skipped_invalid += 1
                continue
            row = self.available_list.row(item)
            self.active_list.addItem(self.available_list.takeItem(row))
        if skipped_invalid:
            QMessageBox.warning(
                self,
                "Некорректные API-ключи",
                f"Пропущено непригодных записей: {skipped_invalid} (неверный формат либо provider auth error).",
            )
        self._update_counts([item for item in self.settings_manager.load_key_statuses() if item.get("provider") == self.provider_id])
        self.active_keys_changed.emit()

    def _move_selected_to_available(self) -> None:
        # Возвращает выделенные session keys обратно в доступный пул.
        for item in list(self.active_list.selectedItems()):
            row = self.active_list.row(item)
            self.available_list.addItem(self.active_list.takeItem(row))
        self._sort_available()
        self._update_counts([item for item in self.settings_manager.load_key_statuses() if item.get("provider") == self.provider_id])
        self.active_keys_changed.emit()

    def _move_all_active_to_session(self) -> None:
        # Переносит вправо все не исчерпанные ключи, оставляя красные/жёлтые в доступном пуле.
        movable = []
        for index in range(self.available_list.count()):
            item = self.available_list.item(index)
            key = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
            key_info = self.settings_manager.get_key_info(key)
            if key_info and is_valid_gemini_api_key(key) and getattr(self.settings_manager, "is_key_auth_usable", lambda _info: True)(key_info) and not self.settings_manager.is_key_limit_active(key_info, self.current_model_id):
                movable.append(item)
        for item in movable:
            self.active_list.addItem(self.available_list.takeItem(self.available_list.row(item)))
        self._update_counts([item for item in self.settings_manager.load_key_statuses() if item.get("provider") == self.provider_id])
        self.active_keys_changed.emit()

    def _move_all_to_available(self) -> None:
        # Возвращает все активные ключи в левый persistent pool.
        while self.active_list.count():
            self.available_list.addItem(self.active_list.takeItem(0))
        self._sort_available()
        self._update_counts([item for item in self.settings_manager.load_key_statuses() if item.get("provider") == self.provider_id])
        self.active_keys_changed.emit()

    def _add_keys(self) -> None:
        # Добавляет новые Gemini keys в штатный SettingsManager и обновляет левый пул.
        dialog = KeyInputDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        keys = dialog.keys()
        if not keys:
            return
        added = int(self.settings_manager.add_keys_atomically(set(keys), self.provider_id) or 0)
        if added == 0:
            QMessageBox.information(self, "Нет новых ключей", "Все введённые ключи уже есть в пуле")
        self.refresh()

    def _reset_selected_statuses(self) -> None:
        # Сбрасывает exhaustion только у выделенных слева ключей для текущей модели.
        selected = list(self.available_list.selectedItems())
        if not selected:
            QMessageBox.information(self, "Нет выбора", "Выберите ключи в списке доступных")
            return
        changed = 0
        for item in selected:
            key = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
            changed += int(bool(self.settings_manager.clear_key_exhaustion_status(key, self.current_model_id)))
        if changed == 0:
            QMessageBox.information(self, "Нет изменений", "Выбранные ключи уже активны для текущей модели")
        self.refresh()

    def _exhaust_selected_statuses(self) -> None:
        # Помечает выделенные слева ключи исчерпанными для выбранной модели.
        selected = list(self.available_list.selectedItems())
        if not selected:
            QMessageBox.information(self, "Нет выбора", "Выберите ключи в списке доступных")
            return
        for item in selected:
            key = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
            key_info = self.settings_manager.get_key_info(key)
            if key_info and not self.settings_manager.is_key_limit_active(key_info, self.current_model_id):
                self.settings_manager.mark_key_as_exhausted(key, self.current_model_id)
        self.refresh()

    def _delete_selected_keys(self) -> None:
        # Удаляет выделенные слева ключи из persistent pool после явного подтверждения.
        selected = list(self.available_list.selectedItems())
        if not selected:
            QMessageBox.information(self, "Нет выбора", "Выберите ключи в списке доступных")
            return
        answer = QMessageBox.question(
            self,
            "Удаление ключей",
            f"Удалить выбранные ключи из пула: {len(selected)}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        keys = {str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "") for item in selected}
        self.settings_manager.remove_keys_atomically(keys)
        self.refresh()


class GeminiApiKeysSettingsWidget(QWidget):
    KEY_ROLE = QtCore.Qt.ItemDataRole.UserRole

    def __init__(self, *, settings_manager: SettingsManager, parent=None):
        # Отдельная settings-вкладка управляет persistent Gemini pool без запуска translation-session dialog.
        super().__init__(parent)
        self.settings_manager = settings_manager
        self.provider_id = "gemini"
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        intro = QLabel(
            "Постоянный пул Gemini API-ключей. Можно вставлять сразу много ключей; "
            "они будут доступны во всех проектах и следующих сессиях перевода."
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        add_group = QGroupBox("Массовое добавление")
        add_layout = QVBoxLayout(add_group)
        hint = QLabel(
            "Можно вставлять целиком логи, JSON, .env, URL или любой другой текст. "
            "Поле сканируется целиком: распознаются старые AIza… и новые AQ.… authorization keys. "
            "Всё остальное отбрасывается; окончательная пригодность подтверждается реальным ответом Gemini."
        )
        hint.setWordWrap(True)
        add_layout.addWidget(hint)
        self.bulk_edit = QPlainTextEdit()
        self.bulk_edit.setPlaceholderText("AIza…\nAQ.…\nGEMINI_API_KEY=AQ.…")
        self.bulk_edit.setMaximumHeight(150)
        add_layout.addWidget(self.bulk_edit)
        input_actions = QHBoxLayout()
        self.paste_button = QPushButton("Вставить из буфера")
        self.add_bulk_button = QPushButton("Добавить в пул")
        self.clear_input_button = QPushButton("Очистить поле")
        input_actions.addWidget(self.paste_button)
        input_actions.addWidget(self.add_bulk_button)
        input_actions.addWidget(self.clear_input_button)
        input_actions.addStretch(1)
        add_layout.addLayout(input_actions)
        root.addWidget(add_group)

        state_row = QHBoxLayout()
        state_row.addWidget(QLabel("Статус для модели:"))
        self.model_combo = QComboBox()
        models = [
            name for name, config in api_config.all_models().items()
            if str(config.get("provider") or "") == self.provider_id
        ]
        self.model_combo.addItems(models)
        state_row.addWidget(self.model_combo, 1)
        self.summary_label = QLabel()
        self.summary_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        state_row.addWidget(self.summary_label)
        root.addLayout(state_row)

        self.keys_list = QListWidget()
        self.keys_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        root.addWidget(self.keys_list, 1)

        actions = QHBoxLayout()
        self.select_all_button = QPushButton("Выбрать все")
        self.reset_button = QPushButton("'Отбелить' выбранные")
        self.exhaust_button = QPushButton("'Покрасить' выбранные")
        self.delete_button = QPushButton("Удалить выбранные")
        self.refresh_button = QPushButton("Обновить")
        for button in (
            self.select_all_button,
            self.reset_button,
            self.exhaust_button,
            self.delete_button,
            self.refresh_button,
        ):
            actions.addWidget(button)
        actions.addStretch(1)
        root.addLayout(actions)

        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        root.addWidget(self.feedback_label)

        self.paste_button.clicked.connect(self._paste_clipboard)
        self.add_bulk_button.clicked.connect(self._add_bulk_keys)
        self.clear_input_button.clicked.connect(self.bulk_edit.clear)
        self.model_combo.currentTextChanged.connect(lambda _text: self.refresh())
        self.select_all_button.clicked.connect(self.keys_list.selectAll)
        self.reset_button.clicked.connect(self._reset_selected)
        self.exhaust_button.clicked.connect(self._exhaust_selected)
        self.delete_button.clicked.connect(self._delete_selected)
        self.refresh_button.clicked.connect(self.refresh)

    def _model_id(self) -> str:
        config = api_config.all_models().get(self.model_combo.currentText(), {})
        return str(config.get("id") or "")

    def _rpd_limit(self) -> int:
        config = api_config.all_models().get(self.model_combo.currentText(), {})
        try:
            return max(0, int(config.get("rpd", 0) or 0))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _masked_key(key: str) -> str:
        clean = str(key or "")
        if len(clean) <= 8:
            return clean
        return f"{clean[:4]}…{clean[-4:]}"

    def refresh(self) -> None:
        selected_keys = {
            str(item.data(self.KEY_ROLE) or "")
            for item in self.keys_list.selectedItems()
        }
        statuses = [
            dict(item) for item in self.settings_manager.load_key_statuses()
            if item.get("provider") == self.provider_id and item.get("key")
        ]
        model_id = self._model_id()
        limit = self._rpd_limit()
        self.keys_list.clear()
        active = 0
        exhausted = 0
        auth_bad = 0
        invalid = 0
        for key_info in statuses:
            key = str(key_info.get("key") or "")
            kind = gemini_api_key_kind(key)
            valid_format = kind is not None
            auth = getattr(self.settings_manager, "get_key_auth_status", lambda _info: {"state": "unverified"})(key_info)
            auth_state = str(auth.get("state") or "unverified") if valid_format else "invalid"
            auth_usable = valid_format and getattr(self.settings_manager, "is_key_auth_usable", lambda _info: True)(key_info)
            is_exhausted = bool(auth_usable and model_id and self.settings_manager.is_key_limit_active(key_info, model_id))
            count = int(self.settings_manager.get_request_count(key_info, model_id) or 0) if model_id and valid_format else 0
            kind_label = "AQ auth" if kind == "authorization" else "AIza standard" if kind == "standard" else "unknown"
            if not valid_format:
                state = "⚠ неверный формат"
                invalid += 1
            elif not auth_usable:
                state = f"⛔ auth error · {kind_label}"
                auth_bad += 1
            elif is_exhausted:
                state = f"❌ исчерпан · {kind_label}"
                exhausted += 1
            else:
                suffix = "проверен" if auth_state == "verified" else "не проверен"
                state = f"✅ активен · {kind_label} · {suffix}"
                active += 1
            usage = f" · запросов {count}/{limit}" if limit and valid_format else (f" · запросов {count}" if valid_format else "")
            item = QListWidgetItem(f"{self._masked_key(key)} · {state}{usage}")
            item.setData(self.KEY_ROLE, key)
            if not valid_format:
                item.setForeground(QtGui.QColor("#FFB86C"))
                item.setToolTip("Не распознан как Gemini AIza… или AQ.… key. Запись не используется.")
            elif not auth_usable:
                item.setForeground(QtGui.QColor("#FF9B71"))
                reason = str(auth.get("reason") or "Gemini отклонил credential")
                item.setToolTip(f"{state}\n{reason}\n'Отбелить' разрешит повторную provider-проверку.")
            elif is_exhausted:
                item.setForeground(QtGui.QColor("#FF6B6B"))
                reset = self.settings_manager.get_key_reset_time_str(key_info, model_id)
                item.setToolTip(f"{state}\n{reset}")
            else:
                item.setForeground(QtGui.QColor("#90EE90"))
                item.setToolTip(state)
            self.keys_list.addItem(item)
            if key in selected_keys:
                item.setSelected(True)
        self.summary_label.setText(
            f"Всего: {len(statuses)} · ✅ {active} · ❌ {exhausted} · ⛔auth {auth_bad} · ⚠ {invalid}"
        )

    def _paste_clipboard(self) -> None:
        text = QApplication.clipboard().text()
        if not str(text or "").strip():
            self.feedback_label.setText("Буфер обмена пуст")
            return
        current = self.bulk_edit.toPlainText().strip()
        self.bulk_edit.setPlainText((current + "\n" if current else "") + str(text))
        report = parse_gemini_api_key_text(text)
        suffix = []
        if report.invalid_candidate_count:
            suffix.append(f"неверного формата: {report.invalid_candidate_count}")
        if report.ignored_text:
            suffix.append("прочий текст будет проигнорирован")
        extra = f" · {' · '.join(suffix)}" if suffix else ""
        self.feedback_label.setText(f"Из буфера валидных ключей: {len(report.keys)}{extra}")

    def _add_bulk_keys(self) -> None:
        report = parse_gemini_api_key_text(self.bulk_edit.toPlainText())
        keys = list(report.keys)
        if not keys:
            self.feedback_label.setText(
                "Корректных Gemini API-ключей не найдено. Поддерживаются AIza… и новые AQ.… authorization keys."
            )
            return
        existing = {
            str(item.get("key") or "")
            for item in self.settings_manager.load_key_statuses()
            if item.get("provider") == self.provider_id
        }
        added = int(self.settings_manager.add_keys_atomically(set(keys), self.provider_id) or 0)
        duplicates = sum(1 for key in keys if key in existing)
        details = [
            f"Добавлено: {added}",
            f"уже были в пуле: {duplicates}",
            f"валидных во вставке: {len(keys)}",
        ]
        if report.duplicate_count:
            details.append(f"повторов во вставке: {report.duplicate_count}")
        if report.invalid_candidate_count:
            details.append(f"отклонено неверного формата: {report.invalid_candidate_count}")
        if report.ignored_text:
            details.append("прочий текст проигнорирован")
        self.feedback_label.setText(" · ".join(details))
        if added > 0:
            self.bulk_edit.clear()
        self.refresh()

    def _selected_keys(self) -> list[str]:
        return [
            str(item.data(self.KEY_ROLE) or "")
            for item in self.keys_list.selectedItems()
            if str(item.data(self.KEY_ROLE) or "")
        ]

    def _reset_selected(self) -> None:
        keys = self._selected_keys()
        if not keys:
            self.feedback_label.setText("Выберите ключи для отбеливания")
            return
        model_id = self._model_id()
        if not model_id:
            self.feedback_label.setText("Сначала выберите модель")
            return
        changed = sum(
            int(bool(self.settings_manager.clear_key_exhaustion_status(key, model_id)))
            for key in keys
        )
        self.feedback_label.setText(f"Отбелено ключей: {changed}")
        self.refresh()

    def _exhaust_selected(self) -> None:
        keys = self._selected_keys()
        if not keys:
            self.feedback_label.setText("Выберите ключи")
            return
        model_id = self._model_id()
        if not model_id:
            self.feedback_label.setText("Сначала выберите модель")
            return
        changed = 0
        for key in keys:
            key_info = self.settings_manager.get_key_info(key)
            if key_info and not self.settings_manager.is_key_limit_active(key_info, model_id):
                changed += int(bool(self.settings_manager.mark_key_as_exhausted(key, model_id)))
        self.feedback_label.setText(f"Помечено исчерпанными: {changed}")
        self.refresh()

    def _delete_selected(self) -> None:
        keys = self._selected_keys()
        if not keys:
            self.feedback_label.setText("Выберите ключи для удаления")
            return
        answer = QMessageBox.question(
            self,
            "Удаление API-ключей",
            f"Удалить из постоянного пула ключей: {len(keys)}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        removed = int(self.settings_manager.remove_keys_atomically(set(keys)) or 0)
        self.feedback_label.setText(f"Удалено ключей: {removed}")
        self.refresh()


class GeminiTranslationSettingsDialog(QDialog):
    def __init__(self, *, models: list[str], settings_manager: SettingsManager, default_model: str = "", prefer_default_model: bool = False, usage_estimate: dict | None = None, project_prompt: dict | None = None, parent=None):
        # Создаёт application-style session dialog и при project_prompt делает выбор translation prompt явно project-local.
        super().__init__(parent)
        self.setWindowTitle("Gemini Translator")
        self.setStyleSheet(_API_DIALOG_STYLE)
        self.setMinimumSize(760, 600)
        self.resize(1020, 700)
        self._initial_show_done = False
        self._models = list(models)
        self.settings_manager = settings_manager
        self._usage_estimate = dict(usage_estimate or {})
        self._project_prompt = None if project_prompt is None else dict(project_prompt)
        self._named_prompts = {str(name): str(text) for name, text in dict(self.settings_manager.load_named_prompts() or {}).items()}
        self._prompt_syncing = False
        saved = dict(self.settings_manager.load_full_session_settings() or {})
        preferred_model = str(
            (default_model or saved.get("model") or "")
            if prefer_default_model
            else (saved.get("model") or default_model or "")
        )
        self._build_ui(default_model=preferred_model)
        self._apply_saved_settings(saved)
        if self._project_prompt is not None:
            self._apply_project_prompt(self._project_prompt)
        else:
            self._sync_prompt_selector_to_text()

    def _build_ui(self, *, default_model: str) -> None:
        # Комплектует настройки: ключи растягиваются, параметры занимают только нужную высоту.
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        tabs = QTabWidget()
        settings_tab = QWidget()
        settings_layout = QVBoxLayout(settings_tab)
        settings_layout.setContentsMargins(4, 4, 4, 4)
        settings_layout.setSpacing(6)

        model_row = QHBoxLayout()
        model_row.setContentsMargins(4, 0, 4, 0)
        model_row.addWidget(QLabel("Модель:"))
        self.model_combo = QComboBox()
        self.model_combo.addItems(self._models)
        if default_model and default_model in self._models:
            self.model_combo.setCurrentText(default_model)
        model_row.addWidget(self.model_combo, 1)
        self.discover_models_btn = QPushButton("Обновить модели API")
        self.discover_models_btn.setToolTip(
            "Запросить models.list() у Gemini текущим API-ключом и добавить в список новые generateContent-модели на этот запуск."
        )
        self.discover_models_btn.clicked.connect(self._discover_models_from_api)
        model_row.addWidget(self.discover_models_btn)
        settings_layout.addLayout(model_row)

        self.key_pool = GeminiKeyPoolWidget(
            settings_manager=self.settings_manager,
            model_name=self.model_combo.currentText(),
            parent=self,
        )
        self.key_pool.setMinimumHeight(190)
        settings_layout.addWidget(self.key_pool, 1)
        self.usage_estimate_label = QLabel()
        self.usage_estimate_label.setWordWrap(True)
        self.usage_estimate_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.usage_estimate_label.setVisible(bool(self._usage_estimate))
        settings_layout.addWidget(self.usage_estimate_label)
        self.model_combo.currentTextChanged.connect(self._on_model_changed)
        self.key_pool.active_keys_changed.connect(self._refresh_usage_estimate)

        controls_row = QHBoxLayout()
        controls_row.setContentsMargins(0, 0, 0, 0)
        controls_row.setSpacing(6)

        session_group = QGroupBox("Сессия")
        session_form = QFormLayout(session_group)
        session_form.setContentsMargins(8, 8, 8, 8)
        session_form.setSpacing(4)
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 64)
        self.workers_spin.setValue(1)
        session_form.addRow("Обработчики:", self.workers_spin)
        self.rpm_spin = QSpinBox()
        self.rpm_spin.setRange(1, 10000)
        self.rpm_spin.setValue(5)
        session_form.addRow("RPM:", self.rpm_spin)
        self.rpd_spin = QSpinBox()
        self.rpd_spin.setRange(0, 100000)
        self.rpd_spin.setSpecialValueText("0 — hard limit")
        self.rpd_spin.valueChanged.connect(self._refresh_usage_estimate)
        session_form.addRow("RPD cap:", self.rpd_spin)
        self.concurrent_spin = QSpinBox()
        self.concurrent_spin.setRange(0, 128)
        self.concurrent_spin.setSpecialValueText("Авто")
        session_form.addRow("Concurrent:", self.concurrent_spin)
        self.adaptive_spend_checkbox = QCheckBox("Потратить весь пул адаптивно")
        self.adaptive_spend_checkbox.setToolTip(
            "Переводить выбранный диапазон волнами: начать с небольшой пачки, после каждой волны "
            "пересчитать реальный остаток RPD и автоматически увеличить или уменьшить следующую пачку. "
            "В режиме используются все доступные (не исчерпанные) Gemini-ключи из постоянного пула."
        )
        self.adaptive_spend_checkbox.toggled.connect(self._refresh_usage_estimate)
        session_form.addRow(self.adaptive_spend_checkbox)
        self.adaptive_initial_wave_spin = QSpinBox()
        self.adaptive_initial_wave_spin.setRange(1, 200)
        self.adaptive_initial_wave_spin.setValue(10)
        self.adaptive_initial_wave_spin.setToolTip("Первая волна. После успешной волны размер растёт примерно в 1.5 раза.")
        session_form.addRow("Первая волна:", self.adaptive_initial_wave_spin)
        self.adaptive_max_wave_spin = QSpinBox()
        self.adaptive_max_wave_spin.setRange(1, 500)
        self.adaptive_max_wave_spin.setValue(60)
        self.adaptive_max_wave_spin.setToolTip("Верхний предел одной адаптивной волны.")
        session_form.addRow("Макс. волна:", self.adaptive_max_wave_spin)
        self.temperature_spin = QDoubleSpinBox()
        self.temperature_spin.setRange(0.0, 2.0)
        self.temperature_spin.setDecimals(2)
        self.temperature_spin.setSingleStep(0.1)
        self.temperature_spin.setValue(0.5)
        session_form.addRow("Temperature:", self.temperature_spin)
        controls_row.addWidget(session_group, 1)

        processing_group = QGroupBox("Обработка")
        processing_grid = QGridLayout(processing_group)
        processing_grid.setContentsMargins(8, 8, 8, 8)
        processing_grid.setHorizontalSpacing(6)
        processing_grid.setVerticalSpacing(4)
        self.task_size_spin = QSpinBox()
        self.task_size_spin.setRange(2500, 350000)
        self.task_size_spin.setSingleStep(1000)
        self.task_size_spin.setValue(30000)
        processing_grid.addWidget(QLabel("Размер задачи:"), 0, 0)
        processing_grid.addWidget(self.task_size_spin, 0, 1)
        self.batch_checkbox = QCheckBox("Пакетная")
        self.chunking_checkbox = QCheckBox("Авто-чанкинг")
        self.chunk_on_error_checkbox = QCheckBox("Чанкинг при ошибках")
        self.chunk_on_error_checkbox.setChecked(True)
        self.batch_checkbox.toggled.connect(self._on_batch_toggled)
        self.chunking_checkbox.toggled.connect(self._on_chunking_toggled)
        processing_grid.addWidget(self.batch_checkbox, 1, 0, 1, 2)
        processing_grid.addWidget(self.chunking_checkbox, 2, 0, 1, 2)
        processing_grid.addWidget(self.chunk_on_error_checkbox, 3, 0, 1, 2)
        self.prettify_checkbox = QCheckBox("Prettify HTML")
        self.prettify_checkbox.setChecked(True)
        self.semantic_audit_checkbox = QCheckBox("Semantic audit")
        self.chapter_context_checkbox = QCheckBox("Анализ книги: контекст + термины")
        self.chapter_context_checkbox.setChecked(False)
        self.chapter_context_checkbox.setToolTip(
            "Перед переводом одним semantic preflight строит память глав и временный канон терминов для всей сессии. "
            "Project glossary остаётся главным authority; новые имена/термины фиксируются только как SESSION_CANONICAL и "
            "используются одинаково всеми параллельными воркерами. Контекст по реальному порядку книги и bounded русский tail сохраняются."
        )
        processing_grid.addWidget(self.prettify_checkbox, 4, 0, 1, 2)
        processing_grid.addWidget(self.semantic_audit_checkbox, 5, 0, 1, 2)
        processing_grid.addWidget(self.chapter_context_checkbox, 6, 0, 1, 2)
        controls_row.addWidget(processing_group, 1)

        advanced_group = QGroupBox("Дополнительно")
        advanced_grid = QGridLayout(advanced_group)
        advanced_grid.setContentsMargins(8, 8, 8, 8)
        advanced_grid.setHorizontalSpacing(6)
        advanced_grid.setVerticalSpacing(4)
        self.dynamic_glossary_checkbox = QCheckBox("Динамический глоссарий")
        self.dynamic_glossary_checkbox.setChecked(True)
        self.jieba_checkbox = QCheckBox("Jieba")
        self.segment_cjk_checkbox = QCheckBox("CJK segmentation")
        self.fuzzy_spin = QSpinBox()
        self.fuzzy_spin.setRange(0, 100)
        self.fuzzy_spin.setValue(100)
        advanced_grid.addWidget(self.dynamic_glossary_checkbox, 0, 0, 1, 2)
        advanced_grid.addWidget(self.jieba_checkbox, 1, 0)
        advanced_grid.addWidget(self.segment_cjk_checkbox, 1, 1)
        advanced_grid.addWidget(QLabel("Fuzzy:"), 2, 0)
        advanced_grid.addWidget(self.fuzzy_spin, 2, 1)
        self.thinking_checkbox = QCheckBox("Thinking")
        self.thinking_budget_spin = QSpinBox()
        self.thinking_budget_spin.setRange(-1, 100000)
        self.thinking_budget_spin.setValue(-1)
        self.thinking_budget_spin.setSpecialValueText("-1 — модель")
        self.thinking_level_combo = QComboBox()
        advanced_grid.addWidget(self.thinking_checkbox, 3, 0)
        advanced_grid.addWidget(self.thinking_budget_spin, 3, 1)
        advanced_grid.addWidget(QLabel("Thinking level:"), 4, 0)
        advanced_grid.addWidget(self.thinking_level_combo, 4, 1)
        self.system_instruction_checkbox = QCheckBox("System instruction")
        self.force_accept_checkbox = QCheckBox("Force accept")
        self.warmup_checkbox = QCheckBox("Warmup API")
        advanced_grid.addWidget(self.system_instruction_checkbox, 5, 0)
        advanced_grid.addWidget(self.force_accept_checkbox, 5, 1)
        advanced_grid.addWidget(self.warmup_checkbox, 6, 0, 1, 2)
        controls_row.addWidget(advanced_group, 1)

        settings_layout.addLayout(controls_row, 0)
        tabs.addTab(settings_tab, "Настройки")

        prompts_tab = QWidget()
        prompts_layout = QHBoxLayout(prompts_tab)
        prompts_layout.setContentsMargins(6, 6, 6, 6)
        prompts_layout.setSpacing(8)
        prompt_group = QGroupBox("Промпт перевода")
        prompt_layout = QVBoxLayout(prompt_group)
        prompt_choice_row = QHBoxLayout()
        prompt_choice_row.addWidget(QLabel("Промпт проекта:"))
        self.prompt_selector = QComboBox()
        self.prompt_selector.addItem("Стандартный", "__default__")
        for name in sorted(self._named_prompts, key=str.casefold):
            self.prompt_selector.addItem(name, f"preset:{name}")
        self.prompt_selector.addItem("Свой текст", "__custom__")
        prompt_choice_row.addWidget(self.prompt_selector, 1)
        prompt_layout.addLayout(prompt_choice_row)
        self.custom_prompt_edit = QPlainTextEdit()
        self.custom_prompt_edit.setPlainText(self.settings_manager.get_custom_prompt() or api_config.default_prompt())
        prompt_layout.addWidget(self.custom_prompt_edit)
        self.prompt_selector.currentIndexChanged.connect(self._on_prompt_selector_changed)
        self.custom_prompt_edit.textChanged.connect(self._on_prompt_text_changed)
        prompts_layout.addWidget(prompt_group, 1)
        system_group = QGroupBox("System instruction")
        system_layout = QVBoxLayout(system_group)
        self.system_instruction_edit = QPlainTextEdit()
        self.system_instruction_edit.setPlainText(self.settings_manager.get_last_system_prompt_text() or "")
        system_layout.addWidget(self.system_instruction_edit)
        prompts_layout.addWidget(system_group, 1)
        tabs.addTab(prompts_tab, "Промпт")
        root.addWidget(tabs, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Запустить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self._on_model_changed(self.model_combo.currentText())

    def showEvent(self, event) -> None:
        # При первом показе укладывает диалог в 75% рабочей высоты экрана.
        super().showEvent(event)
        if self._initial_show_done:
            return
        self._initial_show_done = True
        available = self.screen().availableGeometry()
        width = min(1020, int(available.width() * 0.90))
        height = min(720, int(available.height() * 0.75))
        width = max(self.minimumWidth(), width)
        height = max(self.minimumHeight(), height)
        self.resize(width, height)
        self.move(
            available.center().x() - self.width() // 2,
            available.center().y() - self.height() // 2,
        )

    def _apply_saved_settings(self, settings: dict) -> None:
        # Восстанавливает последний полный session snapshot без автоматического выбора API keys.
        if not settings:
            return
        if settings.get("model") in self._models:
            self.model_combo.setCurrentText(str(settings["model"]))
        self.workers_spin.setValue(max(1, int(settings.get("num_instances") or 1)))
        self.task_size_spin.setValue(max(2500, int(settings.get("task_size_limit") or 30000)))
        self.rpm_spin.setValue(max(1, int(settings.get("rpm_limit") or self.rpm_spin.value())))
        self.rpd_spin.setValue(max(0, int(settings.get("rpd_limit") or 0)))
        self.concurrent_spin.setValue(max(0, int(settings.get("max_concurrent_requests") or 0)))
        self.adaptive_spend_checkbox.setChecked(bool(settings.get("adaptive_spend_all_keys", False)))
        self.adaptive_initial_wave_spin.setValue(max(1, int(settings.get("adaptive_initial_wave_size") or 10)))
        self.adaptive_max_wave_spin.setValue(max(1, int(settings.get("adaptive_max_wave_size") or 60)))
        if self.adaptive_max_wave_spin.value() < self.adaptive_initial_wave_spin.value():
            self.adaptive_max_wave_spin.setValue(self.adaptive_initial_wave_spin.value())
        self.temperature_spin.setValue(float(settings.get("temperature", 0.5)))
        self.batch_checkbox.setChecked(bool(settings.get("use_batching", False)))
        self.chunking_checkbox.setChecked(bool(settings.get("chunking", False)))
        self.chunk_on_error_checkbox.setChecked(bool(settings.get("chunk_on_error", True)))
        if self.batch_checkbox.isChecked():
            self.chunking_checkbox.setChecked(False)
            self.chunk_on_error_checkbox.setChecked(False)
        self.dynamic_glossary_checkbox.setChecked(bool(settings.get("dynamic_glossary", True)))
        self.jieba_checkbox.setChecked(bool(settings.get("use_jieba", False)))
        self.segment_cjk_checkbox.setChecked(bool(settings.get("segment_cjk_text", False)))
        self.fuzzy_spin.setValue(int(settings.get("fuzzy_threshold", 100)))
        self.thinking_checkbox.setChecked(bool(settings.get("thinking_enabled", False)))
        self.thinking_budget_spin.setValue(int(settings.get("thinking_budget") if settings.get("thinking_budget") is not None else -1))
        level = str(settings.get("thinking_level") or "")
        if level and self.thinking_level_combo.findText(level) >= 0:
            self.thinking_level_combo.setCurrentText(level)
        self.system_instruction_checkbox.setChecked(bool(settings.get("use_system_instruction", False)))
        self.force_accept_checkbox.setChecked(bool(settings.get("force_accept", False)))
        self.prettify_checkbox.setChecked(bool(settings.get("use_prettify", True)))
        self.warmup_checkbox.setChecked(bool(settings.get("use_warmup", False)))
        self.semantic_audit_checkbox.setChecked(bool(settings.get("semantic_audit_enabled", False)))
        self.chapter_context_checkbox.setChecked(bool(settings.get("chapter_context_enabled", False)))
        if settings.get("custom_prompt"):
            self.custom_prompt_edit.setPlainText(str(settings["custom_prompt"]))
        if settings.get("system_instruction"):
            self.system_instruction_edit.setPlainText(str(settings["system_instruction"]))

    def _prompt_text_for_selector(self, selector_data: str) -> str | None:
        # Возвращает текст стандартного/именованного пресета, оставляя custom без принудительной подстановки.
        value = str(selector_data or "")
        if value == "__default__":
            return api_config.default_prompt()
        if value.startswith("preset:"):
            return self._named_prompts.get(value.split(":", 1)[1])
        return None

    def _set_prompt_selector_data(self, selector_data: str) -> None:
        # Переключает combo по internal data без запуска обратной синхронизации редактора.
        index = self.prompt_selector.findData(str(selector_data or ""))
        if index < 0:
            index = self.prompt_selector.findData("__custom__")
        self._prompt_syncing = True
        try:
            self.prompt_selector.setCurrentIndex(max(0, index))
        finally:
            self._prompt_syncing = False

    def _apply_project_prompt(self, project_prompt: dict) -> None:
        # Применяет сохранённый prompt проекта поверх глобального last-session prompt.
        stored_name = str(project_prompt.get("name") or "").strip()
        stored_text = str(project_prompt.get("text") or "").strip()
        if not stored_text:
            stored_name = "__default__"
            stored_text = api_config.default_prompt()
        selector_data = stored_name if stored_name in {"__default__", "__custom__"} or stored_name.startswith("preset:") else "__custom__"
        expected = self._prompt_text_for_selector(selector_data)
        if expected is not None and expected.strip() != stored_text:
            selector_data = "__custom__"
        self._prompt_syncing = True
        try:
            self.custom_prompt_edit.setPlainText(stored_text)
        finally:
            self._prompt_syncing = False
        self._set_prompt_selector_data(selector_data)

    def _sync_prompt_selector_to_text(self) -> None:
        # Подбирает selector для текущего текста, не меняя сам prompt.
        prompt = self.custom_prompt_edit.toPlainText().strip()
        if prompt == api_config.default_prompt().strip():
            self._set_prompt_selector_data("__default__")
            return
        for name, text in self._named_prompts.items():
            if prompt == str(text).strip():
                self._set_prompt_selector_data(f"preset:{name}")
                return
        self._set_prompt_selector_data("__custom__")

    def _on_prompt_selector_changed(self, _index: int) -> None:
        # Загружает выбранный стандартный/именованный prompt и оставляет custom текст редактируемым.
        if self._prompt_syncing:
            return
        text = self._prompt_text_for_selector(str(self.prompt_selector.currentData() or ""))
        if text is None:
            return
        self._prompt_syncing = True
        try:
            self.custom_prompt_edit.setPlainText(text)
        finally:
            self._prompt_syncing = False

    def _on_prompt_text_changed(self) -> None:
        # Переводит selector в «Свой текст», когда пользователь меняет выбранный пресет вручную.
        if self._prompt_syncing:
            return
        expected = self._prompt_text_for_selector(str(self.prompt_selector.currentData() or ""))
        if expected is not None and self.custom_prompt_edit.toPlainText().strip() == expected.strip():
            return
        self._set_prompt_selector_data("__custom__")

    def project_prompt_choice(self) -> dict[str, str]:
        # Возвращает стабильный идентификатор выбора и фактический текст для сохранения в ProjectStore.
        return {
            "name": str(self.prompt_selector.currentData() or "__custom__"),
            "text": self.custom_prompt_edit.toPlainText().strip() or api_config.default_prompt(),
        }

    def _refresh_usage_estimate(self, *_args) -> None:
        # Пересчитывает остаток выбранных keys при смене модели/RPD/selection без provider call.
        if not getattr(self, "_usage_estimate", None) or not hasattr(self, "usage_estimate_label"):
            return
        capacity_keys = (
            usable_gemini_keys(self.settings_manager, self.model_combo.currentText())
            if getattr(self, "adaptive_spend_checkbox", None) is not None and self.adaptive_spend_checkbox.isChecked()
            else self.key_pool.active_keys()
        )
        capacity = estimate_key_capacity(
            self.settings_manager,
            keys=capacity_keys,
            model_name=self.model_combo.currentText(),
            rpd_limit=self.rpd_spin.value() if hasattr(self, "rpd_spin") else 0,
        )
        self.usage_estimate_label.setText(format_usage_estimate(self._usage_estimate, capacity))

    def _discovery_api_key(self) -> str:
        # Для models.list подходит выбранный session key; если справа пусто, берём первый auth-usable persistent key.
        active = self.key_pool.active_keys()
        if active:
            return str(active[0])
        for info in self.settings_manager.load_key_statuses() or []:
            if str(info.get("provider") or "gemini") != "gemini":
                continue
            key = str(info.get("key") or "").strip()
            if not is_valid_gemini_api_key(key):
                continue
            if not getattr(self.settings_manager, "is_key_auth_usable", lambda _info: True)(info):
                continue
            return key
        return ""

    def _refresh_model_combo_from_config(self, *, keep_model: str = "") -> None:
        # Подхватывает runtime-discovered Gemini models без пересоздания всего диалога.
        models = [
            name
            for name, config in api_config.all_models().items()
            if str(config.get("provider") or "") == "gemini"
        ]
        current = str(keep_model or self.model_combo.currentText() or "")
        self._models = list(models)
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItems(self._models)
        if current in self._models:
            self.model_combo.setCurrentText(current)
        elif api_config.default_model_name() in self._models:
            self.model_combo.setCurrentText(api_config.default_model_name())
        self.model_combo.blockSignals(False)
        self._on_model_changed(self.model_combo.currentText())

    def _discover_models_from_api(self) -> None:
        # Явный user action: читает models.list() и регистрирует только неизвестные generateContent модели в памяти процесса.
        key = self._discovery_api_key()
        if not key:
            QMessageBox.information(self, "Gemini models", "Сначала добавьте хотя бы один пригодный Gemini API key.")
            return
        from full_cycle_app.translation.gemini.api.model_discovery import discover_gemini_models

        self.discover_models_btn.setEnabled(False)
        QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            QApplication.processEvents()
            discovered = discover_gemini_models(key, timeout=10.0)
            added = api_config.register_discovered_gemini_models(discovered)
            self._refresh_model_combo_from_config(keep_model=self.model_combo.currentText())
        except Exception as error:
            QMessageBox.warning(
                self,
                "Gemini models",
                f"Не удалось получить список моделей Gemini API:\n{type(error).__name__}: {error}",
            )
            return
        finally:
            QApplication.restoreOverrideCursor()
            self.discover_models_btn.setEnabled(True)
        suffix = "" if not added else "\nНовые: " + ", ".join(added)
        QMessageBox.information(
            self,
            "Gemini models",
            f"Gemini API вернул generateContent-моделей: {len(discovered)}. "
            f"Добавлено новых в текущий запуск: {len(added)}.{suffix}",
        )

    def _on_model_changed(self, model_name: str) -> None:
        # Повторяет existing model-change policy: RPM/concurrency следуют модели, RPD остаётся пользовательским cap.
        clean_model = str(model_name or "")
        self.key_pool.set_model(clean_model)
        config = dict(api_config.all_models().get(clean_model) or {})
        provider = dict(api_config.api_providers().get(str(config.get("provider") or "gemini")) or {})
        model_id = str(config.get("id") or "")
        omit_sampling = bool(config.get("omit_sampling_parameters")) or model_id.startswith("gemini-3")
        self.temperature_spin.setEnabled(not omit_sampling)
        self.temperature_spin.setToolTip(
            "Gemini 3.x: temperature/top_p/top_k deprecated — приложение не отправляет sampling-параметры."
            if omit_sampling else "Temperature для generationConfig этой модели."
        )
        self.rpm_spin.setValue(max(1, int(config.get("rpm") or provider.get("rpm") or 10)))
        self.concurrent_spin.setValue(max(0, int(config.get("max_concurrent_requests") or 0)))
        needs_warmup = bool(provider.get("needs_warmup", False))
        self.warmup_checkbox.setEnabled(needs_warmup)
        if not needs_warmup:
            self.warmup_checkbox.setChecked(False)
        previous = self.thinking_level_combo.currentText()
        raw_levels = config.get("thinkingLevel")
        levels = [str(value).upper() for value in raw_levels or [] if str(value or "")]
        supports_thinking = raw_levels is not None or config.get("min_thinking_budget") is not False
        self.thinking_checkbox.setEnabled(supports_thinking)
        if not supports_thinking:
            self.thinking_checkbox.setChecked(False)
        self.thinking_level_combo.blockSignals(True)
        self.thinking_level_combo.clear()
        self.thinking_level_combo.addItem("")
        self.thinking_level_combo.addItems(levels)
        if previous and previous.upper() in levels:
            self.thinking_level_combo.setCurrentText(previous.upper())
        self.thinking_level_combo.blockSignals(False)
        self.thinking_level_combo.setEnabled(bool(levels))
        self._refresh_usage_estimate()

    def _on_batch_toggled(self, checked: bool) -> None:
        # Сохраняет старую взаимоисключающую семантику batch и ручного chunking.
        if checked:
            self.chunking_checkbox.setChecked(False)
            self.chunk_on_error_checkbox.setChecked(False)

    def _on_chunking_toggled(self, checked: bool) -> None:
        # Отключает batch при явном включении ручного chunking.
        if checked:
            self.batch_checkbox.setChecked(False)

    def accept(self) -> None:
        # Сохраняет prompt/session defaults через старый SettingsManager и закрывает подтверждённый диалог.
        options = self.get_options()
        self.settings_manager.save_custom_prompt(options["custom_prompt"])
        self.settings_manager.save_last_system_prompt_text(options.get("system_instruction") or "")
        persisted = {key: value for key, value in options.items() if key != "api_keys"}
        self.settings_manager.save_full_session_settings(persisted)
        super().accept()

    def get_options(self) -> dict:
        # Возвращает полный compatible session snapshot с ключами только из правого списка.
        system_text = self.system_instruction_edit.toPlainText().strip()
        prompt = self.custom_prompt_edit.toPlainText().strip() or api_config.default_prompt()
        adaptive_spend = bool(self.adaptive_spend_checkbox.isChecked())
        options = {
            "api_keys": self.key_pool.active_keys(),
            "model": self.model_combo.currentText(),
            "num_instances": self.workers_spin.value(),
            "adaptive_spend_all_keys": adaptive_spend,
            "adaptive_initial_wave_size": self.adaptive_initial_wave_spin.value(),
            "adaptive_max_wave_size": max(self.adaptive_initial_wave_spin.value(), self.adaptive_max_wave_spin.value()),
            "task_size_limit": self.task_size_spin.value(),
            "use_batching": self.batch_checkbox.isChecked(),
            "chunking": self.chunking_checkbox.isChecked(),
            "chunk_on_error": self.chunk_on_error_checkbox.isChecked(),
            "rpm_limit": self.rpm_spin.value(),
            "rpd_limit": self.rpd_spin.value(),
            "max_concurrent_requests": self.concurrent_spin.value() or None,
            "temperature": self.temperature_spin.value(),
            "dynamic_glossary": self.dynamic_glossary_checkbox.isChecked(),
            "use_jieba": self.jieba_checkbox.isChecked(),
            "segment_cjk_text": self.segment_cjk_checkbox.isChecked(),
            "fuzzy_threshold": self.fuzzy_spin.value(),
            "thinking_enabled": self.thinking_checkbox.isChecked(),
            "thinking_budget": self.thinking_budget_spin.value(),
            "thinking_level": self.thinking_level_combo.currentText() or None,
            "use_system_instruction": self.system_instruction_checkbox.isChecked(),
            "system_instruction": system_text or None,
            "custom_prompt": prompt,
            "force_accept": self.force_accept_checkbox.isChecked(),
            "use_prettify": self.prettify_checkbox.isChecked(),
            "use_warmup": self.warmup_checkbox.isChecked(),
            "semantic_audit_enabled": self.semantic_audit_checkbox.isChecked(),
            "chapter_context_enabled": self.chapter_context_checkbox.isChecked(),
            "glossary_merge_mode": "supplement",
        }
        if adaptive_spend:
            options["api_keys"] = usable_gemini_keys(self.settings_manager, self.model_combo.currentText())
        return options

