from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .dump_parser import deep_get, extract_offers_from_record, is_ws_frame, shape_name, shape_namespace
from .models import ChatChunk, OfferLike
from .protocol import directive_json_response, envelope_payload, message_identity


@dataclass(frozen=True)
class StreamPolicy:
    """Stream completion policy.

    `DeferredAliceResponse.is_last == true` is authoritative for the modern
    streaming path. Some server routes still return a complete textual answer
    directly in `VinsResponse`; that synchronous path is also accepted when
    `response.is_streaming` isn't true.
    """

    hard_timeout_ms: int = 360_000
    warn_idle_ms: int = 120_000
    require_is_last: bool = True


@dataclass
class StreamState:
    last_text: str = ""
    last_elapsed_ms: int | None = None
    last_partial_num: int | None = None
    is_last: bool = False
    offers: list[OfferLike] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


def _nonempty_text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def _text_from_card(card: Any) -> str | None:
    if not isinstance(card, dict):
        return None
    direct = _nonempty_text(card.get("text"))
    if direct is not None:
        return direct
    text_card = card.get("text_card")
    if isinstance(text_card, dict):
        return _nonempty_text(text_card.get("text"))
    return None


def extract_vins_response_text(message: dict[str, Any]) -> str | None:
    """Extract a textual response from the non-deferred VinsResponse path.

    Historical direct clients and current captures both expose useful text in
    several response shapes. We intentionally inspect response-only fields and
    `plain_response_text`; we do not recursively grab arbitrary `text` values,
    because those can contain the user's own request or UI metadata.
    """

    payload = envelope_payload(message)
    response = payload.get("response")
    if not isinstance(response, dict):
        return None

    candidates: list[str] = []

    # Dedicated-chat update. `plain_response_text` is the safest signal because
    # request/user content is represented through different fields.
    updates = response.get("chat_dialog_update")
    if isinstance(updates, list):
        for update in updates:
            if not isinstance(update, dict):
                continue
            add = update.get("add_message_request")
            if not isinstance(add, dict):
                continue
            messages = add.get("messages")
            if not isinstance(messages, list):
                continue
            for item in messages:
                if not isinstance(item, dict):
                    continue
                content = item.get("content")
                if not isinstance(content, dict):
                    continue
                text = _nonempty_text(content.get("plain_response_text"))
                if text is not None:
                    candidates.append(text)

    # Legacy/simple response cards.
    card_text = _text_from_card(response.get("card"))
    if card_text is not None:
        candidates.append(card_text)

    cards = response.get("cards")
    if isinstance(cards, list):
        for card in cards:
            text = _text_from_card(card)
            if text is not None:
                candidates.append(text)

    # Older direct clients also observed generated text in directive payloads.
    directives = response.get("directives")
    if isinstance(directives, list):
        for directive in directives:
            if not isinstance(directive, dict):
                continue
            directive_payload = directive.get("payload")
            if not isinstance(directive_payload, dict):
                continue
            text = _nonempty_text(directive_payload.get("text"))
            if text is not None:
                candidates.append(text)

    return candidates[-1] if candidates else None


