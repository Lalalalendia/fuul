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

class TerminologyQcServiceMixin:
    def run_project_checks(
        self,
        chapters: list[dict],
        *,
        chapter_qc_map: dict[int, dict] | None = None,
    ) -> dict[int, dict]:
        # Запускает межглавные проверки длины, структуры и дубликатов по проекту.
        result: dict[int, dict] = {}
        prepared: list[dict] = []
        chapter_qc_map = chapter_qc_map or {}

        for idx, ch in enumerate(chapters):
            chapter_id = int(ch.get("id") or 0)
            if chapter_id <= 0:
                continue

            title = str(ch.get("title") or "")
            body = str(ch.get("body") or "")
            chapter_no = int(ch.get("chapter_no") or 0)
            chapter_qc = chapter_qc_map.get(chapter_id) or {}
            length = int(chapter_qc.get("len") or len(body))

            prepared.append(
                {
                    "idx": idx,
                    "id": chapter_id,
                    "chapter_no": chapter_no,
                    "title": title,
                    "body": body,
                    "len": length,
                    "body_sig": str(chapter_qc.get("body_sig") or self._body_sig(body)),
                    "title_sig": str(chapter_qc.get("title_sig") or self._title_sig(title)),
                }
            )

        def _bucket(cid: int) -> dict:
            # Возвращает накопительный QC-контейнер для выбранной главы.
            return result.setdefault(cid, {"flags": [], "issues": [], "metrics": {}})

        def _add_issue(cid: int, key: str, hit: str, *, pos=None, extra: dict | None = None) -> None:
            # Добавляет проектную QC-проблему выбранной главе.
            bucket = _bucket(cid)
            bucket["flags"].append(key)
            bucket["issues"].append(self._make_issue(key=key, hit=hit, pos=pos, extra=extra))

        lengths = [item["len"] for item in prepared if item["len"] > 0]

        if len(lengths) >= 6:
            lo_bound, hi_bound = _iqr_bounds(lengths, k=1.5)
            lo_bound_r = round(lo_bound, 2)
            hi_bound_r = round(hi_bound, 2)
            median_len = _median(lengths)

            if hi_bound > lo_bound and median_len > 0:
                for item in prepared:
                    item_len = item["len"]
                    if item_len <= 0:
                        continue
                    is_iqr_outlier = item_len < lo_bound or item_len > hi_bound
                    if not is_iqr_outlier:
                        continue
                    ratio_to_median = item_len / median_len
                    is_real_outlier = ratio_to_median < 0.35 or ratio_to_median > 2.8
                    if not is_real_outlier:
                        continue

                    chapter_id = item["id"]
                    metrics = _bucket(chapter_id)["metrics"]

                    _add_issue(
                        chapter_id,
                        "len_outlier",
                        f"Аномальная длина главы: {item_len} симв.",
                        extra={
                            "chapter_len": item_len,
                            "median_len": round(median_len, 2),
                            "ratio_to_median": round(ratio_to_median, 3),
                            "iqr_lo": lo_bound_r,
                            "iqr_hi": hi_bound_r,
                        },
                    )

                    metrics["chapter_len"] = item_len
                    metrics["median_len"] = round(median_len, 2)
                    metrics["ratio_to_median"] = round(ratio_to_median, 3)
                    metrics["iqr_lo"] = lo_bound_r
                    metrics["iqr_hi"] = hi_bound_r

        numbering_patch = self.run_numbering_fast(chapters)
        for cid, patch in numbering_patch.items():
            bucket = _bucket(cid)
            bucket["flags"].extend(patch.get("flags") or [])
            bucket["issues"].extend(patch.get("issues") or [])
            bucket["metrics"].update(patch.get("metrics") or {})

        title_groups: dict[str, list[int]] = defaultdict(list)
        for item in prepared:
            if item["title_sig"]:
                title_groups[item["title_sig"]].append(item["id"])

        for ids in title_groups.values():
            if len(ids) > 1:
                for cid in ids:
                    _add_issue(cid, "duplicate_title", "Дублирующийся заголовок")

        body_groups: dict[str, list[int]] = defaultdict(list)
        for item in prepared:
            if item["body_sig"] and item["body"].strip():
                body_groups[item["body_sig"]].append(item["id"])

        for ids in body_groups.values():
            if len(ids) > 1:
                for cid in ids:
                    _add_issue(cid, "duplicate_body", "Дублирующийся текст")

        # N21 project-wide boilerplate detector. A line is counted at most once per chapter,
        # then becomes suspicious when it appears in >=30% of the book (minimum two chapters).
        # This catches copied navigation/ads/translator boilerplate that per-chapter rules cannot see.
        line_frequency: Counter = Counter()
        chapter_lines: dict[int, set[str]] = {}
        for item in prepared:
            local_lines: set[str] = set()
            for raw_line in str(item.get("body") or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
                normalized = _RE_WS.sub(" ", raw_line.replace("\xa0", " ")).strip().casefold()
                if 25 <= len(normalized) <= 220:
                    local_lines.add(normalized)
            chapter_lines[int(item["id"])] = local_lines
            line_frequency.update(local_lines)

        total_chapters = len(prepared)
        if total_chapters > 0 and line_frequency:
            threshold = max(2, int(round(total_chapters * 0.30)))
            boilerplate = [
                (line, count)
                for line, count in line_frequency.most_common(200)
                if count >= threshold
            ]
            hot_lines = {line for line, _count in boilerplate[:50]}
            if hot_lines:
                for item in prepared:
                    cid = int(item["id"])
                    hits = [line for line in chapter_lines.get(cid, set()) if line in hot_lines]
                    if not hits:
                        continue
                    hits.sort(key=lambda line: (-line_frequency[line], line))
                    primary = hits[0]
                    _add_issue(
                        cid,
                        "global_boilerplate",
                        primary,
                        extra={
                            "chapters": int(line_frequency[primary]),
                            "share": round(line_frequency[primary] / max(1, total_chapters), 4),
                            "threshold": threshold,
                            "hits": hits[:10],
                        },
                    )
                    metrics = _bucket(cid)["metrics"]
                    metrics["global_boilerplate_hits"] = hits[:10]
                    metrics["global_boilerplate_count"] = len(hits)

        for cid, bucket in result.items():
            bucket["flags"] = _uniq_str_list(bucket.get("flags", []))

        return result

    def run_structure_checks(self, chapters: list[dict]) -> dict[int, dict]:
        with performance_profiler.span(
            "qc",
            "structure_checks",
            units=len(chapters or []),
        ):
            return self._run_structure_checks_impl(chapters)

    def _run_structure_checks_impl(self, chapters: list[dict]) -> dict[int, dict]:
        # Запускает быстрые структурные проверки без загрузки тел всех глав.
        """Run structure-only checks without loading chapter bodies.

        This is used by the editor while typing. Numbering and duplicate-title
        checks depend only on chapter metadata, so body-level QC and duplicate
        body detection can wait for an explicit project QC run.
        """
        result: dict[int, dict] = {}

        def bucket(cid: int) -> dict:
            # Выполняет внутренний QC-шаг bucket.
            return result.setdefault(cid, {"flags": [], "issues": [], "metrics": {}})

        def add(cid: int, patch: dict) -> None:
            # Выполняет внутренний QC-шаг add.
            target = bucket(cid)
            target["flags"].extend(patch.get("flags") or [])
            target["issues"].extend(patch.get("issues") or [])
            target["metrics"].update(patch.get("metrics") or {})

        for cid, patch in self.run_numbering_fast(chapters).items():
            add(cid, patch)

        title_groups: dict[str, list[int]] = defaultdict(list)
        for chapter in chapters:
            cid = int(chapter.get("id") or 0)
            if cid <= 0:
                continue
            title_sig = self._title_sig(str(chapter.get("title") or ""))
            if title_sig:
                title_groups[title_sig].append(cid)

        for ids in title_groups.values():
            if len(ids) <= 1:
                continue
            for cid in ids:
                bucket(cid)["flags"].append("duplicate_title")
                bucket(cid)["issues"].append(
                    self._make_issue(
                        key="duplicate_title",
                        hit="Р”СѓР±Р»РёСЂСѓСЋС‰РёР№СЃСЏ Р·Р°РіРѕР»РѕРІРѕРє",
                    )
                )

        for patch in result.values():
            patch["flags"] = _uniq_str_list(patch.get("flags") or [])

        return result

