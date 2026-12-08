from __future__ import annotations

import csv
import json
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .models import (
    ComponentOccurrence,
    DeferredFrame,
    DumpSummary,
    OfferLike,
    RephraseItem,
    TextInputSend,
)

JSON = dict[str, Any]


def iter_jsonl(path: str | Path) -> Iterator[JSON]:
    with Path(path).open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                item = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSONL at line {line_no}: {exc}") from exc
            if isinstance(item, dict):
                yield item


def load_jsonl(path: str | Path) -> list[JSON]:
    return list(iter_jsonl(path))


def deep_get(obj: Any, path: str, default: Any = None) -> Any:
    cur = obj
    for part in path.split("."):
        if not part:
            continue
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


def iter_nodes(obj: Any, path: str = "$") -> Iterator[tuple[str, Any]]:
    yield path, obj
    if isinstance(obj, dict):
        for key, value in obj.items():
            safe_key = str(key).replace(".", "_")
            yield from iter_nodes(value, f"{path}.{safe_key}")
    elif isinstance(obj, list):
        for idx, value in enumerate(obj):
            yield from iter_nodes(value, f"{path}[{idx}]")


def is_ws_frame(record: JSON) -> bool:
    return record.get("kind") == "ws_frame"


def shape_name(record: JSON) -> str | None:
    return deep_get(record, "shape.name")


def shape_namespace(record: JSON) -> str | None:
    return deep_get(record, "shape.namespace")


def frame_direction(record: JSON) -> str | None:
    return record.get("direction")


def elapsed_ms(record: JSON) -> int | None:
    value = record.get("elapsed_ms")
    return value if isinstance(value, int) else None


def _payload_event_payload(record: JSON) -> JSON:
    payload = deep_get(record, "payload_redacted.event.payload", {})
    return payload if isinstance(payload, dict) else {}


def _json_response(record: JSON) -> JSON:
    response = deep_get(record, "payload_redacted.directive.payload.json_response", {})
    return response if isinstance(response, dict) else {}


def _base_response(record: JSON) -> JSON:
    base = deep_get(record, "payload_redacted.directive.payload.json_response.base_response", {})
    return base if isinstance(base, dict) else {}


def _frame_size(record: JSON) -> int | None:
    value = deep_get(record, "frame.size_bytes")
    return value if isinstance(value, int) else None


def _shape_hash(record: JSON) -> str | None:
    value = deep_get(record, "shape.shape_hash")
    return value if isinstance(value, str) else None


def _shape_present(record: JSON, key: str) -> bool:
    value = deep_get(record, f"shape.{key}")
    if isinstance(value, str):
        return value == "<present>" or bool(value)
    return bool(value)


def _text_len(text: Any) -> int:
    return len(text) if isinstance(text, str) else 0


def _extract_region(payload: JSON) -> tuple[int | str | None, str | None]:
    env = deep_get(payload, "request.environment_state.endpoints", [])
    if not isinstance(env, list):
        return None, None
    for endpoint in env:
        caps = endpoint.get("capabilities") if isinstance(endpoint, dict) else None
        if not isinstance(caps, list):
            continue
        for cap in caps:
            if not isinstance(cap, dict):
                continue
            if cap.get("@type") == "type.googleapis.com/NAlice.TBestPriceChatCapability":
                state = cap.get("state") if isinstance(cap.get("state"), dict) else {}
                return state.get("region"), state.get("region_human_readable")
    return None, None


