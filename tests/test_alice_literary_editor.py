from __future__ import annotations

import json
from pathlib import Path

from full_cycle_app.quality.alice_literary import (
    ALICE_PROVIDER_MODEL_ID,
    apply_alice_literary_changes,
    build_alice_literary_windows,
    merge_alice_literary_results,
    parse_alice_literary_response,
)


def _first_window(html: str, glossary=None):
    windows = build_alice_literary_windows(html, glossary=glossary or [], chapter_label="Глава 1")
    assert windows
    return windows[0]


def test_alice_literary_window_locks_title_and_exposes_paragraph_slots() -> None:
    window = _first_window(
        "<html><body><h1>Глава 1</h1><p>Старина Тан пришёл.</p><p>— Привет.</p></body></html>",
        glossary=[{"rus": "Тан Фанцзин"}],
    )
    rows = window.payload["target_slots"]
    assert rows[0]["tag"] == "h1"
    assert rows[0]["editable"] is False
    assert any(row["tag"] == "p" and row["editable"] for row in rows)
    assert "Тан Фанцзин" in window.payload["glossary_locks"]
    assert "merge_next" in window.prompt
    assert "не переписывай" in window.prompt.lower()


def test_alice_literary_parser_accepts_grounded_replace_and_rejects_number_or_glossary_drift() -> None:
    window = _first_window(
        "<html><body><h1>Глава</h1><p>Тан Фанцзин заплатил 300 рублей и ответил ответом.</p></body></html>",
        glossary=[{"rus": "Тан Фанцзин"}],
    )
    slot = next(row for row in window.payload["target_slots"] if row["editable"])
    valid = {
        "action": "replace",
        "target_slot_id": slot["target_slot_id"],
        "edited_text": "Тан Фанцзин заплатил 300 рублей и ответил.",
        "category": "TAUTOLOGY",
        "reason": "Убрана явная тавтология.",
        "confidence": 0.96,
    }
    changed_number = dict(valid, edited_text="Тан Фанцзин заплатил 400 рублей и ответил.")
    removed_name = dict(valid, edited_text="Он заплатил 300 рублей и ответил.")
    parsed = parse_alice_literary_response(
        json.dumps({"changes": [valid, changed_number, removed_name]}, ensure_ascii=False),
        window.payload,
    )
    assert len(parsed["changes"]) == 1
    assert parsed["changes"][0]["safe_to_apply"] is True
    reasons = {item["reason"] for item in parsed["rejected_changes"]}
    assert "numbers_changed" in reasons
    assert any(reason.startswith("glossary_removed:") for reason in reasons)


def test_alice_literary_merge_requires_exact_adjacent_paragraph_and_applies_dom_safely() -> None:
    html = (
        '<html><body><h1>Глава 1</h1>'
        '<p>— Достаточно…</p>'
        '<p>— …вполне достаточно.</p>'
        '<p>Следующий абзац.</p></body></html>'
    )
    window = _first_window(html)
    editable = [row for row in window.payload["target_slots"] if row["editable"]]
    raw = {
        "changes": [{
            "action": "merge_next",
            "target_slot_id": editable[0]["target_slot_id"],
            "next_target_slot_id": editable[1]["target_slot_id"],
            "edited_text": "— Вполне достаточно.",
            "category": "DIALOGUE_FRAGMENT",
            "reason": "Одна реплика была искусственно разорвана на два абзаца.",
            "confidence": 0.99,
        }]
    }
    parsed = parse_alice_literary_response(json.dumps(raw, ensure_ascii=False), window.payload)
    assert len(parsed["changes"]) == 1
    rendered, plain, applied = apply_alice_literary_changes(html, parsed["changes"])
    assert applied == 1
    assert rendered.count("<p>") == 2
    assert "— Вполне достаточно." in rendered
    assert "— …вполне достаточно." not in rendered
    assert "Следующий абзац." in plain
    assert "Глава 1" in plain


