from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from full_cycle_app.publishing.content import text_to_html


ARCHIVE_FORMAT = "full_cycle_app.chapter_exchange"
ARCHIVE_VERSION = 1
MANIFEST_NAME = "manifest.json"
KIND_SOURCE = "source"
KIND_TRANSLATION = "translation"


class ChapterExchangeError(ValueError):
    pass


def _sha256_text(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _safe_name(value: str, fallback: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(value or "")).strip(" ._")
    return clean[:120] or fallback


def suggested_archive_name(*, project_title: str, source_domain: str, kind: str) -> str:
    label = "исходники" if str(kind) == KIND_SOURCE else "переводы"
    project = _safe_name(project_title, "project")
    domain = _safe_name(source_domain, "source")
    return f"{project} - {domain} - {label}.zip"


def _project_source_metadata(store, project_source_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    source = store.get_project_source(int(project_source_id or 0))
    if not source:
        raise ChapterExchangeError("Источник проекта не найден")
    project = store.get_project(int(source.get("project_id") or 0))
    if not project:
        raise ChapterExchangeError("Проект источника не найден")
    return dict(project), dict(source)


def _base_manifest(store, project_source_id: int, *, kind: str) -> dict[str, Any]:
    project, source = _project_source_metadata(store, project_source_id)
    return {
        "format": ARCHIVE_FORMAT,
        "version": ARCHIVE_VERSION,
        "kind": str(kind),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "project": {
            "id": int(project.get("id") or 0),
            "title": str(project.get("title_ru") or ""),
            "rulate_book_id": int(project.get("rulate_book_id") or 0),
        },
        "source": {
            "id": int(source.get("id") or 0),
            "source_url": str(source.get("source_url") or ""),
            "domain": str(source.get("domain") or source.get("source_domain") or ""),
            "external_book_id": str(source.get("external_book_id") or ""),
        },
        "chapters": [],
    }




def _archive_readme(kind: str) -> str:
    if str(kind) == KIND_SOURCE:
        return (
            "full_cycle_app — экспорт собранных исходников\n\n"
            "chapters/*.txt  — рабочая версия главы. Эти файлы можно редактировать перед реимпортом.\n"
            "original/*.txt  — parser-original, сохранённый отдельно для точного восстановления.\n"
            "manifest.json   — привязка файлов к номерам глав и источнику. Не переименовывайте файлы без правки manifest.\n\n"
            "Если chapters/*.txt был изменён, при реимпорте он станет edited-копией, а существующий перевод главы будет помечен stale.\n"
        )
    return (
        "full_cycle_app — экспорт переводов\n\n"
        "chapters/*.txt  — основной редактируемый текст перевода.\n"
        "html/*.html     — HTML-снимок перевода для точного восстановления форматирования.\n"
        "manifest.json   — привязка файлов к номерам глав и источнику. Не переименовывайте файлы без правки manifest.\n\n"
        "Если chapters/*.txt был изменён, при реимпорте TXT считается authoritative, а HTML будет пересобран из нового текста.\n"
        "Неизменённые главы сохраняют исходный translation status; внешне изменённые становятся edited.\n"
    )

def export_source_archive(store, project_source_id: int, output_path: str | Path) -> dict[str, Any]:
    manifest = _base_manifest(store, project_source_id, kind=KIND_SOURCE)
    rows = store.list_source_chapters_for_exchange(int(project_source_id or 0))
    rows = [row for row in rows if str(row.get("source_text") or "").strip() or str(row.get("edited_source_text") or "").strip()]
    if not rows:
        raise ChapterExchangeError("У выбранного источника нет собранных глав для экспорта")

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(out, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr("README.txt", _archive_readme(KIND_SOURCE).encode("utf-8"))
        for row in rows:
            index = int(row.get("chapter_index") or 0)
            if index <= 0:
                continue
            original = str(row.get("source_text") or "")
            normalized = str(row.get("normalized_source_text") or "")
            edited = str(row.get("edited_source_text") or "")
            has_edited = bool(str(row.get("edited_at") or "").strip())
            has_normalized = bool(normalized.strip())
            working = edited if has_edited else (normalized if has_normalized else original)
            working_name = f"chapters/{index:06d}.txt"
            original_name = f"original/{index:06d}.txt"
            archive.writestr(working_name, working.encode("utf-8"))
            archive.writestr(original_name, original.encode("utf-8"))
            manifest["chapters"].append({
                "chapter_index": index,
                "chapter_title": str(row.get("chapter_title") or ""),
                "chapter_url": str(row.get("chapter_url") or ""),
                "working_file": working_name,
                "original_file": original_name,
                "working_sha256": _sha256_text(working),
                "original_sha256": _sha256_text(original),
                "had_edited_copy": has_edited,
                "had_normalized_copy": has_normalized,
                "normalization_status": str(row.get("normalization_status") or ""),
                "normalization_meta_json": str(row.get("normalization_meta_json") or "{}"),
                "normalized_at": str(row.get("normalized_at") or ""),
            })
        manifest["chapter_count"] = len(manifest["chapters"])
        archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    return manifest


def export_translation_archive(store, project_source_id: int, output_path: str | Path) -> dict[str, Any]:
    manifest = _base_manifest(store, project_source_id, kind=KIND_TRANSLATION)
    rows = store.list_translation_chapters_for_exchange(int(project_source_id or 0))
    rows = [row for row in rows if str(row.get("translated_text") or "").strip()]
    if not rows:
        raise ChapterExchangeError("У выбранного источника нет переведённых глав для экспорта")

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(out, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr("README.txt", _archive_readme(KIND_TRANSLATION).encode("utf-8"))
        for row in rows:
            index = int(row.get("chapter_index") or 0)
            if index <= 0:
                continue
            text = str(row.get("translated_text") or "")
            html = str(row.get("translated_html") or "")
            text_name = f"chapters/{index:06d}.txt"
            html_name = f"html/{index:06d}.html"
            archive.writestr(text_name, text.encode("utf-8"))
            if html:
                archive.writestr(html_name, html.encode("utf-8"))
            manifest["chapters"].append({
                "chapter_index": index,
                "chapter_title": str(row.get("chapter_title") or ""),
                "chapter_url": str(row.get("chapter_url") or ""),
                "translation_status": str(row.get("translation_status") or ""),
                "translation_edited_at": str(row.get("translation_edited_at") or ""),
                "translation_source_hash": str(row.get("translation_source_hash") or ""),
                "text_file": text_name,
                "html_file": html_name if html else "",
                "text_sha256": _sha256_text(text),
                "html_sha256": _sha256_text(html) if html else "",
            })
        manifest["chapter_count"] = len(manifest["chapters"])
        archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    return manifest


def inspect_archive(path: str | Path) -> dict[str, Any]:
    archive_path = Path(path)
    try:
        with ZipFile(archive_path, "r") as archive:
            try:
                raw = archive.read(MANIFEST_NAME)
            except KeyError as exc:
                raise ChapterExchangeError("В архиве отсутствует manifest.json") from exc
    except BadZipFile as exc:
        raise ChapterExchangeError("Выбранный файл не является корректным ZIP-архивом") from exc
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ChapterExchangeError("manifest.json повреждён или имеет неверную кодировку") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != ARCHIVE_FORMAT:
        raise ChapterExchangeError("Это не архив обмена главами full_cycle_app")
    if int(manifest.get("version") or 0) != ARCHIVE_VERSION:
        raise ChapterExchangeError(f"Неподдерживаемая версия архива: {manifest.get('version')}")
    if str(manifest.get("kind") or "") not in {KIND_SOURCE, KIND_TRANSLATION}:
        raise ChapterExchangeError("В manifest указан неизвестный тип данных")
    chapters = manifest.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        raise ChapterExchangeError("В архиве нет глав")
    return manifest


def archive_matches_source(manifest: dict[str, Any], source: dict[str, Any]) -> bool:
    archive_source = manifest.get("source") if isinstance(manifest.get("source"), dict) else {}
    archive_domain = str(archive_source.get("domain") or "").lower().removeprefix("www.")
    current_domain = str(source.get("domain") or source.get("source_domain") or "").lower().removeprefix("www.")
    archive_external = str(archive_source.get("external_book_id") or "")
    current_external = str(source.get("external_book_id") or "")
    if archive_domain and current_domain and archive_domain != current_domain:
        return False
    if archive_external and current_external and archive_external != current_external:
        return False
    return True


def _read_utf8_member(archive: ZipFile, member: str, *, label: str) -> str:
    name = str(member or "").strip()
    if not name:
        raise ChapterExchangeError(f"В manifest не указан файл {label}")
    try:
        raw = archive.read(name)
    except KeyError as exc:
        raise ChapterExchangeError(f"В архиве отсутствует {name}") from exc
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ChapterExchangeError(f"Файл {name} должен быть UTF-8") from exc


def import_archive(store, project_source_id: int, archive_path: str | Path) -> dict[str, Any]:
    manifest = inspect_archive(archive_path)
    kind = str(manifest.get("kind") or "")
    current_source = store.get_project_source(int(project_source_id or 0)) or {}
    same_source = archive_matches_source(manifest, current_source)
    payload: list[dict[str, Any]] = []
    with ZipFile(Path(archive_path), "r") as archive:
        for item in manifest.get("chapters") or []:
            if not isinstance(item, dict):
                raise ChapterExchangeError("Некорректная запись главы в manifest")
            index = int(item.get("chapter_index") or 0)
            if index <= 0:
                raise ChapterExchangeError("Некорректный chapter_index в manifest")
            base = {
                "chapter_index": index,
                "chapter_title": str(item.get("chapter_title") or ""),
                "chapter_url": str(item.get("chapter_url") or ""),
            }
            if kind == KIND_SOURCE:
                working = _read_utf8_member(archive, str(item.get("working_file") or ""), label="рабочего исходника")
                original = _read_utf8_member(archive, str(item.get("original_file") or ""), label="оригинального исходника")
                if not working.strip() and not original.strip():
                    raise ChapterExchangeError(f"Глава #{index}: оба source-текста пусты")
                exported_working_hash = str(item.get("working_sha256") or "")
                changed_after_export = bool(exported_working_hash and _sha256_text(working) != exported_working_hash)
                had_edited = bool(item.get("had_edited_copy"))
                had_normalized = bool(item.get("had_normalized_copy"))
                # A user edit after export is authoritative. Otherwise preserve a derived normalized
                # working copy separately from parser-original instead of silently converting it to manual edit.
                edited = working if (changed_after_export or had_edited) else ""
                normalized_source = working if (had_normalized and not edited) else ""
                payload.append({
                    **base,
                    "source_text": original,
                    "normalized_source_text": normalized_source,
                    "normalization_status": str(item.get("normalization_status") or "") if normalized_source else "",
                    "normalization_meta_json": str(item.get("normalization_meta_json") or "{}") if normalized_source else "{}",
                    "normalized_at": str(item.get("normalized_at") or "") if normalized_source else "",
                    "edited_source_text": edited,
                })
            else:
                text = _read_utf8_member(archive, str(item.get("text_file") or ""), label="перевода")
                if not text.strip():
                    raise ChapterExchangeError(f"Глава #{index}: перевод пуст")
                exported_text_hash = str(item.get("text_sha256") or "")
                text_changed = bool(exported_text_hash and _sha256_text(text) != exported_text_hash)
                html_member = str(item.get("html_file") or "").strip()
                html = ""
                html_changed = False
                if html_member:
                    html = _read_utf8_member(archive, html_member, label="HTML перевода")
                    exported_html_hash = str(item.get("html_sha256") or "")
                    html_changed = bool(exported_html_hash and _sha256_text(html) != exported_html_hash)
                if text_changed:
                    # TXT является редактируемым authoritative-файлом. При внешней правке старый HTML
                    # нельзя реимпортировать, иначе содержимое rich/plain версий разойдётся.
                    html = text_to_html(text)
                elif not html:
                    html = text_to_html(text)
                externally_edited = bool(text_changed or html_changed)
                archived_status = str(item.get("translation_status") or "translated")
                restored_status = "edited" if externally_edited else (archived_status if archived_status in {"translated", "edited", "stale"} else "translated")
                archived_edited_at = str(item.get("translation_edited_at") or "")
                edited_at = (
                    datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                    if externally_edited
                    else (archived_edited_at if restored_status == "edited" else "")
                )
                source_hash = str(item.get("translation_source_hash") or "") if (same_source and not externally_edited) else ""
                payload.append({
                    **base,
                    "translated_text": text,
                    "translated_html": html,
                    "translation_status": restored_status,
                    "translation_source_hash": source_hash,
                    "translation_edited_at": edited_at,
                })

    if kind == KIND_SOURCE:
        result = store.import_source_chapter_snapshots(project_source_id=int(project_source_id or 0), chapters=payload)
    else:
        result = store.import_translation_chapter_snapshots(project_source_id=int(project_source_id or 0), translations=payload)
    return {
        "kind": kind,
        "chapter_count": len(payload),
        "chapter_indexes": [int(item["chapter_index"]) for item in payload],
        **(dict(result) if isinstance(result, dict) else {}),
    }
