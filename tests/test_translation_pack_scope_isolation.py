from __future__ import annotations

import asyncio
import json

import pytest

from full_cycle_app.translation.gemini.api.errors import PartialGenerationError, ProvenanceConflictError
from full_cycle_app.translation.gemini.core.request_packing import TranslationPackCoordinator
from full_cycle_app.translation.gemini.core.translation_units import CoverageMap, SourceAtom, TargetSegment, assert_coverage_scope
from full_cycle_app.translation.gemini.core.worker_helpers.prompt_builder import PromptBuilder


class _ContextManager:
    def format_glossary_for_prompt(self, **kwargs):
        # Возвращает пустой glossary context для изолированного теста transport identity.
        return ""


class _ApiHandler:
    def __init__(self):
        # Сохраняет число физических provider calls для проверки batching без роста RPD.
        self.calls = 0

    async def execute_api_call(self, prompt, log_prefix, **kwargs):
        # Возвращает два ответа по request-local IDs, проверив columnar source envelope без потери ownership.
        self.calls += 1
        source_payload = json.loads(prompt.rsplit("SOURCE_ATOMS_JSON:\n", 1)[1].strip())
        assert source_payload["columns"][0] == "job_id"
        assert [row[0] for row in source_payload["rows"]] == ["r000001", "r000002"]
        return "\n".join((
            json.dumps({"job_id": "r000001", "segment_id": "s1", "covers": ["000001"], "translation": "Перевод A."}, ensure_ascii=False),
            json.dumps({"job_id": "r000002", "segment_id": "s1", "covers": ["000001"], "translation": "Перевод B."}, ensure_ascii=False),
        ))


class _Worker:
    def __init__(self):
        # Собирает минимальный worker contract для настоящего TranslationPackCoordinator.
        self.worker_id = "worker-0001"
        self.model_config = {}
        self.run_diagnostics = None
        self.prompt_builder = PromptBuilder("", _ContextManager(), False)
        self.api_handler_instance = _ApiHandler()



class _PartialApiHandler:
    def __init__(self):
        # Считает один provider start и возвращает только завершенный первый transport item.
        self.calls = 0

    async def execute_api_call(self, prompt, log_prefix, **kwargs):
        # Имитирует оборванный response после полного r000001, не подмешивая его соседнему caller.
        self.calls += 1
        partial = json.dumps({"job_id": "r000001", "segment_id": "s1", "covers": ["000001"], "translation": "Перевод A."}, ensure_ascii=False)
        raise PartialGenerationError("partial", partial, "MAX_TOKENS")


class _PartialWorker(_Worker):
    def __init__(self):
        # Переиспользует тот же coordinator contract с partial provider response.
        super().__init__()
        self.api_handler_instance = _PartialApiHandler()

def _unit(text: str) -> dict:
    # Строит один deterministic source atom с одинаковым atom_id в разных главах.
    return {"unit_id": "000001", "source_text": text, "render_domain_id": "d0", "source_unit_id": f"src:{text}"}


def test_multi_job_prompt_uses_request_local_ids_and_never_literal_multi_job() -> None:
    # Защищает output contract от прежнего literal job_id=MULTI_JOB и silent overwrite.
    builder = PromptBuilder("", _ContextManager(), False)
    prompt, atoms_by_job, _ = builder.prepare_translation_pack_for_api([
        {"job_id": "r000001", "source_html": "A", "source_units": [_unit("AAA")], "chapter_path": "a.xhtml", "source_unit_ids": ["a:1"]},
        {"job_id": "r000002", "source_html": "B", "source_units": [_unit("BBB")], "chapter_path": "b.xhtml", "source_unit_ids": ["b:1"]},
    ])
    assert list(atoms_by_job) == ["r000001", "r000002"]
    assert '"job_id":"MULTI_JOB"' not in prompt
    assert 'allowed job_id values are ["r000001","r000002"]' in prompt



def test_empty_translation_pack_fails_before_provider_call() -> None:
    # Не позволяет пустому transport envelope провалиться в template substitution или provider admission.
    builder = PromptBuilder("", _ContextManager(), False)
    with pytest.raises(ProvenanceConflictError, match="пустой translation RequestPack"):
        builder.prepare_translation_pack_for_api([])

def test_duplicate_request_local_id_fails_before_provider_call() -> None:
    # Запрещает atoms_by_job перезаписывать sibling chapter при collision transport identity.
    builder = PromptBuilder("", _ContextManager(), False)
    jobs = [
        {"job_id": "r1", "source_html": "A", "source_units": [_unit("AAA")], "chapter_path": "a.xhtml"},
        {"job_id": "r1", "source_html": "B", "source_units": [_unit("BBB")], "chapter_path": "b.xhtml"},
    ]
    with pytest.raises(ProvenanceConflictError, match="duplicate request-local job_id"):
        builder.prepare_translation_pack_for_api(jobs)