def test_alice_literary_merge_rejects_non_adjacent_slot() -> None:
    window = _first_window("<html><body><p>Первый.</p><p>Второй.</p><p>Третий.</p></body></html>")
    rows = [row for row in window.payload["target_slots"] if row["editable"]]
    raw = {"changes": [{
        "action": "merge_next",
        "target_slot_id": rows[0]["target_slot_id"],
        "next_target_slot_id": rows[2]["target_slot_id"],
        "edited_text": "Первый. Третий.",
        "category": "DIALOGUE_FRAGMENT",
        "reason": "bad",
        "confidence": 0.99,
    }]}
    parsed = parse_alice_literary_response(json.dumps(raw, ensure_ascii=False), window.payload)
    assert parsed["changes"] == []
    assert parsed["rejected_changes"][0]["reason"] == "next_slot_not_adjacent"


def test_alice_literary_cross_window_deduplicates_and_blocks_overlapping_actions() -> None:
    a = {
        "changes": [{
            "action": "replace", "target_slot_id": "TGT_000001", "next_target_slot_id": "",
            "before_text": "A", "next_before_text": "", "edited_text": "B",
            "category": "STYLE_FLOW", "reason": "x", "confidence": 0.91, "safe_to_apply": True,
        }],
        "rejected_changes": [],
    }
    b = {
        "changes": [
            dict(a["changes"][0], confidence=0.97, edited_text="C"),
            {
                "action": "merge_next", "target_slot_id": "TGT_000001", "next_target_slot_id": "TGT_000002",
                "before_text": "A", "next_before_text": "D", "edited_text": "A D",
                "category": "DIALOGUE_FRAGMENT", "reason": "y", "confidence": 0.90, "safe_to_apply": True,
            },
        ],
        "rejected_changes": [],
    }
    merged = merge_alice_literary_results([a, b])
    assert len(merged["changes"]) == 1
    assert merged["changes"][0]["edited_text"] == "C"
    assert any(item["reason"] == "cross_window_overlap" for item in merged["rejected_changes"])



def test_alice_literary_rejects_free_style_rewrite_inside_legal_rule_slot() -> None:
    window = _first_window("<html><body><p>Согласно статье 122 ГПК суд обязан принять заявление.</p></body></html>")
    slot = next(row for row in window.payload["target_slots"] if row["editable"])
    raw = {"changes": [{
        "action": "replace",
        "target_slot_id": slot["target_slot_id"],
        "edited_text": "По статье 122 ГПК суд обязан принять заявление.",
        "category": "STYLE_FLOW",
        "reason": "Сделать фразу короче.",
        "confidence": 0.97,
    }]}
    parsed = parse_alice_literary_response(json.dumps(raw, ensure_ascii=False), window.payload)
    assert parsed["changes"] == []
    assert parsed["rejected_changes"][0]["reason"] == "legal_slot_style_guard"

def test_bundled_alice_provider_is_complete_and_versioned() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app" / "integrations" / "alice_provider"
    required = {"client.py", "config.py", "protocol.py", "streaming.py", "session.py", "conversations.py", "__init__.py"}
    assert required.issubset({path.name for path in root.iterdir() if path.is_file()})
    init = (root / "__init__.py").read_text(encoding="utf-8")
    assert '__version__ = "0.9.0"' in init
    assert ALICE_PROVIDER_MODEL_ID == "alice-direct-0.9.0"


def test_post_review_ui_has_separate_alice_apply_path_not_gemini_key_path() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "src" / "full_cycle_app" / "quality" / "ui" / "post_review.py").read_text(encoding="utf-8")
    shell = (root / "src" / "full_cycle_app" / "projects" / "ui" / "card" / "shell.py").read_text(encoding="utf-8")
    assert "✨ Alice худредакт" in source
    assert 'elif self.mode == "alice_literary"' in source
    assert "AliceLiteraryClient" in source
    assert "apply_alice_literary_changes" in source
    assert "save_chapter_translation_edit(" in source
    assert "safe_to_apply" in source
    assert "chapter_scope_provider" in source
    assert "chapter_scope_provider=lambda" in shell


