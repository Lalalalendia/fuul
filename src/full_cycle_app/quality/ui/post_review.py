from __future__ import annotations

import json
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import QObject, QThread, QTime, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.quality.fingerprint import (
    attach_qc_fingerprint,
    build_qc_fingerprint,
    glossary_revision,
    qc_is_current,
)
from full_cycle_app.quality.alice_literary import (
    AliceLiteraryClient,
    alice_provider_status,
    apply_alice_literary_changes,
    build_alice_literary_windows,
    merge_alice_literary_results,
    parse_alice_literary_response,
)
from full_cycle_app.quality.post_review import (
    build_book_chapter_payload,
    build_book_claim_extraction_prompt,
    build_literary_review_prompt,
    build_post_review_fingerprint,
    detect_book_consistency_conflicts,
    glossary_authority,
    parse_book_claim_response,
    parse_literary_review_response,
    single_slot_html,
)
from full_cycle_app.quality.post_review_api import PostReviewApiClient
from full_cycle_app.quality.service import QcService
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.translation.gemini.api.errors import OperationCancelledError
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
from full_cycle_app.translation.gemini.utils.semantic_auditor import (
    build_semantic_audit_prompt,
    parse_semantic_audit_response,
)


_PAGE_SIZE = 300
_LAYER_LABELS = {
    "quick": "Быстрая",
    "semantic": "Смысл",
    "book": "Книга",
    "literary": "Литредактор",
    "alice_literary": "Alice худредакт",
}


def _parse_qc(value: object) -> dict:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def _chapter_key(source_id: int, chapter_index: int) -> str:
    return f"source:{int(source_id)}/chapter:{int(chapter_index)}"


def _review_revision_id(source_id: int, chapter_index: int) -> int:
    return (int(source_id) << 32) | int(chapter_index)


def _chapter_label(meta: dict) -> str:
    index = int(meta.get("chapter_index") or 0)
    title = str(meta.get("chapter_title") or "").strip()
    return f"{index}. {title}" if title else f"Глава {index}"


def _severity_rank(value: str) -> int:
    return {
        "critical": 0,
        "error": 0,
        "high": 1,
        "medium": 2,
        "warn": 2,
        "warning": 2,
        "low": 3,
        "ok": 9,
    }.get(str(value or "").lower(), 5)


