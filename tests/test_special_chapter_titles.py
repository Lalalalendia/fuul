from pathlib import Path

from full_cycle_app.sources.chapter_titles import (
    classify_chapter_title,
    classify_chapter_title_pair,
    extract_translated_title_from_html,
)
from full_cycle_app.publishing.continuity import analyze_publish_selection, format_publish_gap_summary
from full_cycle_app.sources.parsers.site_profiles import ChapterTitleRules, SiteParserProfile, SiteParserProfileStore


def test_real_bonus_examples_are_classified_on_both_languages() -> None:
    # Проверяет реальные примеры пользователя на китайском и русском без привязки к номеру главы.
    assert classify_chapter_title("第44章 装神弄鬼组合（加更！）")["category"] == "extra_update"
    assert classify_chapter_title("第70章 領先的生物學(為打賞的讀者加更)")["category"] == "sponsor_bonus"
    assert classify_chapter_title("Глава 93. Встреча с Джем (бонусная глава!)")["category"] == "bonus"
    assert classify_chapter_title("Глава 65. Бури в Шикзале (Дополнительная глава для читателей, сделавших пожертвования!)")["category"] == "sponsor_bonus"


def test_side_story_is_not_mixed_with_extra_update() -> None:
    # Сохраняет отдельный класс для番外/外传, чтобы side story не считалась донатной или внеплановой главой.
    result = classify_chapter_title("第101章 番外篇：多年以后")
    assert result["category"] == "side_story"


def test_bracketed_marker_has_high_confidence() -> None:
    # Маркер внутри типовых скобок должен давать высокий confidence, но скобки без маркера не классифицируют главу сами.
    special = classify_chapter_title("第44章 标题（加更！）")
    ordinary = classify_chapter_title("第44章 标题（她终于回来了）")
    assert special["confidence"] == "high"
    assert ordinary["category"] == "normal"


def test_source_target_comparison_detects_lost_added_and_confirmed_marker() -> None:
    # Различает сохранённый маркер, потерю при переводе и маркер, добавленный только переводом.
    confirmed = classify_chapter_title_pair("第44章 标题（加更！）", "Глава 44. Название (Дополнительная глава!)")
    lost = classify_chapter_title_pair("第44章 标题（加更！）", "Глава 44. Название")
    added = classify_chapter_title_pair("第44章 标题", "Глава 44. Название (Бонусная глава!)")
    assert confirmed["consistency"] == "confirmed"
    assert lost["consistency"] == "marker_lost"
    assert added["consistency"] == "marker_added"


def test_translated_heading_is_extracted_without_body_text() -> None:
    # Берёт именно heading перевода для source↔target сравнения, а не случайное слово из body главы.
    html = "<body><h1>Глава 44. Название (Дополнительная глава!)</h1><p>В тексте обычная глава.</p></body>"
    assert extract_translated_title_from_html(html) == "Глава 44. Название (Дополнительная глава!)"


def test_title_rules_are_editable_and_survive_site_profile_save(tmp_path: Path) -> None:
    # Глобальные двуязычные маркеры сохраняются рядом с site profiles и не стираются последующим save_profiles.
    store = SiteParserProfileStore(data_dir=tmp_path / "data")
    rules = ChapterTitleRules().normalized()
    rules.categories["bonus"]["target"] = ["подарочная глава"]
    store.save_settings(
        [SiteParserProfile(name="Example", domains=["example.com"], toc_link_css=["a"], chapter_content_css=["#text"])],
        rules,
    )
    store.save_profiles(store.load_profiles())
    loaded = store.load_title_rules()
    assert loaded.categories["bonus"]["target"] == ["подарочная глава"]
    assert classify_chapter_title("Глава 1 (подарочная глава)", loaded)["category"] == "bonus"


def test_publish_gap_summary_explains_detected_special_chapter() -> None:
    # При осознанном перескоке warning показывает, что пропущенная глава похожа на дополнительную, но не блокирует автоматически.
    rows = [
        {"chapter_index": 44, "chapter_title": "第44章 标题（加更！）", "publish_status": "", "parse_status": "saved", "translation_status": "translated", "translated_text_len": 100},
        {"chapter_index": 45, "chapter_title": "第45章 正常", "publish_status": "", "parse_status": "saved", "translation_status": "translated", "translated_text_len": 100},
    ]
    result = analyze_publish_selection(rows, [45])
    assert result["broken"] is True
    assert result["gaps"][0]["chapter_type"] == "extra_update"
    assert "Доп. глава" in format_publish_gap_summary(result)