def test_alice_selection_request_targets_exact_unique_fragment_inside_one_slot() -> None:
    from full_cycle_app.quality.alice_literary import build_alice_selection_request

    html = '<html><body><h1>Глава</h1><p>Это просто ваш опыт опытного адвоката.</p><p>Соседний контекст.</p></body></html>'
    request = build_alice_selection_request(
        html,
        "опыт опытного",
        glossary=[{"rus": "Тан Фанцзин"}],
        chapter_label="Глава 337",
    )
    assert request.payload["selected_text"] == "опыт опытного"
    assert request.payload["target_slot_id"].startswith("TGT_")
    assert request.payload["before_text"] == "Это просто ваш опыт опытного адвоката."
    assert any(row.get("selected_fragment") == "опыт опытного" for row in request.payload["context_slots"])
    assert all(row.get("editable") is False for row in request.payload["context_slots"])
    assert "Не переписывай соседний текст" in request.prompt


def test_alice_selection_parser_and_apply_replace_only_selected_substring_and_keep_markup() -> None:
    from full_cycle_app.quality.alice_literary import (
        apply_alice_selection_edit,
        build_alice_selection_request,
        parse_alice_selection_response,
    )

    html = '<html><body><p>До <em>опыт опытного</em> после.</p></body></html>'
    request = build_alice_selection_request(html, "опыт опытного")
    parsed = parse_alice_selection_response(
        json.dumps(
            {
                "edited_fragment": "опыт бывалого",
                "category": "TAUTOLOGY",
                "reason": "Убрана тавтология.",
                "confidence": 0.97,
            },
            ensure_ascii=False,
        ),
        request.payload,
    )
    assert parsed["rejected"] is False
    assert parsed["proposal"]["safe_to_apply"] is True
    rendered, plain, applied = apply_alice_selection_edit(html, parsed["proposal"])
    assert applied == 1
    assert "<em>опыт бывалого</em>" in rendered
    assert "опыт бывалого" in plain
    assert "До" in plain and "после." in plain


def test_alice_selection_rejects_ambiguous_but_supports_cross_paragraph_selection() -> None:
    from full_cycle_app.quality.alice_literary import build_alice_selection_request
    import pytest

    html = '<html><body><p>повтор повтор</p><p>ещё повтор</p></body></html>'
    with pytest.raises(ValueError, match="повторяется"):
        build_alice_selection_request(html, "повтор")

    request = build_alice_selection_request('<p>Первый абзац.</p><p>Второй абзац.</p>', "Первый абзац.\nВторой абзац.")
    assert len(request.payload["selections"]) == 2
    assert [item["selected_text"] for item in request.payload["selections"]] == ["Первый абзац.", "Второй абзац."]
    assert "не переноси слова между абзацами" in request.prompt


def test_alice_selection_multi_paragraph_parse_and_apply_is_atomic() -> None:
    from full_cycle_app.quality.alice_literary import (
        apply_alice_selection_edits,
        build_alice_selection_request,
        parse_alice_selection_response,
    )

    html = '<html><body><p>Он говорил очень очень тихо.</p><p>Она ответила крайне крайне резко.</p></body></html>'
    request = build_alice_selection_request(
        html,
        "говорил очень очень тихо.\nОна ответила крайне крайне",
    )
    selections = request.payload["selections"]
    assert len(selections) == 2
    raw = {
        "changes": [
            {
                "selection_id": selections[0]["selection_id"],
                "edited_fragment": "говорил очень тихо.",
                "category": "TAUTOLOGY",
                "reason": "Убрана тавтология.",
                "confidence": 0.96,
            },
            {
                "selection_id": selections[1]["selection_id"],
                "edited_fragment": "Она ответила крайне резко",
                "category": "TAUTOLOGY",
                "reason": "Убрана тавтология.",
                "confidence": 0.97,
            },
        ]
    }
    parsed = parse_alice_selection_response(json.dumps(raw, ensure_ascii=False), request.payload)
    assert len(parsed["safe_proposals"]) == 2
    rendered, plain, applied = apply_alice_selection_edits(html, parsed["safe_proposals"])
    assert applied == 2
    assert "говорил очень тихо." in plain
    assert "Она ответила крайне резко" in plain
    assert rendered.count("<p>") == 2


