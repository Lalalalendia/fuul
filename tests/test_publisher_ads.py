from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.advertising.block import build_ad_block


ROOT = Path(__file__).resolve().parents[1]
CARD = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "dialogs.py"
CONTROLLER = ROOT / "src" / "full_cycle_app" / "publishing" / "controller.py"
WORKER = ROOT / "src" / "full_cycle_app" / "publishing" / "worker.py"
FRAGMENT = ROOT / "src" / "full_cycle_app" / "advertising" / "fragment.py"


def _add_project(store: ProjectStore, *, account_id: int, book_id: int, title: str, cover: str = "") -> int:
    # Создаёт Rulate project и при необходимости materialize-ит cover через TOC snapshot API.
    project_id = store.add_project(
        rulate_book_id=book_id,
        rulate_url=f"https://tl.rulate.ru/book/{book_id}",
        title_ru=title,
        account_id=account_id,
    )
    if cover:
        store.replace_rulate_chapter_snapshot(project_id, [], cover_url=cover)
    return project_id


def test_ad_pool_excludes_current_project_and_block_is_deterministic(tmp_path: Path) -> None:
    # Проверяет актуальный контракт: в пул входят другие проекты с проверенной обложкой, ротация стабильна по chapter URL.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="ads", site_user_id=99)
        current = _add_project(store, account_id=account_id, book_id=100, title="Текущая")
        first = _add_project(store, account_id=account_id, book_id=101, title="Первая", cover="https://img.example/101.jpg")
        second = _add_project(store, account_id=account_id, book_id=102, title="Вторая", cover="https://img.example/102.jpg")
        pool = store.list_ad_projects(exclude_project_id=current)
        assert {row["id"] for row in pool} == {first, second}
        html_a, chosen_a = build_ad_block(pool, seed_text="https://tl.rulate.ru/book/100/777")
        html_b, chosen_b = build_ad_block(pool, seed_text="https://tl.rulate.ru/book/100/777")
        assert html_a == html_b
        assert [row["id"] for row in chosen_a] == [row["id"] for row in chosen_b]
        assert "Текущая" not in html_a
        assert "Первая" in html_a and "Вторая" in html_a
    finally:
        store.close()


def test_publish_ui_has_independent_free_and_paid_ad_flags() -> None:
    # Проверяет две независимые галочки автоматической рекламы в project publish controls.
    source = read_feature_source(CARD)
    assert 'QCheckBox("в бесплатные")' in source
    assert 'QCheckBox("в платные")' in source
    assert '"ads_free": self.publish_ads_free_check.isChecked()' in source
    assert '"ads_paid": self.publish_ads_paid_check.isChecked()' in source


def test_publisher_controller_passes_other_project_pool_and_ad_policy_to_worker() -> None:
    # Проверяет controller boundary: current project исключён из пула до запуска browser worker.
    source = read_feature_source(CONTROLLER)
    assert "list_ad_projects(exclude_project_id=request.project_id)" in source
    assert "ads_free=bool(request.ads_free)" in source
    assert "ads_paid=bool(request.ads_paid)" in source
    assert "ad_pool=ad_pool" in source


def test_ad_is_appended_only_after_translation_text_is_verified() -> None:
    # Фиксирует порядок: wait_text_saved проходит до создания второго рекламного fragment.
    source = read_feature_source(WORKER)
    saved_pos = source.index('if not saved:\n                        raise RuntimeError("Текст главы не появился")')
    ad_pos = source.index("append_ad_fragment(page, ad_html")
    assert saved_pos < ad_pos
    assert "self._ads_paid if self.is_paid else self._ads_free" in source
    assert "Реклама: создаю второй fragment" in source


def test_ad_fragment_uses_proven_old_add_plus_save_arrow_source_submit_sequence() -> None:
    # Защищает старые Rulate fragment selectors вместо изобретения нового DOM flow.
    source = read_feature_source(FRAGMENT)
    for token in (
        'a.add[title*="Добавить фрагмент"]',
        'page.locator("a.xp")',
        'has_text=re.compile(r"^Сохранить$")',
        "icon-arrow-right",
        "a.cke_button__source",
        "textarea.cke_source",
        "#sendTranslate",
    ):
        assert token in source
