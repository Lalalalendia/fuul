from pathlib import Path


TASKS_WIDGET = Path("src/full_cycle_app/translation/ui/tasks.py")


def test_translation_tasks_use_wrapping_tile_view() -> None:
    # Защищает плиточный QListView: задачи должны переноситься по ширине, а не возвращаться к таблице.
    text = TASKS_WIDGET.read_text(encoding="utf-8")
    assert "self.tasks_view = QListView()" in text
    assert "QListView.ViewMode.IconMode" in text
    assert "QListView.Flow.LeftToRight" in text
    assert "self.tasks_view.setWrapping(True)" in text
    assert "QListView.ResizeMode.Adjust" in text
    assert "_TranslationTaskTileDelegate" in text
    assert "self.table = QTableView()" not in text


def test_translation_task_tiles_show_queue_position_without_raw_sequence() -> None:
    # Карточка показывает фактическую позицию в execution-очереди, а не внутренний sequence/timestamp.
    text = TASKS_WIDGET.read_text(encoding="utf-8")
    assert "title = _task_display(task)[0]" in text
    assert "status_text = _status_display(task)" in text
    assert 'position_text = f"#{queue_position}"' in text
    assert 'position_text += " · ↑"' in text
    assert 'sequence_text = f"№{sequence}"' not in text
    assert '"error": QColor(' in text
    assert '"in_progress": QColor(' in text
    assert '"success": QColor(' in text


def test_translation_task_tiles_receive_execution_priority() -> None:
    # UI должен знать, почему задача поднята наверх, но внутренний priority не меняет execution semantics.
    helpers = Path("src/full_cycle_app/translation/gemini/core/queue/helpers.py").read_text(encoding="utf-8")
    status = Path("src/full_cycle_app/translation/gemini/core/queue/status.py").read_text(encoding="utf-8")
    assert "'priority': int(priority or 0)" in helpers
    assert "SELECT task_id, payload, status, priority, sequence FROM tasks" in status
    assert "priority=row['priority']" in status