def extract_text_input_sends(records: Iterable[JSON]) -> list[TextInputSend]:
    out: list[TextInputSend] = []
    for record in records:
        if not is_ws_frame(record):
            continue
        if frame_direction(record) != "SEND":
            continue
        if shape_namespace(record) != "Vins" or shape_name(record) != "TextInput":
            continue
        payload = _payload_event_payload(record)
        request = payload.get("request") if isinstance(payload.get("request"), dict) else {}
        event = request.get("event") if isinstance(request.get("event"), dict) else {}
        header = payload.get("header") if isinstance(payload.get("header"), dict) else {}
        settings = payload.get("alice_2_settings") if isinstance(payload.get("alice_2_settings"), dict) else {}
        uniproxy_options = request.get("uniproxy_options") if isinstance(request.get("uniproxy_options"), dict) else {}
        bg_opts = uniproxy_options.get("background_response_streaming_options") if isinstance(uniproxy_options.get("background_response_streaming_options"), dict) else {}
        region, region_human = _extract_region(payload)
        out.append(
            TextInputSend(
                elapsed_ms=elapsed_ms(record),
                namespace=shape_namespace(record),
                name=shape_name(record),
                event_type=event.get("type") if isinstance(event, dict) else None,
                dialog_type=header.get("dialog_type") or deep_get(record, "shape.dialog_type"),
                request_id_present=bool(header.get("request_id")) or _shape_present(record, "request_id"),
                prev_req_id_present=bool(header.get("prev_req_id")) or _shape_present(record, "prev_req_id"),
                dialog_id_present=bool(header.get("dialog_id")) or _shape_present(record, "dialog_id"),
                mode=settings.get("mode") if isinstance(settings, dict) else None,
                preset=settings.get("preset") if isinstance(settings, dict) else None,
                text_family=event.get("text") if isinstance(event, dict) else None,
                topic=payload.get("topic"),
                has_request_with_shown_new_dialog="request_with_shown_new_dialog" in bg_opts,
                region=region,
                region_human_readable=region_human,
                shape_hash=_shape_hash(record),
                size_bytes=_frame_size(record),
            )
        )
    return out


def extract_components_from_record(record: JSON) -> list[ComponentOccurrence]:
    out: list[ComponentOccurrence] = []
    for path, node in iter_nodes(record.get("payload_redacted", {})):
        if not isinstance(node, dict):
            continue
        name = node.get("uicomponent_name")
        if isinstance(name, str):
            data = node.get("data") if isinstance(node.get("data"), dict) else {}
            json_data = data.get("json_data") if isinstance(data.get("json_data"), dict) else {}
            out.append(
                ComponentOccurrence(
                    elapsed_ms=elapsed_ms(record),
                    request_id_present=_shape_present(record, "request_id"),
                    component_name=name,
                    path=path,
                    is_best_price_agent=json_data.get("is_best_price_agent") if isinstance(json_data, dict) else None,
                )
            )
    return out


def extract_components(records: Iterable[JSON]) -> list[ComponentOccurrence]:
    out: list[ComponentOccurrence] = []
    for record in records:
        if is_ws_frame(record) and frame_direction(record) == "RECV":
            out.extend(extract_components_from_record(record))
    return out


def _offer_from_json(
    *,
    record: JSON,
    component_name: str,
    path: str,
    data: JSON,
    forced_adv: bool | None = None,
) -> OfferLike:
    price = data.get("price") if isinstance(data.get("price"), dict) else {}
    dynamic = data.get("dynamic_add_info") if isinstance(data.get("dynamic_add_info"), dict) else {}
    price_info = data.get("price_info") if isinstance(data.get("price_info"), dict) else {}
    green = data.get("greenUrl") if isinstance(data.get("greenUrl"), dict) else {}
    text = data.get("text") if isinstance(data.get("text"), dict) else {}

    price_value: int | float | str | None = None
    price_currency: str | None = None
    if price:
        price_value = price.get("value")
        price_currency = price.get("currency")
    if price_value is None and dynamic:
        price_value = dynamic.get("price")
        price_currency = dynamic.get("currency") or price_currency
    if price_value is None and price_info:
        price_value = price_info.get("price")
        price_currency = price_info.get("currency") or price_currency

    return OfferLike(
        elapsed_ms=elapsed_ms(record),
        component_name=component_name,
        path=path,
        product_name=data.get("productName") or text.get("name") or data.get("name") or data.get("title"),
        url=data.get("url") or data.get("direct_url") or data.get("target_url"),
        domain=green.get("domain") or data.get("domain"),
        price_value=price_value,
        price_currency=price_currency,
        rating=data.get("rating") or data.get("precise_rating"),
        review_count=data.get("review_cnt") or data.get("review_count"),
        offer_source=data.get("offer_source"),
        price_source=data.get("price_source"),
        is_adv=forced_adv if forced_adv is not None else data.get("isAdv"),
        has_ads_request=data.get("has_ads_request"),
        is_best_price_agent=data.get("is_best_price_agent"),
    )


