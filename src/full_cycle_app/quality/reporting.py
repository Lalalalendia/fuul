from __future__ import annotations

from .rules import (
    annotations,
    hashlib,
    re,
    Counter,
    defaultdict,
    Callable,
    extract_chapter_number_smart,
    performance_profiler,
    _RE_WS,
    _RE_BAD_MARKERS,
    _PREFIX_RICH,
    _RE_AUTHOR_NOTES_MARKER,
    _SPAM_PATTERNS,
    _RE_SPAM_SEARCH,
    _RE_LLM_META,
    _RE_HTML_TAG,
    _RE_ENTITY,
    _RE_MD,
    _RE_MARK,
    HAN_REGEX,
    _RE_HAN,
    _RE_EN,
    TITLE_SPLIT_MARK,
    _RE_SITE_GARBAGE,
    _RE_RECAP_ANCHOR,
    _RE_CTA_QUESTION,
    _RE_IN_CHAPTER_N,
    STRUCTURE_QC_KEYS,
    _norm_ws,
    _sha1_text,
    _median,
    _uniq_str_list,
    _iqr_bounds,
)

class ReportingQcServiceMixin:
    def merge_structure_patch(self, old_qc: dict | None, patch: dict | None) -> dict:
        # Обновляет только структурную часть QC, сохраняя body-level результаты.
        """Replace metadata-only QC issues while keeping body-level results."""
        old_qc = old_qc if isinstance(old_qc, dict) else {}
        patch = patch if isinstance(patch, dict) else {}

        old_issues = [
            issue
            for issue in (old_qc.get("issues") or [])
            if isinstance(issue, dict) and issue.get("key") not in STRUCTURE_QC_KEYS
        ]
        issues = old_issues + [
            issue for issue in (patch.get("issues") or []) if isinstance(issue, dict)
        ]
        flags = [
            str(flag)
            for flag in (old_qc.get("flags") or [])
            if str(flag) not in STRUCTURE_QC_KEYS
        ]
        flags.extend(str(flag) for flag in (patch.get("flags") or []))

        metrics = dict(old_qc.get("metrics") or {})
        metrics.update(patch.get("metrics") or {})

        return {
            **old_qc,
            "flags": _uniq_str_list(flags),
            "issues": issues,
            "metrics": metrics,
            "severity": self._severity_from(issues, flags),
        }

    def merge_qc(self, old_qc: dict | None, chapter_qc: dict, project_patch: dict | None) -> dict:
        # Объединяет локальные и проектные QC-результаты без дублей.
        old_qc = old_qc if isinstance(old_qc, dict) else {}
        project_patch = project_patch if isinstance(project_patch, dict) else {}

        issues = []
        flags = []
        metrics = {}

        for iss in (chapter_qc.get("issues") or []):
            issues.append(iss)
        for iss in (project_patch.get("issues") or []):
            issues.append(iss)

        for flg in (chapter_qc.get("flags") or []):
            flags.append(flg)
        for flg in (project_patch.get("flags") or []):
            flags.append(flg)

        metrics.update(chapter_qc.get("metrics") or {})
        metrics.update(project_patch.get("metrics") or {})

        uniq = []
        seen = set()
        for it in issues:
            if not isinstance(it, dict):
                continue
            sig = (it.get("key"), it.get("hit"), it.get("pos"))
            if sig in seen:
                continue
            seen.add(sig)
            uniq.append(it)

        flags = _uniq_str_list(flags)
        severity = self._severity_from(uniq, flags)

        return {
            "flags": flags,
            "issues": uniq,
            "metrics": metrics,
            "severity": severity,
            "len": chapter_qc.get("len") or 0,
            "body_sig": chapter_qc.get("body_sig") or "",
            "title_sig": chapter_qc.get("title_sig") or "",
        }

    def run_for_project_incremental(
        self,
        chapters: list[dict],
        *,
        stale_ids: set[int],
        cached_qc: dict[int, dict],
    ) -> dict[int, dict]:
        # Пересчитывает дорогие chapter-checks только stale-главам, но сохраняет полный межглавный project-QC контекст.
        stale = {int(value) for value in stale_ids if int(value or 0) > 0}
        chapter_qc_map: dict[int, dict] = {}
        for chapter in chapters:
            cid = int(chapter.get("id") or 0)
            if cid <= 0:
                continue
            if cid in stale:
                chapter_qc_map[cid] = self.run_chapter_checks(chapter)
                continue
            cached = cached_qc.get(cid) if isinstance(cached_qc, dict) else None
            chapter_qc_map[cid] = dict(cached) if isinstance(cached, dict) else self.run_chapter_checks(chapter)

        project_patch_map = self.run_project_checks(chapters, chapter_qc_map=chapter_qc_map)
        out: dict[int, dict] = {}
        for chapter in chapters:
            cid = int(chapter.get("id") or 0)
            if cid <= 0:
                continue
            out[cid] = self.merge_qc(
                chapter.get("qc_fast"),
                chapter_qc_map.get(cid, {}),
                project_patch_map.get(cid, {}),
            )
        self._log(f"[QC] incremental checked stale={len(stale)} total={len(out)}")
        return out

    def run_for_project(self, chapters: list[dict]) -> dict[int, dict]:
        # Запускает полный builder QC по всем главам проекта и возвращает результат по ID.
        chapter_qc_map: dict[int, dict] = {}
        for ch in chapters:
            cid = int(ch.get("id") or 0)
            if cid <= 0:
                continue
            chapter_qc_map[cid] = self.run_chapter_checks(ch)

        # run_project_checks внутри тоже итерирует chapters один раз —
        # это неустранимо без рефакторинга в shared prepared-структуру,
        # но хотя бы больше нет дублирования sha1 между двумя методами.
        project_patch_map = self.run_project_checks(
            chapters,
            chapter_qc_map=chapter_qc_map,
        )

        out: dict[int, dict] = {}
        for ch in chapters:
            cid = int(ch.get("id") or 0)
            if cid <= 0:
                continue

            merged = self.merge_qc(
                ch.get("qc_fast"),
                chapter_qc_map.get(cid, {}),
                project_patch_map.get(cid, {}),
            )
            out[cid] = merged

        self._log(f"[QC] checked chapters: {len(out)}")
        return out