def test_alice_selection_cross_paragraph_rejects_read_only_heading() -> None:
    from full_cycle_app.quality.alice_literary import build_alice_selection_request
    import pytest

    with pytest.raises(ValueError, match="read-only"):
        build_alice_selection_request('<h1>Глава 1</h1><p>Текст главы.</p>', "Глава 1\nТекст главы.")


def test_alice_selection_parser_blocks_number_drift() -> None:
    from full_cycle_app.quality.alice_literary import build_alice_selection_request, parse_alice_selection_response

    request = build_alice_selection_request('<p>Он заплатил 300 рублей.</p>', "300 рублей")
    parsed = parse_alice_selection_response(
        json.dumps(
            {
                "edited_fragment": "400 рублей",
                "category": "STYLE_FLOW",
                "reason": "bad",
                "confidence": 0.99,
            },
            ensure_ascii=False,
        ),
        request.payload,
    )
    assert parsed["rejected"] is True
    assert parsed["reject_reason"] == "numbers_changed"


def test_alice_selection_active_manual_prompt_flags_dialogue_fragments_and_retry() -> None:
    from full_cycle_app.quality.alice_literary import (
        build_alice_selection_no_change_retry_prompt,
        build_alice_selection_request,
    )

    html = (
        '<html><body>'
        '<p>— Профессор, эти люди окончательно обезумели.</p>'
        '<p>— ...Они посмели напасть.</p>'
        '<p>— ...За скот, который сделал это.</p>'
        '</body></html>'
    )
    selected = (
        '— Профессор, эти люди окончательно обезумели.\n'
        '— ...Они посмели напасть.\n'
        '— ...За скот, который сделал это.'
    )
    request = build_alice_selection_request(html, selected)
    assert request.payload["selection_mode"] == "active_manual_edit"
    assert len(request.payload["fragment_candidates"]) == 2
    assert "активный edit-pass" in request.prompt
    assert "merge_next" in request.prompt
    retry = build_alice_selection_no_change_retry_prompt(request.payload)
    assert "детерминированный анализ" in retry
    assert "merge_next" in retry


def test_alice_selection_merge_next_parses_and_applies_only_full_adjacent_paragraphs() -> None:
    from full_cycle_app.quality.alice_literary import (
        apply_alice_selection_edits,
        build_alice_selection_request,
        parse_alice_selection_response,
    )

    html = (
        '<html><body>'
        '<p>— Профессор, эти люди окончательно обезумели…</p>'
        '<p>— ...Они посмели напасть.</p>'
        '<p>Следующий нормальный абзац.</p>'
        '</body></html>'
    )
    selected = '— Профессор, эти люди окончательно обезумели…\n— ...Они посмели напасть.'
    request = build_alice_selection_request(html, selected)
    selections = request.payload["selections"]
    assert len(selections) == 2
    raw = {
        "status": "edited",
        "changes": [{
            "action": "merge_next",
            "selection_id": selections[0]["selection_id"],
            "next_selection_id": selections[1]["selection_id"],
            "edited_fragment": "— Профессор, эти люди окончательно обезумели. Они посмели напасть.",
            "category": "DIALOGUE_FRAGMENT",
            "reason": "Одна реплика была искусственно разорвана на два абзаца.",
            "confidence": 0.99,
        }],
    }
    parsed = parse_alice_selection_response(json.dumps(raw, ensure_ascii=False), request.payload)
    assert len(parsed["safe_proposals"]) == 1
    proposal = parsed["safe_proposals"][0]
    assert proposal["action"] == "merge_next"
    rendered, plain, applied = apply_alice_selection_edits(html, [proposal])
    assert applied == 1
    assert rendered.count("<p>") == 2
    assert "Они посмели напасть" in plain
    assert "— ...Они" not in plain
    assert "Следующий нормальный абзац." in plain