def extract_offers_from_record(record: JSON) -> list[OfferLike]:
    out: list[OfferLike] = []
    for path, node in iter_nodes(record.get("payload_redacted", {})):
        if not isinstance(node, dict):
            continue
        name = node.get("uicomponent_name")
        if not isinstance(name, str):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        json_data = data.get("json_data") if isinstance(data.get("json_data"), dict) else {}
        if not isinstance(json_data, dict):
            continue

        if name in {"EAliceOfferCard", "EAliceOffer"}:
            out.append(_offer_from_json(record=record, component_name=name, path=path, data=json_data))
        elif name == "EAliceOfferList":
            offer_list = json_data.get("offerList")
            if isinstance(offer_list, list):
                for idx, offer in enumerate(offer_list):
                    if isinstance(offer, dict):
                        out.append(
                            _offer_from_json(
                                record=record,
                                component_name="EAliceOfferList.offerList",
                                path=f"{path}.data.json_data.offerList[{idx}]",
                                data=offer,
                            )
                        )
        elif name == "EAliceAdvGallery":
            smart_center = json_data.get("smartCenter")
            if isinstance(smart_center, list):
                for idx, offer in enumerate(smart_center):
                    if isinstance(offer, dict):
                        out.append(
                            _offer_from_json(
                                record=record,
                                component_name="EAliceAdvGallery.smartCenter",
                                path=f"{path}.data.json_data.smartCenter[{idx}]",
                                data=offer,
                                forced_adv=True,
                            )
                        )
    return out


def extract_offers(records: Iterable[JSON]) -> list[OfferLike]:
    out: list[OfferLike] = []
    for record in records:
        if is_ws_frame(record) and frame_direction(record) == "RECV":
            out.extend(extract_offers_from_record(record))
    return out


def extract_rephrase_items_from_record(record: JSON) -> list[RephraseItem]:
    out: list[RephraseItem] = []
    for path, node in iter_nodes(record.get("payload_redacted", {})):
        if not isinstance(node, dict):
            continue
        items = node.get("json_rephrase_items")
        if not isinstance(items, list):
            continue
        for idx, item in enumerate(items):
            if isinstance(item, dict):
                out.append(
                    RephraseItem(
                        elapsed_ms=elapsed_ms(record),
                        domain=item.get("Domain") or item.get("domain"),
                        query=item.get("Query") or item.get("query"),
                        task_id=item.get("RephraseTaskId"),
                        is_final=item.get("IsFinal"),
                        path=f"{path}.json_rephrase_items[{idx}]",
                    )
                )
    return out


def extract_rephrase_items(records: Iterable[JSON]) -> list[RephraseItem]:
    out: list[RephraseItem] = []
    for record in records:
        if is_ws_frame(record) and frame_direction(record) == "RECV":
            out.extend(extract_rephrase_items_from_record(record))
    return out


def extract_deferred_frames(records: Iterable[JSON]) -> list[DeferredFrame]:
    out: list[DeferredFrame] = []
    for record in records:
        if not is_ws_frame(record):
            continue
        if frame_direction(record) != "RECV":
            continue
        if shape_namespace(record) != "Vins" or shape_name(record) != "DeferredAliceResponse":
            continue
        json_response = _json_response(record)
        base_response = _base_response(record)
        components = extract_components_from_record(record)
        rephrases = extract_rephrase_items_from_record(record)
        offers = extract_offers_from_record(record)
        text = base_response.get("text")
        out.append(
            DeferredFrame(
                elapsed_ms=elapsed_ms(record),
                request_id_present=_shape_present(record, "request_id"),
                dialog_id_present=_shape_present(record, "dialog_id"),
                response_partial_num=json_response.get("response_partial_num"),
                is_last=json_response.get("is_last"),
                streaming_source=deep_get(record, "payload_redacted.streaming.source"),
                component_names=tuple(sorted({c.component_name for c in components})),
                rephrase_count=len(rephrases),
                offer_like_count=len(offers),
                text_len=_text_len(text),
                shape_hash=_shape_hash(record),
                size_bytes=_frame_size(record),
            )
        )
    return out


