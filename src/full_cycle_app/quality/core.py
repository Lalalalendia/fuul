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

class CoreQcServiceMixin:
    def __init__(self, *, log_fn: Callable[[str], None] | None = None):
        # Инициализирует QC-сервис с необязательным диагностическим логгером.
        self.log_fn = log_fn

    def _log(self, msg: str) -> None:
        # Передаёт диагностическое сообщение во внешний логгер без влияния на QC.
        if callable(self.log_fn):
            try:
                self.log_fn(str(msg))
            except Exception:
                pass

    def _body_sig(self, text: str) -> str:
        # Возвращает сигнатуру текста главы для поиска дубликатов.
        return _sha1_text(text)

    def _title_sig(self, text: str) -> str:
        # Возвращает сигнатуру заголовка для поиска дубликатов.
        return _sha1_text(text)

    def _make_issue(self, *, key: str, hit: str = "", pos: int | None = None, extra: dict | None = None) -> dict:
        # Формирует единый словарь одной QC-проблемы.
        item = {"key": key}
        if hit: item["hit"] = hit
        if isinstance(pos, int): item["pos"] = pos
        if isinstance(extra, dict) and extra: item.update(extra)
        return item

    def _severity_from(self, issues: list[dict], flags: list[str]) -> str:
        # Определяет итоговую серьёзность QC по проблемам и флагам.
        critical_keys = {"empty_body", "too_short", "duplicate_body", "llm_meta_leak", "cn"}
        if any(i.get("key") in critical_keys for i in issues) or any(f in critical_keys for f in flags):
            return "error"
        if issues or flags:
            return "warn"
        return "ok"

    def run_numbering_fast(self, chapters: list[dict]) -> dict[int, dict]:
        # Проверяет дубли, пропуски и обратные скачки нумерации глав.
        result: dict[int, dict] = {}

        def _bucket(cid: int) -> dict:
            # Возвращает накопительный QC-контейнер для выбранной главы.
            return result.setdefault(cid, {"flags": [], "issues": [], "metrics": {}})

        def _add(cid: int, key: str, hit: str):
            # Добавляет структурный QC-флаг и проблему выбранной главе.
            b = _bucket(cid)
            b["flags"].append(key)
            b["issues"].append(self._make_issue(key=key, hit=hit))

        nums: list[int] = []
        ids: list[int] = []

        for ch in chapters:
            cid = int(ch.get("id") or 0)
            n = int(ch.get("chapter_no") or 0)
            if cid > 0 and n > 0:
                nums.append(n)
                ids.append(cid)

        if not nums:
            return result

        seen = {}
        for i, n in enumerate(nums):
            cid = ids[i]
            if n in seen:
                _add(cid, "duplicate_num", f"Дубликат номера: {n}")
            else:
                seen[n] = cid

        for i in range(1, len(nums)):
            prev_n = nums[i - 1]
            cur_n = nums[i]
            cid = ids[i]
            if cur_n < prev_n:
                _add(cid, "jump_back", f"{prev_n} → {cur_n}")
            elif cur_n > prev_n + 1:
                _add(cid, "gap", f"{prev_n} → {cur_n}")

        return result

    def _check_base_length(self, body_stripped: str) -> tuple[list[str], list[dict]]:
        # Проверяет пустой и слишком короткий текст главы.
        flags, issues = [], []
        if not body_stripped:
            issues.append(self._make_issue(key="empty_body", hit="Пустой текст главы", pos=0))
            flags.append("empty_body")
        elif len(body_stripped) < 150:
            issues.append(self._make_issue(key="too_short", hit=f"Слишком короткая глава: {len(body_stripped)}", pos=0, extra={"length": len(body_stripped)}))
            flags.append("too_short")
        return flags, issues

    def _check_languages(self, body_stripped: str) -> tuple[list[str], list[dict]]:
        # Ищет остаточный китайский и длинные английские фрагменты.
        flags, issues = [], []
        m_cn = _RE_HAN.search(body_stripped)
        if m_cn:
            flags.append("cn")
            issues.append(self._make_issue(key="cn", hit="Найден китайский текст", pos=m_cn.start()))
        m_en = _RE_EN.search(body_stripped)
        if m_en:
            flags.append("en")
            issues.append(self._make_issue(key="en", hit="Найден английский текст", pos=m_en.start()))
        return flags, issues

    def _check_author_notes_and_spam(self, body: str) -> tuple[list[str], list[dict]]:
        # Ищет авторские примечания, донаты и другой служебный спам по краям главы.
        flags: list[str] = []
        issues: list[dict] = []

        raw_lines = body.replace("\r\n", "\n").replace("\r", "\n").splitlines(True)
        nonempty_idx = [i for i, ln in enumerate(raw_lines) if ln.strip()]
        if not nonempty_idx:
            return flags, issues

        n = len(nonempty_idx)
        edge_take = min(80, max(10, int(round(n * 0.20))))
        if edge_take * 2 < n:
            target_indices = sorted(set(nonempty_idx[:edge_take] + nonempty_idx[-edge_take:]))
        else:
            target_indices = nonempty_idx

        line_starts: list[int] = []
        pos = 0
        for ln in raw_lines:
            line_starts.append(pos)
            pos += len(ln)

        found = 0
        for i in target_indices:
            line = raw_lines[i].strip()
            if not line or len(line) >= 500:
                continue

            if _RE_AUTHOR_NOTES_MARKER.search(line) or _RE_SPAM_SEARCH.search(line):
                issues.append(
                    self._make_issue(
                        key="author_note",
                        hit=line[:200],
                        pos=line_starts[i],
                    )
                )
                flags.append("ps")
                found += 1
                if found >= 5:
                    break

        return _uniq_str_list(flags), issues

    def _check_site_garbage(self, body: str) -> tuple[list[str], list[dict], dict]:
        # Повторяет reimport QC по краям главы: навигация, соцсети, донаты, кредиты и технический мусор.
        text = str(body or "").replace("\r\n", "\n").replace("\r", "\n")
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        if not lines:
            return [], [], {}
        sample = lines if len(lines) <= 70 else lines[:30] + lines[-40:]
        hits = [line[:100] for line in sample if len(line) <= 250 and _RE_SITE_GARBAGE.search(line)][:10]
        if not hits:
            return [], [], {"site_garbage_sample_size": len(sample)}
        issues = [self._make_issue(key="site_garbage", hit=hit) for hit in hits]
        return ["site_garbage"], issues, {"site_garbage_count": len(hits), "site_garbage_sample_size": len(sample)}

    def _check_recap_insert(self, body: str, *, min_para_len: int = 280) -> tuple[list[str], list[dict], dict]:
        # Повторяет reimport detector рекламных recap/анонс-вставок без изменения текста главы.
        text = str(body or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00A0", " ")
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n+", text) if part.strip()]
        best: tuple[int, int | None, str] | None = None
        best_score = 0
        for index, paragraph in enumerate(paragraphs):
            score = 2 if _RE_RECAP_ANCHOR.search(paragraph) else 0
            if _RE_CTA_QUESTION.search(paragraph):
                score += 3
            match = _RE_IN_CHAPTER_N.search(paragraph)
            chapter_ref = int(match.group(1)) if match else None
            if chapter_ref is not None:
                score += 2
            if len(paragraph) >= int(min_para_len):
                score += 1
            if score > best_score:
                best_score = score
                best = (index, chapter_ref, paragraph)
        if best is None or best_score < 4:
            return [], [], {}
        index, chapter_ref, paragraph = best
        excerpt = re.sub(r"\s+", " ", paragraph)[:240].strip()
        issue = self._make_issue(
            key="recap_insert",
            hit=excerpt,
            extra={"score": best_score, "para_idx": index, "chapter_ref": chapter_ref},
        )
        return ["recap_insert"], [issue], {"recap_score": best_score, "recap_para_idx": index}

    def _check_broken_structure(self, body: str) -> tuple[list[str], list[dict], dict]:
        # Повторяет reimport structural QC для склеенных абзацев и подозрительного множества коротких строк.
        raw = str(body or "")
        unified = raw.replace("\r\n", "\n").replace("\r", "\n")
        paragraphs = re.split(r"\n\s*\n", unified)
        normalized = [re.sub(r"[ \t\u00A0]+", " ", part).strip() for part in paragraphs]
        max_para_len = max((len(part) for part in normalized), default=0)
        max_para_newlines = 0
        for raw_part, clean_part in zip(paragraphs, normalized):
            if len(clean_part) == max_para_len:
                max_para_newlines = raw_part.count("\n")
                break
        lines = [line.strip() for line in re.split(r"\r\n|\r|\n", raw) if line.strip()]
        short_lines = sum(1 for line in lines if len(re.sub(r"[ \t\u00A0]+", " ", line).strip()) <= 25)
        short_share = short_lines / max(1, len(lines))
        flags: list[str] = []
        issues: list[dict] = []
        if max_para_len >= 12000 and max_para_newlines <= 5:
            flags.append("too_long_paragraph")
            issues.append(self._make_issue(key="too_long_paragraph", hit=f"Плоский абзац: {max_para_len} символов"))
        if len(lines) >= 12 and short_share >= 0.55:
            flags.append("too_many_short_lines")
            issues.append(self._make_issue(key="too_many_short_lines", hit=f"Коротких строк: {short_lines}/{len(lines)}"))
        metrics = {
            "max_para_len": max_para_len,
            "max_para_newlines": max_para_newlines,
            "paras_total": sum(1 for part in normalized if part),
            "lines_total": len(lines),
            "short_lines": short_lines,
            "short_lines_share": short_share,
        }
        return flags, issues, metrics