class StreamingAssembler:
    """Assemble Alice responses into text deltas.

    Modern `DeferredAliceResponse` frames use growing snapshots rather than
    token deltas, so only the newly appended suffix is emitted. A `VinsResponse`
    can also carry a complete non-streaming answer and is treated as a fallback
    completion path.
    """

    def __init__(
        self,
        policy: StreamPolicy | None = None,
        *,
        expected_request_id: str | None = None,
    ) -> None:
        self.policy = policy or StreamPolicy()
        self.state = StreamState()
        self.expected_request_id = expected_request_id

    @property
    def text(self) -> str:
        return self.state.last_text

    def observe_record(self, record: dict[str, Any]) -> list[ChatChunk]:
        if not is_ws_frame(record):
            return []
        if shape_namespace(record) != "Vins" or shape_name(record) != "DeferredAliceResponse":
            return []

        elapsed = record.get("elapsed_ms")
        if isinstance(elapsed, int):
            self.state.last_elapsed_ms = elapsed

        json_response = deep_get(record, "payload_redacted.directive.payload.json_response", {})
        if not isinstance(json_response, dict):
            json_response = {}

        offers = extract_offers_from_record(record)
        if offers:
            self.state.offers.extend(offers)
            self.state.metadata["offer_like_count"] = len(self.state.offers)
        return self._observe_json_response(json_response)

    def observe_message(self, message: dict[str, Any]) -> list[ChatChunk]:
        namespace, name, _ = message_identity(message)

        if namespace == "Vins" and name == "VinsResponse":
            if not self._message_matches_request(message):
                self.state.metadata["ignored_foreign_frames"] = int(
                    self.state.metadata.get("ignored_foreign_frames", 0)
                ) + 1
                return []
            return self._observe_vins_response(message)

        json_response = directive_json_response(message)
        if not json_response:
            return []
        # Some captures expose DeferredAliceResponse only through the directive
        # payload, so don't reject a useful json_response merely because the
        # envelope has no namespace/name.
        if name not in (None, "DeferredAliceResponse") and namespace not in (None, "Vins"):
            return []
        if not self._json_response_matches_request(json_response):
            self.state.metadata["ignored_foreign_frames"] = int(
                self.state.metadata.get("ignored_foreign_frames", 0)
            ) + 1
            return []
        return self._observe_json_response(json_response)

    def _message_matches_request(self, message: dict[str, Any]) -> bool:
        if self.expected_request_id is None:
            return True
        _namespace, _name, header = message_identity(message)
        request_id = header.get("request_id") or header.get("requestId")
        # Non-streaming VinsResponse variants can omit request_id.  Session-level
        # pre-ACK filtering still protects against reconnect replay, so preserve
        # that compatibility here.
        return request_id in (None, self.expected_request_id)

    def _json_response_matches_request(self, json_response: dict[str, Any]) -> bool:
        if self.expected_request_id is None:
            return True
        request_id = json_response.get("request_id") or json_response.get("requestId")
        return request_id == self.expected_request_id

    def _observe_vins_response(self, message: dict[str, Any]) -> list[ChatChunk]:
        payload = envelope_payload(message)
        response = payload.get("response")
        response = response if isinstance(response, dict) else {}
        text = extract_vins_response_text(message)
        is_streaming = response.get("is_streaming") is True

        self.state.metadata["response_source"] = "VinsResponse"
        self.state.metadata["vins_is_streaming"] = is_streaming

        chunks: list[ChatChunk] = []
        if text is not None:
            delta = self._delta(text)
            if delta:
                chunks.append(ChatChunk(delta=delta, done=False, metadata=self._metadata()))

            # If the server doesn't declare the VinsResponse as streaming, the
            # text is the complete response. This is the path observed by the
            # direct smoke request where no DeferredAliceResponse followed.
            if not is_streaming:
                self.state.is_last = True
                self.state.metadata["completion_source"] = "VinsResponse"
                chunks.append(
                    ChatChunk(delta="", done=True, finish_reason="stop", metadata=self._metadata())
                )
        return chunks

    def _observe_json_response(self, json_response: dict[str, Any]) -> list[ChatChunk]:
        partial = json_response.get("response_partial_num")
        if isinstance(partial, int):
            previous = self.state.last_partial_num
            if (
                isinstance(previous, int)
                and partial < previous
                and json_response.get("is_last") is not True
            ):
                self.state.metadata["ignored_stale_partials"] = int(
                    self.state.metadata.get("ignored_stale_partials", 0)
                ) + 1
                return []
            self.state.last_partial_num = partial

        self.state.metadata["response_source"] = "DeferredAliceResponse"
        base_response = json_response.get("base_response")
        if isinstance(base_response, dict):
            self.state.metadata["base_response_keys"] = sorted(map(str, base_response.keys()))[:24]
            cards = base_response.get("cards")
            if isinstance(cards, list):
                card_kinds: list[str] = []
                for card in cards[:12]:
                    if isinstance(card, dict):
                        card_kinds.extend(str(key) for key in card.keys())
                if card_kinds:
                    self.state.metadata["base_card_kinds"] = card_kinds[:24]
        elif json_response.get("is_last") is True:
            self.state.metadata["base_response_missing"] = True
        text = self._extract_text(json_response)
        chunks: list[ChatChunk] = []
        if isinstance(text, str):
            # Alice can terminate a streamed answer with an empty textual
            # snapshot after having already sent the complete text in prior
            # partials. Treat that as "no new text" rather than a rewrite to
            # the empty string, otherwise non-stream ask() loses the answer
            # exactly when the terminal frame arrives.
            if text == "" and self.state.last_text:
                self.state.metadata["ignored_empty_snapshots"] = int(
                    self.state.metadata.get("ignored_empty_snapshots", 0)
                ) + 1
            else:
                delta = self._delta(text)
                if delta:
                    chunks.append(ChatChunk(delta=delta, done=False, metadata=self._metadata()))

        if json_response.get("is_last") is True:
            self.state.is_last = True
            self.state.metadata["completion_source"] = "DeferredAliceResponse"
            chunks.append(ChatChunk(delta="", done=True, finish_reason="stop", metadata=self._metadata()))
        return chunks

    @staticmethod
    def _extract_text(json_response: dict[str, Any]) -> str | None:
        base = json_response.get("base_response")
        if not isinstance(base, dict):
            return None
        text = base.get("text")
        if isinstance(text, str):
            return text
        cards = base.get("cards")
        if isinstance(cards, list):
            for card in reversed(cards):
                if not isinstance(card, dict):
                    continue
                text_card = card.get("text_card")
                if isinstance(text_card, dict) and isinstance(text_card.get("text"), str):
                    return text_card["text"]
        return None

    def _delta(self, new_text: str) -> str:
        old = self.state.last_text
        self.state.last_text = new_text
        if not old:
            return new_text
        if new_text.startswith(old):
            return new_text[len(old) :]
        if new_text == old:
            return ""
        # Snapshot rewrites are uncommon but possible. Preserve the latest full
        # snapshot in state and mark the condition. The stream can't retract
        # already emitted bytes, but ask() can still return the final snapshot.
        self.state.metadata["snapshot_rewrite"] = True
        common = 0
        limit = min(len(old), len(new_text))
        while common < limit and old[common] == new_text[common]:
            common += 1
        return new_text[common:]

    def _metadata(self) -> dict[str, Any]:
        return {
            "elapsed_ms": self.state.last_elapsed_ms,
            "response_partial_num": self.state.last_partial_num,
            "is_last": self.state.is_last,
            "offer_like_count": len(self.state.offers),
            **self.state.metadata,
        }

    def should_stop_for_hard_timeout(self, elapsed_ms: int | None) -> bool:
        if elapsed_ms is None:
            return False
        return elapsed_ms >= self.policy.hard_timeout_ms and not self.state.is_last