def summarize_dump(path: str | Path) -> DumpSummary:
    records = load_jsonl(path)
    ws_frames = [r for r in records if is_ws_frame(r)]
    sends = [r for r in ws_frames if frame_direction(r) == "SEND"]
    recvs = [r for r in ws_frames if frame_direction(r) == "RECV"]
    text_inputs = extract_text_input_sends(records)
    deferred = extract_deferred_frames(records)
    components = extract_components(records)
    offers = extract_offers(records)
    rephrases = extract_rephrase_items(records)
    component_counts = Counter(c.component_name for c in components)
    max_elapsed = max((elapsed_ms(r) or 0 for r in ws_frames), default=0) or None
    max_partial = max((d.response_partial_num or 0 for d in deferred), default=0) or None
    return DumpSummary(
        path=str(path),
        total_records=len(records),
        ws_frame_records=len(ws_frames),
        send_count=len(sends),
        recv_count=len(recvs),
        text_input_count=len(text_inputs),
        deferred_count=len(deferred),
        final_deferred_count=sum(1 for d in deferred if d.is_last is True),
        max_elapsed_ms=max_elapsed,
        max_partial_num=max_partial,
        component_counts=dict(component_counts),
        send_text_inputs=tuple(text_inputs),
        deferred_frames=tuple(deferred),
        offers=tuple(offers),
        rephrase_items=tuple(rephrases),
    )


def write_csv(path: str | Path, rows: Iterable[Any]) -> None:
    materialized = list(rows)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with Path(path).open("w", newline="", encoding="utf-8") as f:
        if not materialized:
            f.write("")
            return
        first = materialized[0]
        if hasattr(first, "__dataclass_fields__"):
            records = [asdict(item) for item in materialized]
        elif isinstance(first, dict):
            records = materialized
        else:
            records = [dict(item) for item in materialized]
        fieldnames = sorted({key for record in records for key in record.keys()})
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)


def write_markdown_report(summary: DumpSummary, path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    lines.append("# Alice dump analysis")
    lines.append("")
    lines.append(f"Source: `{summary.path}`")
    lines.append("")
    lines.append("## Counts")
    lines.append("")
    lines.append(f"- total records: {summary.total_records}")
    lines.append(f"- ws frames: {summary.ws_frame_records}")
    lines.append(f"- SEND: {summary.send_count}")
    lines.append(f"- RECV: {summary.recv_count}")
    lines.append(f"- TextInput SEND: {summary.text_input_count}")
    lines.append(f"- DeferredAliceResponse: {summary.deferred_count}")
    lines.append(f"- final DeferredAliceResponse: {summary.final_deferred_count}")
    lines.append(f"- max elapsed ms: {summary.max_elapsed_ms}")
    lines.append(f"- max response partial num: {summary.max_partial_num}")
    lines.append("")
    lines.append("## TextInput SEND frames")
    lines.append("")
    if not summary.send_text_inputs:
        lines.append("No TextInput SEND frames found.")
    else:
        lines.append("| elapsed_ms | mode | preset | prev_req_id | dialog_type | region | shown_new_dialog | text |")
        lines.append("|---:|---|---|---|---|---|---|---|")
        for item in summary.send_text_inputs:
            lines.append(
                "| "
                f"{item.elapsed_ms} | {item.mode or ''} | {item.preset or ''} | "
                f"{item.prev_req_id_present} | {item.dialog_type or ''} | "
                f"{item.region_human_readable or item.region or ''} | "
                f"{item.has_request_with_shown_new_dialog} | `{item.text_family or ''}` |"
            )
    lines.append("")
    lines.append("## Component counts")
    lines.append("")
    if not summary.component_counts:
        lines.append("No UI components found.")
    else:
        for name, count in sorted(summary.component_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"- {name}: {count}")
    lines.append("")
    lines.append("## Best-price parsing notes")
    lines.append("")
    lines.append("The parser treats these as offer-like structures:")
    lines.append("")
    lines.append("- `EAliceOfferCard`")
    lines.append("- `EAliceOffer`")
    lines.append("- `EAliceOfferList.offerList[]`")
    lines.append("- `EAliceAdvGallery.smartCenter[]` as ad-marked offer-like entries")
    lines.append("")
    lines.append("Streaming should wait for `json_response.is_last == true`, with a separate hard timeout policy.")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