def test_two_chapters_with_local_j0_share_one_request_but_keep_coverage_owned() -> None:
    # Воспроизводит исходную collision j0 и доказывает per-caller source ownership после одного provider request.
    async def scenario():
        worker = _Worker()
        coordinator = TranslationPackCoordinator(worker)
        first, second = await asyncio.gather(
            coordinator.submit(source_html="A", source_units=[_unit("AAA")], chapter_path="a.xhtml", source_unit_ids=["a:1"], job_id="j0"),
            coordinator.submit(source_html="B", source_units=[_unit("BBB")], chapter_path="b.xhtml", source_unit_ids=["b:1"], job_id="j0"),
        )
        return worker, first[0], second[0]

    worker, first, second = asyncio.run(scenario())
    assert worker.api_handler_instance.calls == 1
    assert first.job_id == second.job_id == "j0"
    assert [atom.chapter_id for atom in first.atoms] == ["a.xhtml"]
    assert [atom.source_text for atom in first.atoms] == ["AAA"]
    assert [atom.chapter_id for atom in second.atoms] == ["b.xhtml"]
    assert [atom.source_text for atom in second.atoms] == ["BBB"]
    assert first.segments[0].translation == "Перевод A."
    assert second.segments[0].translation == "Перевод B."


def test_scope_gate_rejects_foreign_coverage_before_render_or_debt() -> None:
    # Доказывает fail-closed boundary даже если будущий regression снова неверно маршрутизирует CoverageMap.
    expected = [SourceAtom("j0", "000001", "AAA", 0, chapter_id="a.xhtml", render_domain_id="d0", source_unit_id="a:1")]
    foreign_atom = SourceAtom("j0", "000001", "BBB", 0, chapter_id="b.xhtml", render_domain_id="d0", source_unit_id="b:1")
    foreign = CoverageMap("j0", (foreign_atom,), [TargetSegment("j0", "s1", ("000001",), "Чужой перевод")], [])
    with pytest.raises(ProvenanceConflictError, match="INTERNAL_SCOPE_MISMATCH"):
        assert_coverage_scope(foreign, expected)


def test_partial_pack_salvages_only_completed_transport_item() -> None:
    # Не позволяет complete prefix r000001 попасть в sibling r000002 при partial streaming/nonstream response.
    async def scenario():
        # Запускает два local j0 jobs и возвращает результаты с сохранением исключения unresolved sibling.
        worker = _PartialWorker()
        coordinator = TranslationPackCoordinator(worker)
        results = await asyncio.gather(
            coordinator.submit(source_html="A", source_units=[_unit("AAA")], chapter_path="a.xhtml", source_unit_ids=["a:1"], job_id="j0"),
            coordinator.submit(source_html="B", source_units=[_unit("BBB")], chapter_path="b.xhtml", source_unit_ids=["b:1"], job_id="j0"),
            return_exceptions=True,
        )
        return worker, results

    worker, results = asyncio.run(scenario())
    assert worker.api_handler_instance.calls == 1
    assert results[0][0].atoms[0].chapter_id == "a.xhtml"
    assert results[0][0].segments[0].translation == "Перевод A."
    assert isinstance(results[1], PartialGenerationError)


def test_translation_pack_rebinds_diagnostics_to_explicit_pack_scope() -> None:
    import contextvars

    class Diagnostics:
        def __init__(self):
            self.task = contextvars.ContextVar('test-pack-task', default=None)
            self.seen = None

        def bind_task(self, task_info):
            task_id, payload = task_info
            return self.task.set({'task_id': str(task_id), 'task_type': payload[0], 'payload': payload})

        def reset_task(self, token):
            if token is not None:
                self.task.reset(token)

        def current_task_snapshot(self):
            value = self.task.get()
            return dict(value) if isinstance(value, dict) else None

        def bind_task_snapshot(self, value):
            return self.task.set(dict(value) if isinstance(value, dict) else None)

        def current_api_call_id(self):
            return None

        def annotate_api_call(self, *args, **kwargs):
            return None

        def packing_telemetry_snapshot(self):
            return None

    class Api:
        async def execute_api_call(self, prompt, log_prefix, **kwargs):
            diagnostics.seen = diagnostics.current_task_snapshot()
            return '\n'.join((
                json.dumps({'job_id': 'r000001', 'segment_id': 's1', 'covers': ['000001'], 'translation': 'A'}, ensure_ascii=False),
                json.dumps({'job_id': 'r000002', 'segment_id': 's1', 'covers': ['000001'], 'translation': 'B'}, ensure_ascii=False),
            ))

    diagnostics = Diagnostics()
    worker = _Worker()
    worker.run_diagnostics = diagnostics
    worker.api_handler_instance = Api()
    coordinator = TranslationPackCoordinator(worker)

    async def submit_one(task_id, chapter, text):
        token = diagnostics.bind_task((task_id, ('epub', 'book.epub', chapter)))
        try:
            return await coordinator.submit(
                source_html=text,
                source_units=[_unit(text)],
                chapter_path=chapter,
                source_unit_ids=[f'{chapter}:1'],
                job_id='j0',
            )
        finally:
            diagnostics.reset_task(token)

    async def scenario():
        return await asyncio.gather(
            submit_one('task-a', 'a.xhtml', 'AAA'),
            submit_one('task-b', 'b.xhtml', 'BBB'),
        )

    asyncio.run(scenario())
    assert diagnostics.seen['task_type'] == 'translation_pack'
    assert diagnostics.seen['task_id'].startswith('pack:translation-')
    children = diagnostics.seen['payload'][1]['children']
    assert {child['task_id'] for child in children} == {'task-a', 'task-b'}
    assert {child['chapter_path'] for child in children} == {'a.xhtml', 'b.xhtml'}
