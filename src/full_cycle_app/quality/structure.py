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

class StructureQcServiceMixin:
    def _check_reimport_title_shape(self, title: str, body: str) -> tuple[list[str], list[dict]]:
        # Повторяет reimport проверки split-маркера и сверяет словесные/цифровые номера заголовка с началом тела.
        clean_title = str(title or "").strip().lstrip("#").strip()
        flags: list[str] = []
        issues: list[dict] = []
        if TITLE_SPLIT_MARK in clean_title:
            clean_title = re.sub(r"\s{2,}", " ", clean_title.replace(TITLE_SPLIT_MARK, " ")).strip()
            flags.append("title_split")
            issues.append(self._make_issue(key="title_split", hit="Заголовок содержит служебный split-маркер"))
        title_num = extract_chapter_number_smart(clean_title)
        if title_num is None:
            return flags, issues
        nonempty = [line.strip() for line in str(body or "").splitlines() if line.strip()]
        first_lines = "\n".join(nonempty[:5]).replace("\u00A0", " ").strip()
        first_lines = re.sub(r"[ \t]+", " ", first_lines)
        body_head_num = None
        for line in nonempty[:12]:
            candidate_num = extract_chapter_number_smart(line)
            if candidate_num is not None:
                body_head_num = candidate_num
                break
        if body_head_num == title_num and nonempty and extract_chapter_number_smart(nonempty[0]) == title_num:
            flags.append("dup_header_in_body")
            issues.append(self._make_issue(key="dup_header_in_body", hit=f"Номер главы {title_num} повторён в начале тела"))
        if body_head_num is not None and body_head_num != title_num:
            flags.append("title_num_mismatch")
            issues.append(self._make_issue(
                key="title_num_mismatch",
                hit=f"Заголовок={title_num}, начало тела={body_head_num}",
            ))
        return flags, issues

    def _check_bad_markers(self, body: str) -> tuple[list[str], list[dict]]:
        # Ищет служебные маркеры, которые не должны попасть в готовую главу.
        flags: list[str] = []
        issues: list[dict] = []

        for rx in _RE_BAD_MARKERS:
            m = rx.search(body)
            if not m:
                continue
            issues.append(
                self._make_issue(
                    key="bad_marker",
                    hit=m.group(0)[:200],
                    pos=m.start(),
                )
            )
            flags.append("bad_marker")

        return _uniq_str_list(flags), issues

    def _check_leftovers(
        self,
        body: str,
        *,
        html_thr: int = 2,
        ent_thr: int = 2,
        md_thr: int = 2,
        mark_thr: int = 1,
    ) -> tuple[list[str], list[dict], dict]:
        # Ищет остатки HTML, entities, Markdown и внутренних маркеров.
        flags: list[str] = []
        issues: list[dict] = []
        metrics: dict = {}

        b = body or ""
        if not b:
            return flags, issues, metrics

        html_hits = _RE_HTML_TAG.findall(b)
        if len(html_hits) >= html_thr:
            flags.append("html_leftovers")
            issues.append(self._make_issue(key="html_leftovers", hit=str(html_hits[0])[:200]))
            metrics["html_tag_count"] = len(html_hits)

        ent_hits = _RE_ENTITY.findall(b)
        if len(ent_hits) >= ent_thr:
            flags.append("html_entity")
            issues.append(self._make_issue(key="html_entity", hit=str(ent_hits[0])[:200]))
            metrics["html_entity_count"] = len(ent_hits)

        md_hits = _RE_MD.findall(b)
        if len(md_hits) >= md_thr:
            flags.append("md_leftovers")
            issues.append(self._make_issue(key="md_leftovers", hit=str(md_hits[0])[:200]))
            metrics["md_marker_count"] = len(md_hits)

        mark_hits = _RE_MARK.findall(b)
        if len(mark_hits) >= mark_thr:
            flags.append("internal_mark")
            issues.append(self._make_issue(key="internal_mark", hit=str(mark_hits[0])[:200]))
            metrics["internal_mark_count"] = len(mark_hits)

        return _uniq_str_list(flags), issues, metrics

    def _check_llm_meta_leaks(self, body: str) -> tuple[list[str], list[dict]]:
        # Ищет мета-текст и отказы LLM, случайно попавшие в перевод.
        flags: list[str] = []
        issues: list[dict] = []
        paragraphs = re.split(r"\n\s*\n", body or "")
        for p in paragraphs:
            match = _RE_LLM_META.search(p)
            if match:
                flags.append("llm_meta_leak")
                first_pos = body.find(p[:50])
                if first_pos >= 0:
                    first_pos += match.start()
                else:
                    first_pos = None
                clean_hit = re.sub(r"\s+", " ", p).strip()[:200]
                issues.append(self._make_issue(key="llm_meta_leak", hit=clean_hit, pos=first_pos))
                break
        return flags, issues

    def _check_overcompress(
        self,
        body_stripped: str,
        *,
        min_len: int = 1800,
    ) -> tuple[list[str], list[dict], dict]:
        # Проверяет подозрительное сжатие длинного текста по плотности знаков конца предложений.
        flags: list[str] = []
        issues: list[dict] = []
        metrics: dict = {}

        b = body_stripped or ""
        if not b or len(b) < min_len:
            return flags, issues, metrics

        marks = re.findall(r"[.!?…\u3002\uff01\uff1f]", b)
        sent_marks = len(marks)
        text_len = max(1, len(b))
        ratio = sent_marks / text_len
        threshold = 1 / 300

        if sent_marks <= 6 or ratio < threshold:
            flags.append("overcompress")
            issues.append(
                self._make_issue(
                    key="overcompress",
                    hit=f"len={text_len}, marks={sent_marks}",
                    pos=None,
                )
            )
            metrics["sent_marks"] = sent_marks
            metrics["mark_per_char"] = round(ratio, 6)
            metrics["overcompress_threshold"] = round(threshold, 6)

        return flags, issues, metrics

    def _check_intra_boilerplate(self, body: str) -> tuple[list[str], list[dict], dict]:
        # Ищет многократно повторяющиеся строки внутри одной главы.
        flags, issues, metrics = [], [], {}
        t = body.replace("\r\n", "\n").replace("\r", "\n")
        raw_lines = t.split("\n")

        cleaned_lines: list[str] = []
        append_cleaned = cleaned_lines.append
        for line in raw_lines:
            stripped = line.strip()
            if len(stripped) < 12:
                continue
            if sum(ch.isalnum() for ch in stripped) <= (len(stripped) // 10):
                continue
            append_cleaned(_RE_WS.sub(" ", stripped))

        if cleaned_lines:
            freq = Counter(cleaned_lines)
            threshold = max(3, int(round(len(cleaned_lines) * 0.01)))
            common = [(ln, cnt) for ln, cnt in freq.most_common(10) if cnt >= threshold]

            if common:
                top_line, top_cnt = common[0]
                total_hits = sum(cnt for _, cnt in common)
                flags.append("boilerplate_intra")
                issues.append(self._make_issue(key="boilerplate_intra", hit=f"Повторы строк в главе: top='{top_line[:140]}' (x{top_cnt})", pos=None))
                metrics["intra_bp_lines"] = len(common)
                metrics["intra_bp_total_repeats"] = total_hits
                metrics["intra_bp_top_count"] = top_cnt

        return flags, issues, metrics

    def _check_title_num_mismatch(self, title: str, chapter_no: int) -> tuple[list[str], list[dict]]:
        # Сверяет фактический номер главы со smart-number из «Глава 14» и «Глава четырнадцатая».
        flags, issues = [], []
        found_num = extract_chapter_number_smart(title)
        if found_num is not None and chapter_no > 0 and found_num != chapter_no:
            flags.append("title_num_mismatch")
            issues.append(self._make_issue(
                key="title_num_mismatch",
                hit=f"Заголовок={found_num}, chapter_no={chapter_no}",
                pos=None,
                extra={"title_num": found_num, "chapter_no": chapter_no}
            ))
        return flags, issues

    def run_chapter_checks(self, chapter: dict) -> dict:
        body = str(chapter.get("body") or "")
        with performance_profiler.span(
            "qc",
            "chapter_checks",
            units=len(body),
            details={"chapter_no": int(chapter.get("chapter_no") or 0)},
        ):
            return self._run_chapter_checks_impl(chapter)

    def _run_chapter_checks_impl(self, chapter: dict) -> dict:
        # Запускает полный набор локальных QC-проверок одной главы.
        title = str(chapter.get("title") or "")
        body = str(chapter.get("body") or "")
        chapter_no = int(chapter.get("chapter_no") or 0)
        body_stripped = body.strip()

        all_issues: list[dict] = []
        all_flags: list[str] = []
        all_metrics: dict = {
            "body_len": len(body),
            "line_count": body.count("\n") + 1 if body else 0,
            "chapter_no": chapter_no,
        }

        checks = [
            self._check_base_length(body_stripped),
            self._check_languages(body_stripped),
            self._check_author_notes_and_spam(body),
            self._check_site_garbage(body),
            self._check_recap_insert(body),
            self._check_broken_structure(body),
            self._check_reimport_title_shape(title, body),
            self._check_bad_markers(body),
            self._check_leftovers(body),
            self._check_llm_meta_leaks(body),
            self._check_overcompress(body_stripped),
            self._check_intra_boilerplate(body),
            self._check_title_num_mismatch(title, chapter_no),
        ]

        for result in checks:
            flags_part = result[0]
            issues_part = result[1]
            metrics_part = result[2] if len(result) >= 3 else {}

            all_flags.extend(flags_part)
            all_issues.extend(issues_part)
            all_metrics.update(metrics_part)

        all_flags = _uniq_str_list(all_flags)
        severity = self._severity_from(all_issues, all_flags)

        return {
            "flags": all_flags,
            "issues": all_issues,
            "metrics": all_metrics,
            "severity": severity,
            "len": len(body),
            "body_sig": self._body_sig(body),
            "title_sig": self._title_sig(title),
        }

