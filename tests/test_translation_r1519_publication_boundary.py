from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import (
    _repair_impossible_quoted_period_boundaries,
    finalize_publication_html,
)


def test_publication_fallback_repairs_diagnostics6_quoted_period_lowercase_continuation():
    target = '<html><body><p>И в глазах Сяло эта новость о «тайной казни.»</p><p>вовсе не походила на объявление войны мутантам.</p></body></html>'
    result = _repair_impossible_quoted_period_boundaries(target)
    assert '«тайной казни» вовсе не походила на объявление войны мутантам.' in result
    assert '«тайной казни.»' not in result
    assert '</p><p>вовсе не походила' not in result


def test_publication_fallback_is_active_even_without_optional_prettify():
    source = '<html><body><p>所谓秘密处决</p><p>在夏洛看来并不像宣战。</p></body></html>'
    target = '<html><body><p>Эта новость о «тайной казни.»</p><p>вовсе не походила на объявление войны.</p></body></html>'
    result = finalize_publication_html(source, target, current_chapter_path='chapter_000020.xhtml')
    assert '<p>Эта новость о «тайной казни» вовсе не походила на объявление войны.</p>' in result


def test_publication_fallback_does_not_touch_valid_quoted_sentence_boundary():
    target = '<html><body><p>Он назвал операцию «Тайная казнь».</p><p>Следующая сцена началась утром.</p></body></html>'
    assert _repair_impossible_quoted_period_boundaries(target) == target


def test_publication_fallback_does_not_touch_lowercase_after_normal_period_outside_quote():
    target = '<html><body><p>Он закончил фразу.</p><p>продолжение с ошибочным регистром.</p></body></html>'
    assert _repair_impossible_quoted_period_boundaries(target) == target


def test_publication_fallback_does_not_cross_non_whitespace_container_boundary():
    target = '<html><body><p>Это «тайная казнь.»</p><hr/><p>вовсе не объявление войны.</p></body></html>'
    assert _repair_impossible_quoted_period_boundaries(target) == target
