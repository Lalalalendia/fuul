"""Guard the exact user-selected Boosty form order in both real and test modes.

No Boosty network calls and no account credentials are used.
"""
from __future__ import annotations

import ast
from datetime import datetime
from pathlib import Path

import pytest

from full_cycle_app.boosty.browser import (
    BoostyBrowserError,
    BoostyPublishResult,
    BoostyWebClient,
)


FUTURE_DATE = datetime(2031, 5, 20, 18, 30)


def stub_client(*, access="subscribers", tag_result="Название", fail_at=None):
    """Replace browser operations with call markers, not the orchestrator."""
    calls = []
    stages = []
    client = BoostyWebClient(
        object(),
        creator_slug="ranobemen",
        trace=lambda event, details: stages.append(event),
    )

    def record(name, answer=None):
        def call(*args, **kwargs):
            calls.append((name, args, kwargs))
            if name == fail_at:
                raise BoostyBrowserError(f"Ошибка на этапе {name}")
            return answer
        return call

    client.open_new_post = record("open")
    client.set_title = record("title")
    client.set_access_mode = record("access")
    client.set_optional_tag = record("tag", tag_result)
    client.set_subscription_level = record("level")
    client.set_schedule = record("schedule", True)
    client.set_body = record("body")
    client.validate_form = record("validate")
    client.publish = record("publish", BoostyPublishResult(
        remote_url="https://boosty.to/ranobemen/posts/test-post", scheduled=True
    ))
    return client, calls, stages


def test_subscriber_post_eight_actions_in_exact_user_order():
    client, calls, stages = stub_client()
    result = client.publish_post(
        title="Книга(2)",
        body="Глава 1\n\nАбзац",
        tag_name="Книга",
        access_mode="subscribers",
        level_name="Золотой",
        scheduled_at=FUTURE_DATE,
    )
    assert result.scheduled
    assert [name for name, _, _ in calls] == [
        "open", "title", "access", "tag", "level", "schedule", "body", "validate", "publish"
    ]
    assert calls[4][1] == ("Золотой",)
    assert calls[5][1] == (FUTURE_DATE,)
    assert calls[6][1] == ("Глава 1\n\nАбзац",)
    assert calls[-1][2] == {"scheduled": True, "expected_title": "Книга(2)"}
    assert [stage for stage in stages if stage in {
        "open_form", "title", "access", "tag", "level", "schedule", "body", "validate"
    }] == ["open_form", "title", "access", "tag", "level", "schedule", "body", "validate"]


def test_public_post_skips_only_subscription_level():
    client, calls, _ = stub_client(access="public", tag_result=None)
    client.publish_post(
        title="Книга(3)", body="Текст", tag_name="Книга",
        access_mode="public", level_name=None, scheduled_at=FUTURE_DATE,
    )
    assert [name for name, _, _ in calls] == [
        "open", "title", "access", "tag", "schedule", "body", "validate", "publish"
    ]
    assert calls[-2][2]["tag_name"] is None


def test_prepare_form_never_publishes_in_test_mode():
    client, calls, _ = stub_client()
    scheduled = client.prepare_post(
        title="Книга(3)", body="Текст", tag_name="Книга",
        access_mode="subscribers", level_name="Золотой", scheduled_at=FUTURE_DATE,
    )
    assert scheduled
    assert [name for name, _, _ in calls] == [
        "open", "title", "access", "tag", "level", "schedule", "body", "validate"
    ]
    assert not any(name == "publish" for name, _, _ in calls)


@pytest.mark.parametrize("bad_step", ["open", "title", "access", "tag", "level", "schedule", "body", "validate"])
def test_no_publish_on_preparation_failure(bad_step):
    client, calls, _ = stub_client(fail_at=bad_step)
    with pytest.raises(BoostyBrowserError, match=bad_step):
        client.publish_post(
            title="Книга(4)", body="Текст", tag_name="Книга",
            access_mode="subscribers", level_name="Золотой", scheduled_at=FUTURE_DATE,
        )
    assert not any(name == "publish" for name, _, _ in calls)


def test_form_worker_uses_shared_sequence_without_direct_publish():
    """Static contract also works on CI hosts where PyQt6 is unavailable."""
    worker_path = Path(__file__).resolve().parents[1] / "src/full_cycle_app/boosty/worker.py"
    tree = ast.parse(worker_path.read_text(encoding="utf-8"))
    form_worker = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "BoostyFormTestWorker"
    )
    method = next(
        node for node in form_worker.body
        if isinstance(node, ast.FunctionDef) and node.name == "run"
    )
    calls = [node for node in ast.walk(method) if isinstance(node, ast.Call)]
    invoked = [node.func.attr for node in calls if isinstance(node.func, ast.Attribute)]
    assert invoked.count("prepare_post") == 1
    assert "publish" not in invoked
    assert "publish_post" not in invoked
    assert "set_body" not in invoked
    assert "set_tag" not in invoked
    assert "set_title" not in invoked
    assert "set_schedule" not in invoked
