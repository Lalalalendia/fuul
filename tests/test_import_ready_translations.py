from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest

from full_cycle_app.projects.translation_file_import import (
    TranslationFileImportError,
    import_translations_as_html,
    imported_translation_source_identity,
    load_translation_documents_as_chapters,
    make_translation_candidate,
    suggested_translation_chapter_index,
)
from full_cycle_app.publishing.content import prepare_chapter_for_publish
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.storage.store import ProjectStore


def _stored_source(tmp_path: Path) -> tuple[ProjectStore, int, int]:
    store = ProjectStore(tmp_path / 'project.sqlite3')
    account_id = store.add_account(login='Atarax', site_user_id=19001)
    pid = store.add_project(
        rulate_book_id=512345, rulate_url='https://tl.rulate.ru/book/512345',
        title_ru='Тест готовых переводов', account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=pid,
        source_book_id=1,
        source_url=(tmp_path / 'source.txt').as_uri(),
        domain='file', external_book_id='existing-source', toc_count=300,
    )
    return store, pid, source_id


def _prepared(index: int, text: str, title: str | None = None, **extra) -> dict:
    title = title or f'Глава {index}. Название'
    item = make_translation_candidate(title=title, body=text, ordinal=index, origin='test.txt')
    item.update(extra)
    return import_translations_as_html([item])[0]


def test_imported_translations_are_ready_for_existing_rulate_uploader(tmp_path):
    store, _pid, source_id = _stored_source(tmp_path)
    try:
        payload = [
            _prepared(130, 'Первый абзац.\n\nВторой абзац.'),
            _prepared(141, 'Перевод следующей главы.'),
        ]
        result = store.import_prepared_chapter_translations(project_source_id=source_id, translations=payload)
        assert result['imported'] == 2
        assert result['created_source_rows'] == 2
        assert result['chapter_indexes'] == [130, 141]
        for index in (130, 141):
            row = store.get_source_chapter(source_id, index)
            assert row is not None
            assert row['translation_status'] == 'edited'
            assert row['translation_edited_at']
            assert row['text_len'] == 0
            assert row['translated_text_len'] > 0
            assert row['publish_status'] == ''
            prepared = prepare_chapter_for_publish(row)
            assert prepared['num'] == index
            assert prepared['title'].startswith(f'Глава {index}')
            assert '<h2>' not in prepared['html']
            assert '<p>' in prepared['html']
        assert store.summarize_publishability(source_id, [130, 141])['ready'] == 2
        assert store.save_chapter_translations(project_source_id=source_id, translations=[{
            'chapter_index': 130, 'translated_html': '<p>Автоперевод</p>',
            'translated_text': 'Автоперевод',
        }]) == 0
        assert store.get_source_chapter(source_id, 130)['translated_text'] != 'Автоперевод'
    finally:
        store.close()


def test_conflicts_skip_by_default_and_only_explicit_replacement_works(tmp_path):
    store, _pid, source_id = _stored_source(tmp_path)
    try:
        store.import_prepared_chapter_translations(project_source_id=source_id, translations=[_prepared(130, 'Первый')])
        original = store.get_source_chapter(source_id, 130)
        digest = sha256('Первый'.encode('utf-8')).hexdigest()
        result = store.import_prepared_chapter_translations(
            project_source_id=source_id,
            translations=[_prepared(130, 'Второй'), _prepared(131, 'Ещё одна')],
        )
        assert result['skipped_conflicts'] == 1
        assert result['imported'] == 1
        assert store.get_source_chapter(source_id, 130)['translated_text'] == 'Первый'
        result2 = store.import_prepared_chapter_translations(project_source_id=source_id, translations=[
            _prepared(130, 'Второй', on_conflict='replace', expected_translation_hash=digest),
        ])
        assert result2['imported'] == 1
        assert store.get_source_chapter(source_id, 130)['translated_text'] == 'Второй'
        assert store.get_source_chapter(source_id, 130)['source_text'] == original['source_text']
    finally:
        store.close()


def test_stale_preview_rolls_back_all_imports(tmp_path):
    store, _pid, source_id = _stored_source(tmp_path)
    try:
        store.import_prepared_chapter_translations(project_source_id=source_id, translations=[_prepared(130, 'old')])
        with pytest.raises(ValueError, match='изменился после предпросмотра'):
            store.import_prepared_chapter_translations(project_source_id=source_id, translations=[
                _prepared(131, 'new nonconflicting'),
                _prepared(130, 'new conflicting', on_conflict='replace', expected_translation_hash='wrong'),
            ])
        assert store.get_source_chapter(source_id, 131) is None
        assert store.get_source_chapter(source_id, 130)['translated_text'] == 'old'
    finally:
        store.close()


