from __future__ import annotations
from source_contracts import read_feature_source

import asyncio
import json
from pathlib import Path

from full_cycle_app.translation.gemini.core.request_packing import RequestPack, TranslationPackCoordinator, debt_work_item, parse_debt_pack_response
from full_cycle_app.translation.gemini.core.translation_units import CoverageMap, SourceAtom, TargetSegment, _recovery_duplicate_debts, target_contamination_suspected
from full_cycle_app.translation.gemini.core.worker_helpers.prompt_builder import PromptBuilder


LEFT_TARGET = "Заметив, что Фьюри остаётся безучастным, Эндрю многозначительно посмотрел на Наташу. Мне довольно трудно объяснить вам, что именно информация — самая драгоценная вещь во Вселенной."
RIGHT_TARGET = "Мне на самом деле трудно объяснить вам, что информация — это самое ценное во Вселенной, — сказал Эндрю Наташе, заметив, что Фьюри остаётся безучастным."


class _ContextManager:
    def format_glossary_for_prompt(self, **kwargs):
        # Возвращает пустой glossary context для проверки contamination guard без внешнего состояния.
        return ""


class _ContaminatedApiHandler:
    def __init__(self):
        # Считает физические provider calls для проверки сохранения cross-chapter batching.
        self.calls = 0

    async def execute_api_call(self, prompt, log_prefix, **kwargs):
        # Возвращает два структурно корректных items, где второй target перефразирует содержимое первого.
        self.calls += 1
        return "\n".join((
            json.dumps({"job_id": "r000001", "segment_id": "s1", "covers": ["000001"], "translation": LEFT_TARGET}, ensure_ascii=False),
            json.dumps({"job_id": "r000002", "segment_id": "s1", "covers": ["000001"], "translation": RIGHT_TARGET}, ensure_ascii=False),
        ))


class _Worker:
    def __init__(self):
        # Собирает минимальный worker contract для настоящего translation pack contamination path.
        self.worker_id = "worker-0001"
        self.model_config = {}
        self.run_diagnostics = None
        self.prompt_builder = PromptBuilder("", _ContextManager(), False)
        self.api_handler_instance = _ContaminatedApiHandler()


def _unit(text: str) -> dict:
    # Строит один source atom для независимых chapter-local j0 jobs.
    return {"unit_id": "000001", "source_text": text, "render_domain_id": "d0", "source_unit_id": f"src:{text}"}


def _debt_row(debt_id: str, chapter: str, source: str) -> dict:
    # Строит независимый repair debt для cross-item semantic bleed regression.
    return {
        "debt_id": debt_id,
        "parent_task_id": f"parent-{debt_id}",
        "debt_kind": "missing",
        "job_id": "j0",
        "chapter_path": chapter,
        "payload": {"atom_ids": ["000001"], "source_texts": [source]},
        "source_chars": len(source),
        "created_at": 1.0,
    }


def test_screenshot_like_paraphrased_duplicate_is_detected() -> None:
    # Фиксирует наблюдавшийся класс дубля, где смысл повторен с перестановкой слов, а не literal copy-paste.
    assert target_contamination_suspected(LEFT_TARGET, RIGHT_TARGET, "独立源文本甲", "完全不同的源文本乙") is True


def test_short_dialogue_and_repeated_source_are_not_false_positives() -> None:
    # Глобальный contamination guard не должен ловить обычные короткие совпадения между независимыми jobs.
    assert target_contamination_suspected("Да.", "Да.", "是", "不") is False
    assert target_contamination_suspected("Верю, конечно верю!", "Верю, конечно верю!", "甲", "乙") is False
    # Short mode включается только в локальном recovery, где соседство atom scopes уже доказано.
    assert target_contamination_suspected(
        "Верю, конечно верю!", "Верю, конечно верю!", "甲", "乙", short_spillover=True
    ) is True
    assert target_contamination_suspected(LEFT_TARGET, LEFT_TARGET, "相同的源文本", "相同的源文本") is False


def test_shared_character_names_without_meaning_overlap_are_not_flagged() -> None:
    # Не считает контаминацией обычную стилистическую близость с теми же персонажами и разным смыслом.
    left = "Эндрю посмотрел на Наташу и спокойно объяснил, что новая технология поможет их цивилизации быстрее исследовать далёкие планеты и экономить ресурсы во время полётов."
    right = "Эндрю снова обратился к Наташе, но теперь разговор касался детей Барбары, их здоровья и того, какие лекарства смогут помочь семье после возвращения домой."
    assert target_contamination_suspected(left, right, "源文本一完全不同", "源文本二完全不同") is False


def test_adjacent_translation_duplicate_creates_pair_completeness_debt() -> None:
    # Перепереводит оба соседних atom scope вместе, не удаляя эвристически выбранную половину текста.
    atoms = (
        SourceAtom("j0", "000001", "源文本甲", 0, chapter_id="chapter.xhtml", render_domain_id="d0", source_unit_id="u1"),
        SourceAtom("j0", "000002", "源文本乙", 1, chapter_id="chapter.xhtml", render_domain_id="d0", source_unit_id="u2"),
    )
    coverage = CoverageMap("j0", atoms, [
        TargetSegment("j0", "s1", ("000001",), LEFT_TARGET),
        TargetSegment("j0", "s2", ("000002",), RIGHT_TARGET),
    ], [])
    debts = _recovery_duplicate_debts(coverage)
    assert len(debts) == 1
    assert debts[0].debt_kind == "completeness"
    assert debts[0].atom_ids == ("000001", "000002")
    assert debts[0].reason == "adjacent_target_contamination_suspected"