def test_alice_selection_empty_response_is_not_described_as_quality_proof() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "src" / "full_cycle_app" / "translation" / "ui" / "editor" / "alice_selection.py").read_text(encoding="utf-8")
    assert "Alice считает выделенный фрагмент уже достаточно хорошим" not in source
    assert "raw response preview" in source
    assert "FullCycle НЕ считает это подтверждением качества" in source


def test_alice_literary_client_retries_terminal_empty_once_on_fresh_dialog() -> None:
    from full_cycle_app.integrations.alice_provider import AliceIncompleteResponseError
    from full_cycle_app.quality.alice_literary import AliceLiteraryClient

    class FakeAliceClient:
        def __init__(self) -> None:
            self.attempts = 0
            self.dialogs = []
            self.closed = []

        def new_dialog(self):
            dialog = object()
            self.dialogs.append(dialog)
            return dialog

        async def ask(self, prompt, *, dialog=None, mode="Pro", preset=""):
            self.attempts += 1
            if self.attempts == 1:
                raise AliceIncompleteResponseError(
                    "Alice returned a terminal response without textual content | "
                    "source=DeferredAliceResponse; partial=0; base_response=missing"
                )
            return '{"changes":[]}'

        async def close_dialog(self, dialog):
            self.closed.append(dialog)

        async def aclose(self):
            return None

    logs = []
    facade = AliceLiteraryClient(log_fn=logs.append)
    fake = FakeAliceClient()
    facade._client = fake
    facade._dialog = fake.new_dialog()
    first_dialog = facade._dialog

    result = facade.call("test", label="[ALICE TEST]")

    assert result == '{"changes":[]}'
    assert fake.attempts == 2
    assert fake.closed == [first_dialog]
    assert facade._dialog is not first_dialog
    assert any("terminal-without-text; retrying once" in item for item in logs)
    assert any("retry 1/1 sent on fresh dialog" in item for item in logs)


def test_alice_literary_client_terminal_empty_retry_is_bounded() -> None:
    import pytest
    from full_cycle_app.integrations.alice_provider import AliceIncompleteResponseError
    from full_cycle_app.quality.alice_literary import AliceLiteraryClient

    class AlwaysEmptyClient:
        def __init__(self) -> None:
            self.attempts = 0
            self.closed = []

        def new_dialog(self):
            return object()

        async def ask(self, prompt, *, dialog=None, mode="Pro", preset=""):
            self.attempts += 1
            raise AliceIncompleteResponseError(
                "Alice returned a terminal response without textual content | source=DeferredAliceResponse"
            )

        async def close_dialog(self, dialog):
            self.closed.append(dialog)

        async def aclose(self):
            return None

    facade = AliceLiteraryClient()
    fake = AlwaysEmptyClient()
    facade._client = fake
    facade._dialog = fake.new_dialog()

    with pytest.raises(RuntimeError, match="Повтор на новом dialog не помог"):
        facade.call("test")

    assert fake.attempts == 2
    assert len(fake.closed) == 1


def test_alice_terminal_empty_error_contains_safe_shape_metadata() -> None:
    from full_cycle_app.integrations.alice_provider.client import AliceClient
    from full_cycle_app.integrations.alice_provider.streaming import StreamingAssembler

    assembler = StreamingAssembler(expected_request_id="req")
    assembler.state.last_partial_num = 3
    assembler.state.metadata.update(
        {
            "completion_source": "DeferredAliceResponse",
            "base_response_keys": ["cards", "status"],
            "base_card_kinds": ["text_card", "some_control_card"],
        }
    )
    exc = AliceClient._empty_terminal_error(assembler)
    message = str(exc)
    assert "source=DeferredAliceResponse" in message
    assert "partial=3" in message
    assert "base_keys=cards,status" in message
    assert "card_kinds=text_card,some_control_card" in message