def test_published_or_publishing_chapters_cannot_be_overwritten(tmp_path):
    store, _pid, source_id = _stored_source(tmp_path)
    try:
        store.import_prepared_chapter_translations(project_source_id=source_id, translations=[
            _prepared(130, 'Published'), _prepared(131, 'Publishing'),
        ])
        with store._lock:
            store._conn.execute(
                "UPDATE source_chapters SET publish_status = 'published' WHERE project_source_id = ? AND chapter_index = ?",
                (source_id, 130),
            )
            store._conn.execute(
                "UPDATE source_chapters SET publish_status = 'publishing' WHERE project_source_id = ? AND chapter_index = ?",
                (source_id, 131),
            )
            store._conn.commit()
        result = store.import_prepared_chapter_translations(project_source_id=source_id, translations=[
            _prepared(130, 'Replace published', on_conflict='replace', expected_translation_hash=sha256(b'Published').hexdigest()),
            _prepared(131, 'Replace publishing', on_conflict='replace', expected_translation_hash=sha256(b'Publishing').hexdigest()),
        ])
        assert result['imported'] == 0
        assert result['skipped_published'] == 2
        assert store.get_source_chapter(source_id, 130)['translated_text'] == 'Published'
        assert store.get_source_chapter(source_id, 131)['translated_text'] == 'Publishing'
    finally:
        store.close()


def test_invalid_input_is_atomic(tmp_path):
    store, _pid, source_id = _stored_source(tmp_path)
    try:
        with pytest.raises(ValueError, match='повторяющийся'):
            store.import_prepared_chapter_translations(project_source_id=source_id, translations=[
                _prepared(130, 'First'), _prepared(130, 'Second'),
            ])
        assert store.get_source_chapter(source_id, 130) is None
        with pytest.raises(ValueError, match='пуст'):
            store.import_prepared_chapter_translations(project_source_id=source_id, translations=[
                {'chapter_index': 130, 'translated_text': '', 'translated_html': '<p>empty</p>'},
            ])
        assert store.get_source_chapter(source_id, 130) is None
    finally:
        store.close()


def test_translation_only_source_identity_stable_and_publishable(tmp_path):
    project_db = tmp_path / 'project.sqlite3'
    source_db = tmp_path / 'china.sqlite3'
    store = ProjectStore(project_db)
    db = ChineseProjectsDatabase(source_db)
    try:
        account_id = store.add_account(login='Atarax', site_user_id=19001)
        pid = store.add_project(
            rulate_book_id=512345, rulate_url='https://tl.rulate.ru/book/512345',
            title_ru='Тест готовых переводов', account_id=account_id,
        )
        identity = imported_translation_source_identity(source_db, pid)
        assert identity == imported_translation_source_identity(source_db, pid)
        source_book_id = db.create_book(cn_title='Готовые переводы')
        db.add_or_update_source(book_id=source_book_id, domain=identity['domain'],
            book_url=identity['source_url'], external_book_id=identity['external_book_id'])
        source_id = store.add_or_update_source(
            project_id=pid, source_book_id=source_book_id,
            source_url=identity['source_url'], domain=identity['domain'],
            external_book_id=identity['external_book_id'], toc_count=0,
        )
        result = store.import_prepared_chapter_translations(project_source_id=source_id, translations=[
            _prepared(130, 'Ready 130'), _prepared(141, 'Ready 141'),
        ])
        assert result['created_source_rows'] == 2
        assert store.get_project_source(source_id)['toc_count'] == 2
        actual = store.list_source_chapter_metadata(source_id)
        assert [int(row['chapter_index']) for row in actual] == [130, 141]
        assert store.summarize_publishability(source_id, [130, 141])['ready'] == 2
        assert db.find_book_by_source(identity['domain'], identity['external_book_id'])['id'] == source_book_id
    finally:
        db.close()
        store.close()


def test_suggested_number_and_multiple_document_import(tmp_path):
    assert suggested_translation_chapter_index('Глава 450. Имя', 1) == 450
    assert suggested_translation_chapter_index('Chapter 99 - test', 1) == 99
    assert suggested_translation_chapter_index('0015. First', 1) == 15
    assert suggested_translation_chapter_index('Пролог', 2) == 2
    (tmp_path / 'Глава 10.txt').write_text('Глава 10. Заголовок\n\nТело десятой главы', encoding='utf-8')
    (tmp_path / 'Глава 9.txt').write_text('Глава 9. Заголовок\n\nТело девятой главы', encoding='utf-8')
    chapters = load_translation_documents_as_chapters(list(tmp_path.glob('*.txt')))
    assert [chapter['chapter_index'] for chapter in chapters] == [9, 10]
    assert chapters[0]['translated_text'].startswith('Тело девятой')
    assert all(chapter['translated_text'].strip() for chapter in chapters)
    assert len(import_translations_as_html(chapters)) == 2


def test_import_dialog_and_publishing_are_wired_to_same_source_toc():
    root = Path(__file__).resolve().parents[1] / 'src/full_cycle_app'
    shell = (root / 'projects/ui/card/shell.py').read_text(encoding='utf-8')
    dialogs = (root / 'projects/ui/dialogs.py').read_text(encoding='utf-8')
    main = (root / 'ui/main_window/projects.py').read_text(encoding='utf-8')
    assert 'QPushButton("📥 Загрузить перевод")' in shell
    assert 'source_actions.addWidget(self.import_translation_file_button)' in shell
    assert 'translation_file_import_requested = pyqtSignal(int)' in dialogs
    assert 'dialog.translation_file_import_requested.connect(self._import_translation_file_for_project)' in main
    assert "card.workspace_tabs.setCurrentIndex(1)" in main
    assert "entries = [dict(row) for row in states]" in main
    assert 'self._project_store.import_prepared_chapter_translations(' in main