def test_debt_batch_requeues_only_later_contaminated_item() -> None:
    # Сохраняет хороший repair item и отклоняет только более поздний target с подозрительным cross-debt overlap.
    first = debt_work_item(_debt_row("d1", "a.xhtml", "独立源文本甲"), now=2.0)
    second = debt_work_item(_debt_row("d2", "b.xhtml", "完全不同的源文本乙"), now=2.0)
    pack = RequestPack("p1", "missing", [first, second], first.source_chars + second.source_chars, first.expected_output_chars + second.expected_output_chars)
    raw = "\n".join((
        json.dumps({"debt_id": "d1", "segments": [{"covers": ["000001"], "translation": LEFT_TARGET}]}, ensure_ascii=False),
        json.dumps({"debt_id": "d2", "segments": [{"covers": ["000001"], "translation": RIGHT_TARGET}]}, ensure_ascii=False),
    ))
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert set(accepted) == {"d1"}
    assert errors["d2"].startswith("CROSS_ITEM_CONTAMINATION_SUSPECTED")


def test_translation_pack_marks_only_later_contaminated_scope_missing_without_extra_request() -> None:
    # Сохраняет один physical Gemini request, но не позволяет подозрительному sibling target попасть в render path.
    async def scenario():
        # Запускает две главы одновременно, чтобы проверить guard после request-local routing и до caller render.
        worker = _Worker()
        coordinator = TranslationPackCoordinator(worker)
        first, second = await asyncio.gather(
            coordinator.submit(source_html="A", source_units=[_unit("独立源文本甲")], chapter_path="a.xhtml", source_unit_ids=["a:1"], job_id="j0"),
            coordinator.submit(source_html="B", source_units=[_unit("完全不同的源文本乙")], chapter_path="b.xhtml", source_unit_ids=["b:1"], job_id="j0"),
        )
        return worker, first[0], second[0]

    worker, first, second = asyncio.run(scenario())
    assert worker.api_handler_instance.calls == 1
    assert first.missing_atom_ids == []
    assert len(first.segments) == 1
    assert second.missing_atom_ids == ["000001"]
    assert second.segments == []
    assert second.invalid_segments[-1]["reason"] == "cross_item_contamination_suspected"


def test_contamination_repair_is_limited_to_one_requeue() -> None:
    # Не допускает бесконечный semantic repair loop: второе contamination-срабатывание становится terminal.
    text = read_feature_source(Path("src/full_cycle_app/translation/gemini/core/task_manager.py"))
    block = text.split("def complete_translation_debt_pack", 1)[1].split("def get_translation_debt_results", 1)[0]
    assert "error_text.startswith('CROSS_ITEM_CONTAMINATION_SUSPECTED') and attempts >= 2" in block


def test_later_overlapping_cover_does_not_erase_first_proven_segment():
    from full_cycle_app.translation.gemini.core.translation_units import reconcile_coverage_response
    atoms = [
        SourceAtom('j0', '000058', '我只是想加入兄弟會。', 0, render_domain_id='p:58'),
        SourceAtom('j0', '000059', '紅魔鬼帶著他瞬移離開。', 1, render_domain_id='p:59'),
    ]
    raw = '\n'.join((
        json.dumps({'segment_id': 's000058', 'covers': ['000058'], 'translation': 'Я лишь хочу вступить в ваше Братство.'}, ensure_ascii=False),
        json.dumps({'segment_id': 's000059', 'covers': ['000058'], 'translation': 'Азазель коснулся его плеча и телепортировался.'}, ensure_ascii=False),
    ))
    coverage = reconcile_coverage_response(raw, atoms)
    assert len(coverage.segments) == 1
    assert coverage.segments[0].covers == ('000058',)
    assert 'Братство' in coverage.segments[0].translation
    assert coverage.missing_atom_ids == ['000059']
    assert coverage.invalid_segments[-1]['reason'] == 'overlapping_coverage_later_segment_rejected'


def test_post_repair_gate_rejects_new_adjacent_duplicate_but_allows_existing_repetition():
    from full_cycle_app.translation.gemini.utils.targeted_repair import _post_repair_contamination_error
    source = '<body><p>第一句完全不同。</p><p>第二句也不同。</p></body>'
    before = '<body><p>Первое предложение имеет отдельный смысл и описывает движение героя.</p><p>Второе предложение сообщает совсем другой факт о месте действия.</p></body>'
    after = '<body><p>Первое предложение имеет отдельный смысл и описывает движение героя.</p><p>Первое предложение имеет отдельный смысл и описывает движение героя.</p></body>'
    error = _post_repair_contamination_error(source, before, after, ['TGT_000001'])
    assert error and 'new adjacent duplicate/spillover' in error

    repeated_source = '<body><p>同一句重复文本。</p><p>同一句重复文本。</p></body>'
    repeated_before = '<body><p>Повтор.</p><p>Другая версия.</p></body>'
    repeated_after = '<body><p>Это намеренно повторённая авторская фраза достаточно длинная для проверки.</p><p>Это намеренно повторённая авторская фраза достаточно длинная для проверки.</p></body>'
    assert _post_repair_contamination_error(repeated_source, repeated_before, repeated_after, ['TGT_000001']) is None
