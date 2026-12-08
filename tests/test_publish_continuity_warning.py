from full_cycle_app.publishing.continuity import analyze_publish_selection, format_publish_gap_summary


def _chapter(index: int, *, published: bool = False, parse_status: str = "saved", translation_status: str = "translated", translated_len: int = 100, title: str = "", translation_error: str = "") -> dict:
    # Создаёт минимальную TOC-строку для executable contracts предупреждения о разрыве выкладки.
    return {
        "chapter_index": index,
        "chapter_title": title or f"Глава {index}",
        "publish_status": "published" if published else "",
        "parse_status": parse_status,
        "translation_status": translation_status,
        "translated_text_len": translated_len,
        "translation_error": translation_error,
    }


def test_failed_translation_warns_but_does_not_remove_later_selected_chapter():
    # Ошибка 110 перед выбранной 111 должна давать предупреждение, а не hard-block выбранного списка.
    rows = [
        _chapter(109, published=True),
        _chapter(110, translation_status="failed", translated_len=0, translation_error="Gemini error"),
        _chapter(111),
    ]
    result = analyze_publish_selection(rows, [111])
    assert result["broken"] is True
    assert [gap["chapter_index"] for gap in result["gaps"]] == [110]
    assert "ошибка перевода" in result["gaps"][0]["reason"]
    assert result["last_selected_index"] == 111


def test_technical_source_chapter_can_be_explicitly_skipped_after_warning():
    # Несобранная техническая 110 должна лишь попасть в warning перед выбранной 111.
    rows = [
        _chapter(109, published=True),
        _chapter(110, parse_status="", translation_status="", translated_len=0, title="Служебная страница"),
        _chapter(111),
    ]
    result = analyze_publish_selection(rows, [111])
    assert result["broken"] is True
    assert result["gaps"] == [{"chapter_index": 110, "chapter_title": "Служебная страница", "reason": "source не собран"}]
    assert "#110 — Служебная страница" in format_publish_gap_summary(result)


def test_unchecked_ready_chapter_is_reported_as_current_publish_gap():
    # Снятая галочка с готовой 110 перед выбранной 111 должна отличаться от ошибки перевода.
    rows = [_chapter(109, published=True), _chapter(110), _chapter(111)]
    result = analyze_publish_selection(rows, [111])
    assert result["broken"] is True
    assert result["gaps"][0]["chapter_index"] == 110
    assert result["gaps"][0]["reason"] == "не выбрана для текущей выкладки"


def test_published_later_chapter_advances_frontier_past_old_intentional_gap():
    # После подтверждённого пропуска 110 и уже опубликованной 111 следующая 112 не должна снова предупреждать о 110.
    rows = [
        _chapter(109, published=True),
        _chapter(110, parse_status="", translation_status="", translated_len=0, title="Служебная страница"),
        _chapter(111, published=True),
        _chapter(112),
    ]
    result = analyze_publish_selection(rows, [112])
    assert result["broken"] is False
    assert result["gaps"] == []
    assert result["frontier_index"] == 111


def test_stopping_current_publish_at_earlier_chapter_is_not_a_gap():
    # Выбор только 110 при готовой 111 означает «выложить пока до 110», а не нарушение непрерывности.
    rows = [_chapter(109, published=True), _chapter(110), _chapter(111)]
    result = analyze_publish_selection(rows, [110])
    assert result["broken"] is False
    assert result["gaps"] == []