class _PostReviewWorker(QObject):
    finished = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)
    progress = pyqtSignal(int, int, str)
    log = pyqtSignal(int, str)

    def __init__(
        self,
        *,
        request_id: int,
        mode: str,
        project_id: int,
        project_store: ProjectStore,
        quality_store,
        glossary: list[dict],
        api_context: dict | None,
        chapter_scope: dict | None = None,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.mode = str(mode)
        self.project_id = int(project_id)
        self.project_store = project_store
        self.quality_store = quality_store
        self.glossary = [dict(item) for item in glossary if isinstance(item, dict)]
        self.api_context = dict(api_context or {})
        self.chapter_scope = dict(chapter_scope or {})
        self._stop_event = threading.Event()
        self._api: PostReviewApiClient | None = None
        self._alice: AliceLiteraryClient | None = None

    def request_stop(self) -> None:
        self._stop_event.set()
        if self._api is not None:
            self._api.request_stop()
        if self._alice is not None:
            self._alice.request_stop()

    def _check_stop(self) -> None:
        if self._stop_event.is_set():
            raise OperationCancelledError("Post-review cancelled")

    def _log(self, text: str) -> None:
        self.log.emit(self.request_id, str(text))

    def run(self) -> None:
        try:
            if self.mode == "quick":
                result = self._run_quick()
            elif self.mode == "alice_literary":
                self._log("Alice worker: инициализация встроенного provider")
                self._alice = AliceLiteraryClient(stop_event=self._stop_event, log_fn=self._log)
                result = self._run_alice_literary()
            else:
                self._api = PostReviewApiClient(
                    settings_manager=self.api_context.get("settings_manager"),
                    api_keys=list(self.api_context.get("api_keys") or []),
                    provider=str(self.api_context.get("provider") or "gemini"),
                    model=str(self.api_context.get("model") or ""),
                    proxy_settings=dict(self.api_context.get("proxy_settings") or {}),
                    temperature=float(self.api_context.get("temperature", 0.1) or 0.1),
                    thinking_enabled=bool(self.api_context.get("thinking_enabled", False)),
                    thinking_budget=int(self.api_context.get("thinking_budget", 0) or 0),
                    thinking_level=self.api_context.get("thinking_level"),
                    stop_event=self._stop_event,
                )
                if self.mode == "semantic":
                    result = self._run_semantic()
                elif self.mode == "book":
                    result = self._run_book()
                elif self.mode == "literary":
                    result = self._run_literary()
                else:
                    raise ValueError(f"Неизвестный режим post-review: {self.mode}")
            self.finished.emit(self.request_id, result)
        except OperationCancelledError:
            self.finished.emit(self.request_id, {"mode": self.mode, "cancelled": True, "findings": []})
        except Exception as exc:
            self.failed.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            if self._api is not None:
                self._api.close()
            if self._alice is not None:
                self._alice.close()

    def _translated_metadata(self) -> list[dict]:
        return [
            dict(row)
            for row in self.project_store.list_project_source_chapter_metadata(self.project_id)
            if int(row.get("translated_text_len") or 0) > 0
        ]

    def _alice_metadata(self) -> list[dict]:
        metadata = self._translated_metadata()
        source_id = int(self.chapter_scope.get("project_source_id") or 0)
        indexes = {int(value) for value in self.chapter_scope.get("chapter_indexes") or [] if int(value or 0) > 0}
        if source_id > 0:
            metadata = [row for row in metadata if int(row.get("project_source_id") or 0) == source_id]
        if indexes:
            metadata = [row for row in metadata if int(row.get("chapter_index") or 0) in indexes]
        return metadata

    def _material(self, meta: dict) -> dict[str, Any]:
        source_id = int(meta.get("project_source_id") or 0)
        chapter_index = int(meta.get("chapter_index") or 0)
        row = self.project_store.get_source_chapter(source_id, chapter_index) or {}
        source_text = str(
            row.get("edited_source_text")
            if str(row.get("edited_at") or "").strip() and str(row.get("edited_source_text") or "").strip()
            else (row.get("normalized_source_text") or row.get("source_text") or "")
        )
        translated_text = str(row.get("translated_text") or "")
        translated_html_current = str(row.get("translated_html") or "")
        source_html = single_slot_html(source_text)
        translated_html = single_slot_html(translated_text)
        document_id = None
        provenance = None
        revision_id = int(meta.get("translation_revision_id") or 0)
        if revision_id > 0:
            revision = self.quality_store.get_revision(revision_id)
            if revision and str(revision.get("translated_content") or "") == translated_html_current:
                source_html = str(revision.get("source_content") or source_html)
                translated_html = translated_html_current or translated_html
                document_id = str(revision.get("document_id") or "") or None
                stored_provenance = self.quality_store.list_translation_provenance(revision_id)
                provenance = stored_provenance or None
        elif translated_html_current.strip():
            # Manual edits have no durable translator revision; use a single source/target slot to avoid false DOM pairing.
            translated_html = single_slot_html(translated_text)
        return {
            "meta": dict(meta),
            "source_id": source_id,
            "chapter_index": chapter_index,
            "chapter_path": _chapter_key(source_id, chapter_index),
            "review_revision_id": _review_revision_id(source_id, chapter_index),
            "source_text": source_text,
            "translated_text": translated_text,
            "source_html": source_html,
            "translated_html": translated_html,
            "literary_html": translated_html_current if translated_html_current.strip() else single_slot_html(translated_text),
            "document_id": document_id,
            "provenance": provenance,
        }

    def _run_quick(self) -> dict:
        findings: list[dict] = []
        by_source: dict[int, list[dict]] = defaultdict(list)
        metadata = self._translated_metadata()
        cache_hits = 0
        for meta in metadata:
            by_source[int(meta.get("project_source_id") or 0)].append(meta)
        done = 0
        total = max(1, len(metadata))
        glossary_rev = glossary_revision(self.glossary)
        service = QcService()
        for source_id, metas in by_source.items():
            rows = self.project_store.list_translated_chapters_for_qc(source_id)
            row_by_index = {int(row.get("chapter_index") or 0): row for row in rows}
            chapters: list[dict] = []
            cached: dict[int, dict] = {}
            stale_ids: set[int] = set()
            for meta in metas:
                index = int(meta.get("chapter_index") or 0)
                row = row_by_index.get(index) or {}
                body = str(row.get("translated_text") or "")
                if not body.strip():
                    continue
                qc = _parse_qc(row.get("translation_qc_json"))
                fp = build_qc_fingerprint(body, glossary_revision_value=glossary_rev)
                chapter = {
                    "id": index,
                    "chapter_no": index,
                    "title": str(meta.get("chapter_title") or ""),
                    "body": body,
                    "qc_fast": qc,
                    "_fingerprint": fp,
                }
                chapters.append(chapter)
                cached[index] = qc
                if not qc_is_current(qc, fp):
                    stale_ids.add(index)
            cache_hits += max(0, len(chapters) - len(stale_ids))
            result = service.run_for_project_incremental(chapters, stale_ids=stale_ids, cached_qc=cached)
            to_save: dict[int, dict] = {}
            meta_by_index = {int(meta.get("chapter_index") or 0): meta for meta in metas}
            for chapter in chapters:
                index = int(chapter["id"])
                qc = attach_qc_fingerprint(result.get(index, {}), chapter["_fingerprint"])
                if cached.get(index) != qc:
                    to_save[index] = qc
                meta = meta_by_index.get(index, {})
                for issue in qc.get("issues") or []:
                    if not isinstance(issue, dict):
                        continue
                    hit = str(issue.get("hit") or "").strip()
                    findings.append({
                        "layer": "quick",
                        "project_source_id": source_id,
                        "chapter_index": index,
                        "chapter_title": str(meta.get("chapter_title") or ""),
                        "code": str(issue.get("key") or "QC"),
                        "severity": str(qc.get("severity") or "warn"),
                        "message": hit or str(issue.get("key") or "QC finding"),
                        "translation_excerpt": hit,
                        "details": dict(issue),
                    })
                done += 1
                self.progress.emit(done, total, f"Быстрая: {_chapter_label(meta)}")
                self._check_stop()
            if to_save:
                self.project_store.save_translation_qc_batch(project_source_id=source_id, qc_by_chapter_index=to_save)
        return {"mode": "quick", "findings": findings, "chapters": len(metadata), "cache_hits": cache_hits}

    def _semantic_finding(self, material: dict, finding: dict) -> dict:
        evidence = dict(finding.get("evidence") or {})
        meta = material["meta"]
        return {
            "layer": "semantic",
            "project_source_id": material["source_id"],
            "chapter_index": material["chapter_index"],
            "chapter_title": str(meta.get("chapter_title") or ""),
            "code": str(finding.get("code") or "SEMANTIC"),
            "severity": str(finding.get("severity") or "warning"),
            "message": str(finding.get("message") or ""),
            "source_excerpt": str(evidence.get("source_excerpt") or ""),
            "translation_excerpt": str(evidence.get("translation_excerpt") or ""),
            "details": {**finding, "evidence": evidence},
        }

    def _run_semantic(self) -> dict:
        assert self._api is not None
        metadata = self._translated_metadata()
        findings: list[dict] = []
        cache_hits = 0
        authority = glossary_authority(self.glossary)
        for pos, meta in enumerate(metadata, 1):
            self._check_stop()
            material = self._material(meta)
            fp = build_post_review_fingerprint(
                source_text=material["source_text"], translated_text=material["translated_text"],
                glossary=self.glossary, layer="semantic", model_id=self._api.model_id,
            )
            cached = self.quality_store.get_post_review_cache(
                project_source_id=material["source_id"], chapter_index=material["chapter_index"],
                layer="semantic", fingerprint=fp, model_id=self._api.model_id,
            )
            if cached is not None:
                result = cached
                cache_hits += 1
            else:
                prompt, payload = build_semantic_audit_prompt(
                    material["source_html"], material["translated_html"],
                    document_id=material["document_id"], provenance=material["provenance"], authority=authority,
                )
                raw = self._api.call(prompt, request_role="semantic_audit", label=f"[POST-REVIEW SEMANTIC] {_chapter_label(meta)}")
                result = parse_semantic_audit_response(raw, payload)
                self.quality_store.put_post_review_cache(
                    project_source_id=material["source_id"], chapter_index=material["chapter_index"],
                    layer="semantic", fingerprint=fp, model_id=self._api.model_id, result=result,
                )
            findings.extend(self._semantic_finding(material, item) for item in result.get("findings") or [])
            self.progress.emit(pos, max(1, len(metadata)), f"Смысл: {_chapter_label(meta)}")
        return {"mode": "semantic", "findings": findings, "chapters": len(metadata), "cache_hits": cache_hits, "model_id": self._api.model_id}

    def _run_book(self) -> dict:
        assert self._api is not None
        metadata = self._translated_metadata()
        all_claims: list[dict] = []
        cache_hits = 0
        stale: list[tuple[dict, dict, str]] = []
        for meta in metadata:
            self._check_stop()
            material = self._material(meta)
            fp = build_post_review_fingerprint(
                source_text=material["source_text"], translated_text=material["translated_text"],
                glossary=self.glossary, layer="book", model_id=self._api.model_id,
            )
            cached = self.quality_store.get_post_review_cache(
                project_source_id=material["source_id"], chapter_index=material["chapter_index"],
                layer="book", fingerprint=fp, model_id=self._api.model_id,
            )
            if cached is not None:
                all_claims.extend(list(cached.get("claims") or []))
                cache_hits += 1
            else:
                stale.append((meta, material, fp))
        processed = cache_hits
        for start in range(0, len(stale), 3):
            self._check_stop()
            chunk = stale[start:start + 3]
            payloads = [
                build_book_chapter_payload(
                    chapter_path=material["chapter_path"], revision_id=material["review_revision_id"],
                    source_html=material["source_html"], translated_html=material["translated_html"],
                    document_id=material["document_id"], provenance=material["provenance"],
                )
                for _, material, _ in chunk
            ]
            prompt = build_book_claim_extraction_prompt(payloads)
            raw = self._api.call(prompt, request_role="book_consistency", label="[POST-REVIEW BOOK]", max_output_tokens=6144)
            parsed = parse_book_claim_response(raw, payloads)
            by_path: dict[str, list[dict]] = defaultdict(list)
            for claim in parsed.get("claims") or []:
                by_path[str(claim.get("chapter_path") or "")].append(claim)
                all_claims.append(claim)
            for meta, material, fp in chunk:
                result = {"claims": by_path.get(material["chapter_path"], []), "invalid_claims": int(parsed.get("invalid_claims") or 0)}
                self.quality_store.put_post_review_cache(
                    project_source_id=material["source_id"], chapter_index=material["chapter_index"],
                    layer="book", fingerprint=fp, model_id=self._api.model_id, result=result,
                )
                processed += 1
                self.progress.emit(processed, max(1, len(metadata)), f"Книга: {_chapter_label(meta)}")
        meta_by_path = {
            _chapter_key(int(meta.get("project_source_id") or 0), int(meta.get("chapter_index") or 0)): meta
            for meta in metadata
        }
        findings: list[dict] = []
        for conflict in detect_book_consistency_conflicts(all_claims):
            path = str(conflict.get("chapter_path") or "")
            meta = meta_by_path.get(path, {})
            evidence = dict(conflict.get("evidence") or {})
            findings.append({
                "layer": "book",
                "project_source_id": int(meta.get("project_source_id") or 0),
                "chapter_index": int(meta.get("chapter_index") or 0),
                "chapter_title": str(meta.get("chapter_title") or ""),
                "code": str(conflict.get("code") or "BOOK_DRIFT"),
                "severity": str(conflict.get("severity") or "warning"),
                "message": str(conflict.get("message") or ""),
                "source_excerpt": str(evidence.get("entity_key") or ""),
                "translation_excerpt": str(conflict.get("quote") or ""),
                "details": conflict,
            })
        return {"mode": "book", "findings": findings, "chapters": len(metadata), "cache_hits": cache_hits, "claims": len(all_claims), "model_id": self._api.model_id}

    def _run_literary(self) -> dict:
        assert self._api is not None
        metadata = self._translated_metadata()
        findings: list[dict] = []
        cache_hits = 0
        for pos, meta in enumerate(metadata, 1):
            self._check_stop()
            material = self._material(meta)
            fp = build_post_review_fingerprint(
                source_text="", translated_text=material["translated_text"], glossary=[],
                layer="literary", model_id=self._api.model_id,
            )
            cached = self.quality_store.get_post_review_cache(
                project_source_id=material["source_id"], chapter_index=material["chapter_index"],
                layer="literary", fingerprint=fp, model_id=self._api.model_id,
            )
            if cached is not None:
                result = cached
                cache_hits += 1
            else:
                prompt, payload = build_literary_review_prompt(material["literary_html"], chapter_label=_chapter_label(meta))
                raw = self._api.call(prompt, request_role="consistency", label=f"[POST-REVIEW LITERARY] {_chapter_label(meta)}")
                result = parse_literary_review_response(raw, payload)
                self.quality_store.put_post_review_cache(
                    project_source_id=material["source_id"], chapter_index=material["chapter_index"],
                    layer="literary", fingerprint=fp, model_id=self._api.model_id, result=result,
                )
            for item in result.get("findings") or []:
                findings.append({
                    "layer": "literary",
                    "project_source_id": material["source_id"],
                    "chapter_index": material["chapter_index"],
                    "chapter_title": str(meta.get("chapter_title") or ""),
                    "code": str(item.get("code") or "LITERARY"),
                    "severity": str(item.get("severity") or "warning"),
                    "message": str(item.get("message") or ""),
                    "translation_excerpt": str(item.get("excerpt") or ""),
                    "details": dict(item),
                })
            self.progress.emit(pos, max(1, len(metadata)), f"Литредактор: {_chapter_label(meta)}")
        return {"mode": "literary", "findings": findings, "chapters": len(metadata), "cache_hits": cache_hits, "model_id": self._api.model_id}

    def _run_alice_literary(self) -> dict:
        assert self._alice is not None
        metadata = self._alice_metadata()
        findings: list[dict] = []
        cache_hits = 0
        provider_calls = 0
        rejected = 0
        chapter_total = max(1, len(metadata))
        overall_total = chapter_total * 1000
        self._log(f"Alice: в области {len(metadata)} переведённых глав")
        if not metadata:
            self.progress.emit(overall_total, overall_total, "Alice: нет глав для обработки")
        for pos, meta in enumerate(metadata, 1):
            self._check_stop()
            label = _chapter_label(meta)
            chapter_base = (pos - 1) * 1000
            self._log(f"Глава {pos}/{len(metadata)}: {label} — подготовка snapshot")
            self.progress.emit(chapter_base, overall_total, f"Alice: глава {pos}/{len(metadata)} — подготовка")
            material = self._material(meta)
            fp = build_post_review_fingerprint(
                source_text="",
                translated_text=material["translated_text"],
                glossary=self.glossary,
                layer="alice_literary",
                model_id=self._alice.model_id,
            )
            cached = self.quality_store.get_post_review_cache(
                project_source_id=material["source_id"],
                chapter_index=material["chapter_index"],
                layer="alice_literary",
                fingerprint=fp,
                model_id=self._alice.model_id,
            )
            if cached is not None:
                result = cached
                cache_hits += 1
                self._log(f"Глава {pos}/{len(metadata)}: cache hit — provider не вызывается")
                self.progress.emit(chapter_base + 1000, overall_total, f"Alice: глава {pos}/{len(metadata)} — cache hit")
            else:
                windows = build_alice_literary_windows(
                    material["literary_html"],
                    glossary=self.glossary,
                    chapter_label=label,
                )
                self._log(f"Глава {pos}/{len(metadata)}: подготовлено окон {len(windows)}")
                window_results: list[dict] = []
                self._alice.begin_chapter()
                try:
                    if not windows:
                        self._log(f"Глава {pos}/{len(metadata)}: нет editable target slots")
                    for window_index, window in enumerate(windows, 1):
                        self._check_stop()
                        before_ratio = int(((window_index - 1) / max(1, len(windows))) * 1000)
                        self.progress.emit(
                            chapter_base + before_ratio,
                            overall_total,
                            f"Alice: глава {pos}/{len(metadata)}, окно {window_index}/{len(windows)} — отправка",
                        )
                        self._log(
                            f"Глава {pos}/{len(metadata)}: окно {window_index}/{len(windows)} — "
                            f"editable slots={len(window.payload.get('editable_slot_ids') or [])}; отправка"
                        )
                        raw = self._alice.call(
                            window.prompt,
                            label=f"[ALICE LITERARY] {label} window={window_index}/{len(windows)}",
                        )
                        provider_calls += 1
                        self._log(
                            f"Глава {pos}/{len(metadata)}: окно {window_index}/{len(windows)} — "
                            f"ответ получен, chars={len(raw)}; проверяю gates"
                        )
                        parsed = parse_alice_literary_response(raw, window.payload)
                        window_results.append(parsed)
                        accepted_count = len(parsed.get("changes") or [])
                        rejected_count = len(parsed.get("rejected_changes") or [])
                        self._log(
                            f"Глава {pos}/{len(metadata)}: окно {window_index}/{len(windows)} — "
                            f"accepted={accepted_count}, rejected={rejected_count}"
                        )
                        after_ratio = int((window_index / max(1, len(windows))) * 1000)
                        self.progress.emit(
                            chapter_base + after_ratio,
                            overall_total,
                            f"Alice: глава {pos}/{len(metadata)}, окно {window_index}/{len(windows)} — ответ обработан",
                        )
                finally:
                    self._alice.end_chapter()
                result = merge_alice_literary_results(window_results)
                self._log(
                    f"Глава {pos}/{len(metadata)}: итог proposals={len(result.get('changes') or [])}, "
                    f"rejected={len(result.get('rejected_changes') or [])}"
                )
                self.quality_store.put_post_review_cache(
                    project_source_id=material["source_id"],
                    chapter_index=material["chapter_index"],
                    layer="alice_literary",
                    fingerprint=fp,
                    model_id=self._alice.model_id,
                    result=result,
                )
            rejected += len(result.get("rejected_changes") or [])
            for item in result.get("changes") or []:
                if not isinstance(item, dict):
                    continue
                action = str(item.get("action") or "")
                before = str(item.get("before_text") or "")
                if action == "merge_next":
                    before = before + "\n" + str(item.get("next_before_text") or "")
                findings.append({
                    "layer": "alice_literary",
                    "project_source_id": material["source_id"],
                    "chapter_index": material["chapter_index"],
                    "chapter_title": str(meta.get("chapter_title") or ""),
                    "code": f"ALICE_{str(item.get('category') or 'EDIT')}",
                    "severity": "medium" if bool(item.get("safe_to_apply")) else "warning",
                    "message": str(item.get("reason") or "Alice предлагает литературную правку"),
                    "translation_excerpt": before,
                    "details": dict(item),
                })
            self.progress.emit(pos * 1000, overall_total, f"Alice: глава {pos}/{len(metadata)} завершена")
        self._log(
            f"Alice завершено: глав={len(metadata)}, provider_calls={provider_calls}, cache_hits={cache_hits}, "
            f"findings={len(findings)}, rejected={rejected}"
        )
        return {
            "mode": "alice_literary",
            "findings": findings,
            "chapters": len(metadata),
            "cache_hits": cache_hits,
            "provider_calls": provider_calls,
            "rejected_changes": rejected,
            "model_id": self._alice.model_id,
        }


class ProjectPostReviewWidget(QWidget):
    """Incremental second-line review for already translated chapters."""

    chapter_open_requested = pyqtSignal(object)
    project_log_requested = pyqtSignal(str)

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        project_id: int,
        glossary_provider: Callable[[], list[dict]],
        api_context_provider: Callable[[], dict] | None = None,
        chapter_scope_provider: Callable[[], dict] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.project_store = project_store
        self.project_id = int(project_id or 0)
        self.glossary_provider = glossary_provider
        self.api_context_provider = api_context_provider
        self.chapter_scope_provider = chapter_scope_provider
        self._project_folder = Path.cwd() / "data" / "gemini" / "projects" / f"project_{self.project_id}"
        self._project_manager = None
        self._quality_store = None
        self._thread: QThread | None = None
        self._worker: _PostReviewWorker | None = None
        self._request_id = 0
        self._latest_request_id = 0
        self._results: dict[str, list[dict]] = {key: [] for key in _LAYER_LABELS}
        self._visible_rows: list[dict] = []
        self._page = 0
        self._loaded_once = False
        self._dirty = True
        self._data_revision = 0
        self._active_data_revision = 0
        self._external_busy = False
        self._external_busy_reasons: set[str] = set()
        self._closing = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)
        intro = QLabel(
            "Вторая линия контроля готового перевода. «Смысл», «Книга» и «Литредактор» используют Gemini только для review: "
            "их AI-результаты не переписывают главы автоматически. «Alice худредакт» использует встроенный Alice Provider 0.9.0, "
            "предлагает slot-diff и ничего не применяет без подтверждения пользователя."
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        actions = QHBoxLayout()
        self.quick_button = QPushButton("⚡ Быстрая")
        self.semantic_button = QPushButton("🧠 Смысл")
        self.book_button = QPushButton("📚 Книга")
        self.literary_button = QPushButton("✍ Литредактор")
        self.alice_literary_button = QPushButton("✨ Alice худредакт")
        self.alice_literary_button.setToolTip("Консервативная художественная правка готового русского текста через Alice Provider 0.9.0. Правки сначала показываются как diff.")
        self.stop_button = QPushButton("⏹ Стоп")
        self.stop_button.setEnabled(False)
        self.quick_button.clicked.connect(lambda: self._start("quick"))
        self.semantic_button.clicked.connect(lambda: self._start("semantic"))
        self.book_button.clicked.connect(lambda: self._start("book"))
        self.literary_button.clicked.connect(lambda: self._start("literary"))
        self.alice_literary_button.clicked.connect(lambda: self._start("alice_literary"))
        self.stop_button.clicked.connect(self._stop)
        for button in (self.quick_button, self.semantic_button, self.book_button, self.literary_button, self.alice_literary_button):
            actions.addWidget(button)
        actions.addStretch(1)
        actions.addWidget(self.stop_button)
        root.addLayout(actions)

        self.summary = QLabel("—")
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        root.addWidget(self.progress)

        self.operation_log = QPlainTextEdit()
        self.operation_log.setReadOnly(True)
        self.operation_log.setMaximumBlockCount(1500)
        self.operation_log.setMaximumHeight(125)
        self.operation_log.setPlaceholderText("Журнал Alice: глава, окно, отправка, ожидание ответа, gates и итог.")
        self.operation_log.setVisible(False)
        root.addWidget(self.operation_log)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Слой", "Source", "Глава", "Тип", "Важность", "Описание", "Фрагмент"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 110)
        self.table.setColumnWidth(1, 75)
        self.table.setColumnWidth(2, 170)
        self.table.setColumnWidth(3, 170)
        self.table.setColumnWidth(4, 90)
        self.table.itemSelectionChanged.connect(self._show_selected_details)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._open_selected())
        root.addWidget(self.table, 1)

        pager = QHBoxLayout()
        self.prev_button = QPushButton("←")
        self.next_button = QPushButton("→")
        self.page_label = QLabel("0 / 0")
        self.open_button = QPushButton("Открыть главу")
        self.apply_alice_button = QPushButton("Применить безопасные правки главы")
        self.apply_alice_button.setEnabled(False)
        self.prev_button.clicked.connect(lambda: self._set_page(self._page - 1))
        self.next_button.clicked.connect(lambda: self._set_page(self._page + 1))
        self.open_button.clicked.connect(self._open_selected)
        self.apply_alice_button.clicked.connect(self._apply_alice_chapter)
        pager.addWidget(self.prev_button)
        pager.addWidget(self.next_button)
        pager.addWidget(self.page_label)
        pager.addStretch(1)
        pager.addWidget(self.apply_alice_button)
        pager.addWidget(self.open_button)
        root.addLayout(pager)

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumBlockCount(2000)
        self.details.setPlaceholderText("Выберите проблему, чтобы увидеть evidence и технические детали.")
        self.details.setMaximumHeight(190)
        root.addWidget(self.details)
        self._refresh_pager()

    def _ensure_quality_store(self):
        if self._quality_store is None:
            self._project_manager = TranslationProjectManager(str(self._project_folder))
            self._quality_store = self._project_manager.quality_store
        return self._quality_store

    def ensure_loaded(self) -> None:
        if self._closing or self._loaded_once:
            return
        translated = sum(1 for row in self.project_store.list_project_source_chapter_metadata(self.project_id) if int(row.get("translated_text_len") or 0) > 0)
        self.summary.setText(
            f"Переведённых глав: <b>{translated}</b>. Проверки запускаются вручную; неизменившиеся AI-главы берутся из fingerprint-кэша."
        )
        self._loaded_once = True

    def mark_dirty(self) -> None:
        # Никогда не показываем старые findings как актуальные после правки текста/глоссария. Durable cache остаётся и сам отфильтруется fingerprint-ом.
        self._dirty = True
        self._data_revision += 1
        self._results = {key: [] for key in _LAYER_LABELS}
        self._visible_rows = []
        self._page = 0
        self._render_page()
        if self._thread is None:
            self.summary.setText("Текст или глоссарий изменился. При следующем запуске будут пересчитаны только stale-главы.")

    def set_external_busy(self, busy: bool, *, reason: str = "project_mutation") -> None:
        # Не запускает review поверх операций, которые могут менять source/translation/glossary во время чтения snapshot-а.
        key = str(reason or "project_mutation").strip() or "project_mutation"
        if busy:
            self._external_busy_reasons.add(key)
        else:
            self._external_busy_reasons.discard(key)
        self._external_busy = bool(self._external_busy_reasons)
        self._set_busy(self._thread is not None)
        if self._external_busy and self._thread is None:
            self.summary.setText("Перепроверка временно недоступна: проект сейчас изменяется другой операцией.")

    def is_running(self) -> bool:
        # _thread назначается до QThread.start(), поэтому это также закрывает короткое окно гонки перед фактическим запуском потока.
        return self._thread is not None

    def _api_context(self) -> dict | None:
        if not callable(self.api_context_provider):
            QMessageBox.warning(self, "Перепроверка", "Gemini runtime недоступен для этой карточки")
            return None
        try:
            context = self.api_context_provider()
        except Exception as exc:
            QMessageBox.warning(self, "Перепроверка", str(exc))
            return None
        if not isinstance(context, dict) or not context.get("api_keys") or not context.get("model"):
            QMessageBox.warning(self, "Перепроверка", "Нет сохранённых Gemini API keys или не выбрана модель")
            return None
        return context

    def _chapter_scope(self) -> dict:
        if not callable(self.chapter_scope_provider):
            return {}
        try:
            value = self.chapter_scope_provider()
        except Exception:
            return {}
        return dict(value) if isinstance(value, dict) else {}

    def _start(self, mode: str) -> None:
        if self._external_busy:
            QMessageBox.information(self, "Перепроверка", "Сначала завершите операцию, которая изменяет проект")
            return
        if self._thread is not None:
            QMessageBox.information(self, "Перепроверка", "Сначала завершите текущую проверку")
            return
        api_context = None
        chapter_scope = {}
        if mode == "alice_literary":
            status = alice_provider_status()
            if not bool(status.get("available")):
                QMessageBox.warning(self, "Alice худредакт", f"Alice Provider недоступен: {status.get('error') or 'unknown error'}")
                return
            chapter_scope = self._chapter_scope()
            scoped_source = int(chapter_scope.get("project_source_id") or 0)
            scoped_indexes = [int(value) for value in chapter_scope.get("chapter_indexes") or [] if int(value or 0) > 0]
            scope_text = (
                f"source={scoped_source}, глав={len(scoped_indexes)}"
                if scoped_source > 0 and scoped_indexes
                else "все переведённые главы проекта"
            )
            answer = QMessageBox.question(
                self,
                "Alice художественный редактор",
                "Запустить Alice-худредакт?\n\n"
                f"Область: {scope_text}.\n"
                "Модель получит только русский target + заблокированные формы глоссария. "
                "Она вернёт slot-diff; DB не изменится, пока вы явно не нажмёте «Применить безопасные правки главы».",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self.operation_log.clear()
            self.operation_log.setVisible(True)
            self._append_log("Старт Alice худредакта")
        elif mode != "quick":
            answer = QMessageBox.question(
                self,
                "Перепроверка через Gemini",
                f"Запустить слой «{_LAYER_LABELS[mode]}»? API вызывается только для глав, чей fingerprint изменился или ещё не проверялся.",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            api_context = self._api_context()
            if api_context is None:
                return
        glossary = list(self.glossary_provider() or []) if callable(self.glossary_provider) else []
        try:
            quality_store = self._ensure_quality_store()
        except Exception as exc:
            QMessageBox.warning(self, "Перепроверка", f"Не удалось открыть quality DB: {exc}")
            return
        self._request_id += 1
        self._latest_request_id = self._request_id
        self._active_data_revision = self._data_revision
        thread = QThread(self)
        worker = _PostReviewWorker(
            request_id=self._request_id,
            mode=mode,
            project_id=self.project_id,
            project_store=self.project_store,
            quality_store=quality_store,
            glossary=glossary,
            api_context=api_context,
            chapter_scope=chapter_scope,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_progress)
        worker.log.connect(self._on_log)
        worker.finished.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_thread_finished)
        self._thread = thread
        self._worker = worker
        self._set_busy(True)
        self.summary.setText(f"«{_LAYER_LABELS[mode]}»: подготовка…")
        thread.start()

    def _stop(self) -> None:
        if self._worker is not None:
            if str(getattr(self._worker, "mode", "")) == "alice_literary":
                self._append_log("Остановка Alice запрошена пользователем")
            self._worker.request_stop()
            self.summary.setText("Останавливаю после текущего безопасного шага…")

    def _set_busy(self, busy: bool) -> None:
        can_start = not busy and not self._external_busy
        for button in (self.quick_button, self.semantic_button, self.book_button, self.literary_button, self.alice_literary_button):
            button.setEnabled(can_start)
        self.apply_alice_button.setEnabled(can_start and self._selected_alice_finding() is not None)
        self.stop_button.setEnabled(busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.setRange(0, 0)

    def _append_log(self, text: str) -> None:
        rendered = str(text)
        stamp = QTime.currentTime().toString("HH:mm:ss")
        self.operation_log.appendPlainText(f"[{stamp}] {rendered}")
        bar = self.operation_log.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.project_log_requested.emit(f"[ALICE][POST-REVIEW] {rendered}")

    def _on_log(self, request_id: int, text: str) -> None:
        if int(request_id) != self._latest_request_id:
            return
        self.operation_log.setVisible(True)
        self._append_log(text)

    def _on_progress(self, current: int, total: int, text: str) -> None:
        self.progress.setRange(0, max(1, int(total)))
        self.progress.setValue(min(max(0, int(current)), max(1, int(total))))
        if str(text).startswith("Alice:"):
            self.progress.setFormat(f"{text} — %p%")
        else:
            self.progress.setFormat(f"{text} — %v/%m")

    def _on_finished(self, request_id: int, payload: object) -> None:
        if int(request_id) != self._latest_request_id:
            return
        if self._active_data_revision != self._data_revision:
            self.summary.setText("Текст изменился во время проверки. Результат не показан; следующий запуск возьмёт актуальный fingerprint.")
            return
        result = dict(payload) if isinstance(payload, dict) else {}
        mode = str(result.get("mode") or "")
        if mode == "alice_literary":
            self._append_log("Worker завершил Alice-операцию")
        if result.get("cancelled"):
            self.summary.setText("Проверка остановлена. Уже сохранённый fingerprint-кэш не потерян.")
            return
        findings = [dict(item) for item in result.get("findings") or [] if isinstance(item, dict)]
        if mode in self._results:
            self._results[mode] = findings
        self._dirty = False
        self._rebuild_rows()
        extra = ""
        if mode != "quick":
            extra = f" · cache hit: {int(result.get('cache_hits') or 0)}/{int(result.get('chapters') or 0)} · model: {result.get('model_id') or '—'}"
        if mode == "book":
            extra += f" · claims: {int(result.get('claims') or 0)}"
        if mode == "alice_literary":
            extra += f" · Alice calls: {int(result.get('provider_calls') or 0)} · rejected by gates: {int(result.get('rejected_changes') or 0)}"
        self.summary.setText(
            f"«{_LAYER_LABELS.get(mode, mode)}»: глав {int(result.get('chapters') or 0)}, найдено проблем {len(findings)}{extra}"
        )

    def _on_failed(self, request_id: int, message: str) -> None:
        if int(request_id) != self._latest_request_id:
            return
        self.summary.setText(f"Ошибка перепроверки: {message}")
        if self.operation_log.isVisible():
            self._append_log(f"ОШИБКА: {message}")
        QMessageBox.warning(self, "Перепроверка", str(message))

    def _on_thread_finished(self) -> None:
        thread = self._thread
        self._thread = None
        self._worker = None
        self._set_busy(False)
        if thread is not None:
            thread.deleteLater()

    def _rebuild_rows(self) -> None:
        rows = [item for mode in ("quick", "semantic", "book", "literary", "alice_literary") for item in self._results[mode]]
        rows.sort(key=lambda item: (_severity_rank(str(item.get("severity") or "")), int(item.get("chapter_index") or 0), str(item.get("code") or "")))
        self._visible_rows = rows
        self._page = min(self._page, max(0, (len(rows) - 1) // _PAGE_SIZE))
        self._render_page()

    def _set_page(self, page: int) -> None:
        pages = max(1, (len(self._visible_rows) + _PAGE_SIZE - 1) // _PAGE_SIZE)
        self._page = max(0, min(int(page), pages - 1))
        self._render_page()

    def _render_page(self) -> None:
        start = self._page * _PAGE_SIZE
        rows = self._visible_rows[start:start + _PAGE_SIZE]
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(rows))
            for row_index, finding in enumerate(rows):
                source_id = int(finding.get("project_source_id") or 0)
                chapter_index = int(finding.get("chapter_index") or 0)
                title = str(finding.get("chapter_title") or "").strip()
                chapter = f"{chapter_index}. {title}" if title else f"Глава {chapter_index}"
                excerpt = str(finding.get("translation_excerpt") or finding.get("source_excerpt") or "")
                values = [
                    _LAYER_LABELS.get(str(finding.get("layer") or ""), str(finding.get("layer") or "")),
                    str(source_id),
                    chapter,
                    str(finding.get("code") or ""),
                    str(finding.get("severity") or ""),
                    str(finding.get("message") or ""),
                    excerpt,
                ]
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if col == 0:
                        item.setData(Qt.ItemDataRole.UserRole, finding)
                    self.table.setItem(row_index, col, item)
        finally:
            self.table.setUpdatesEnabled(True)
        self._refresh_pager()
        self.details.clear()

    def _refresh_pager(self) -> None:
        total = len(self._visible_rows)
        pages = max(1, (total + _PAGE_SIZE - 1) // _PAGE_SIZE)
        self.page_label.setText(f"{self._page + 1 if total else 0} / {pages if total else 0} · проблем: {total}")
        self.prev_button.setEnabled(total > 0 and self._page > 0)
        self.next_button.setEnabled(total > 0 and self._page + 1 < pages)
        self.open_button.setEnabled(bool(self._selected_finding()))
        self.apply_alice_button.setEnabled(self._thread is None and not self._external_busy and self._selected_alice_finding() is not None)

    def _selected_finding(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        value = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return dict(value) if isinstance(value, dict) else None

    def _selected_alice_finding(self) -> dict | None:
        finding = self._selected_finding()
        if not finding or str(finding.get("layer") or "") != "alice_literary":
            return None
        details = finding.get("details")
        return finding if isinstance(details, dict) and details.get("edited_text") else None

    def _show_selected_details(self) -> None:
        finding = self._selected_finding()
        self.open_button.setEnabled(bool(finding))
        if not finding:
            self.details.clear()
            return
        details = finding.get("details") if isinstance(finding.get("details"), dict) else {}
        text = [
            f"Слой: {_LAYER_LABELS.get(str(finding.get('layer') or ''), finding.get('layer') or '')}",
            f"Код: {finding.get('code') or '—'}",
            f"Важность: {finding.get('severity') or '—'}",
            f"Описание: {finding.get('message') or '—'}",
        ]
        if finding.get("source_excerpt"):
            text.append(f"\nSOURCE:\n{finding['source_excerpt']}")
        if finding.get("translation_excerpt"):
            text.append(f"\nTRANSLATION:\n{finding['translation_excerpt']}")
        if details:
            if str(finding.get("layer") or "") == "alice_literary":
                before = str(details.get("before_text") or "")
                if str(details.get("action") or "") == "merge_next":
                    before = before + "\n" + str(details.get("next_before_text") or "")
                text.append(f"\nALICE BEFORE:\n{before}")
                text.append(f"\nALICE AFTER:\n{str(details.get('edited_text') or '')}")
                text.append(f"\nconfidence={details.get('confidence')} · safe_to_apply={bool(details.get('safe_to_apply'))}")
            text.append("\nDETAILS:\n" + json.dumps(details, ensure_ascii=False, indent=2, default=str))
        self.details.setPlainText("\n".join(text))
        self.apply_alice_button.setEnabled(self._thread is None and not self._external_busy and self._selected_alice_finding() is not None)

    def _apply_alice_chapter(self) -> None:
        finding = self._selected_alice_finding()
        if not finding:
            return
        if self._thread is not None or self._external_busy:
            QMessageBox.information(self, "Alice худредакт", "Сначала завершите текущую операцию")
            return
        source_id = int(finding.get("project_source_id") or 0)
        chapter_index = int(finding.get("chapter_index") or 0)
        chapter_changes = [
            dict(item.get("details"))
            for item in self._results.get("alice_literary", [])
            if isinstance(item, dict)
            and int(item.get("project_source_id") or 0) == source_id
            and int(item.get("chapter_index") or 0) == chapter_index
            and isinstance(item.get("details"), dict)
            and bool(item.get("details", {}).get("safe_to_apply"))
        ]
        if not chapter_changes:
            QMessageBox.information(self, "Alice худредакт", "В этой главе нет правок, прошедших safe-to-apply gate")
            return
        answer = QMessageBox.question(
            self,
            "Применить Alice-редактуру",
            f"Применить {len(chapter_changes)} безопасных правок к главе {chapter_index}?\n\n"
            "Глава станет «Отредактирована»: старый translation provenance/revision будет сброшен, чтобы не показывать устаревшее выравнивание.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        row = self.project_store.get_source_chapter(source_id, chapter_index) or {}
        current_html = str(row.get("translated_html") or "")
        current_text = str(row.get("translated_text") or "")
        if not current_html.strip():
            current_html = single_slot_html(current_text)
        try:
            edited_html, edited_text, applied = apply_alice_literary_changes(current_html, chapter_changes)
            if applied <= 0:
                raise ValueError("Нет применимых Alice-правок")
            self.project_store.save_chapter_translation_edit(
                project_source_id=source_id,
                chapter_index=chapter_index,
                translated_html=edited_html,
                translated_text=edited_text,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Alice худредакт", f"Правки не применены: {type(exc).__name__}: {exc}")
            return
        self.mark_dirty()
        self.summary.setText(f"Alice: к главе {chapter_index} применено правок: {applied}. Перевод сохранён как ручная редакция.")
        QMessageBox.information(self, "Alice худредакт", f"Применено правок: {applied}. Глава сохранена в БД.")
        self.chapter_open_requested.emit({
            "project_id": self.project_id,
            "project_source_id": source_id,
            "chapter_index": chapter_index,
        })

    def _open_selected(self) -> None:
        finding = self._selected_finding()
        if not finding:
            return
        source_id = int(finding.get("project_source_id") or 0)
        chapter_index = int(finding.get("chapter_index") or 0)
        if source_id <= 0 or chapter_index <= 0:
            return
        self.chapter_open_requested.emit({
            "project_id": self.project_id,
            "project_source_id": source_id,
            "chapter_index": chapter_index,
        })

    def shutdown(self) -> None:
        self._closing = True
        if self._worker is not None:
            self._worker.request_stop()
        if self._thread is not None and self._thread.isRunning():
            self._thread.quit()
            self._thread.wait(30000)
        self._thread = None
        self._worker = None
        if self._quality_store is not None:
            try:
                self._quality_store.close()
            except Exception:
                pass
        self._quality_store = None
        self._project_manager = None
