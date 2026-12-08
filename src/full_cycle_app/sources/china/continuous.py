from __future__ import annotations

import re
import time
from html import unescape
from urllib.parse import urlsplit

from full_cycle_app.sources.parsers.browser import (
    page_has_nonempty_content,
    wait_for_cf_or_content_playwright,
)
from full_cycle_app.sources.parsers.chapter_pipeline import (
    build_chapter_execution_plan,
    extract_chapter_page,
    final_chapter_validation,
    next_chapter_page_url,
    wait_for_chapter_browser_readiness,
)
from full_cycle_app.sources.parsers.text_policy import is_short_chapter_text


def parse_china_text_continuous(
    entries: list[dict],
    selectors,
    external_session,
    stop_flag,
    log_fn=print,
    progress_fn=None,
) -> dict:
    result = {
        "title": "",
        "pages": [],
        "text": "",
        "text_len": 0,
        "error_count": 0,
    }

    if not entries:
        return result

    # The per-site runtime is authoritative for chapter selectors and behavior.
    # ``selectors`` stays only as a fallback for unknown/custom domains.
    if not selectors:
        log_fn("[CHINA_PARSE] ⚠️ Селекторы не переданы; site profile / body fallback будет выбран runtime")

    page = getattr(external_session, "page", None)
    if not page:
        log_fn("[CHINA_PARSE] ❌ В сессии нет объекта page")
        return result

    # ---------------------------------------------------------
    # НАСТРОЙКИ
    # ---------------------------------------------------------
    max_passes = 30
    first_delay = 0.8
    last_delay = 18.0
    between_pass_pause = 3.0

    if max_passes <= 1:
        pass_delays = [first_delay]
    else:
        step = (last_delay - first_delay) / (max_passes - 1)
        pass_delays = [round(first_delay + step * i, 1) for i in range(max_passes)]

    dynamic_step = 1.0
    dynamic_max = 12.0

    no_progress_limit = 3
    no_progress_streak = 0

    death_fail_streak_limit = 8

    # ---------------------------------------------------------
    # ХРАНИЛИЩА
    # ---------------------------------------------------------
    parts: list[dict | None] = [None] * len(entries)

    fail_streaks: list[int] = [0] * len(entries)
    total_attempts: list[int] = [0] * len(entries)
    success_counts: list[int] = [0] * len(entries)
    last_errors: list[str] = [""] * len(entries)

    dead_indices: set[int] = set()
    skipped_duplicate_indices: set[int] = set()

    short_warn_counts: list[int] = [0] * len(entries)

    pending = list(range(len(entries)))
    total_entries = len(entries)
    stopped_by_user = False

    def _normalize_chapter_text_for_duplicate_check(text: str) -> str:
        s = unescape(str(text or "")).lower()
        s = s.replace("\u3000", " ")
        s = re.sub(r"\s+", "", s)
        s = re.sub(r"[《》「」『』【】\[\]\(\)（）<>〈〉·•,.;:!?\"'“”‘’\-—_~`|/\\]+", "", s)
        return s.strip()

    def _normalize_chapter_title_for_duplicate_check(title: str) -> str:
        s = unescape(str(title or "")).lower()
        s = s.replace("\u3000", " ")
        s = re.sub(r"\s+", "", s)
        s = re.sub(r"[《》「」『』【】\[\]\(\)（）<>〈〉·•,.;:!?\"'“”‘’\-—_~`|/\\]+", "", s)
        return s.strip()

    def _is_done_idx(idx: int) -> bool:
        if idx in skipped_duplicate_indices:
            return True
        item = parts[idx]
        return isinstance(item, dict) and bool(item.get("block"))

    def _emit_progress():
        if not callable(progress_fn):
            return
        try:
            done = sum(1 for idx in range(len(parts)) if _is_done_idx(idx))
            pct = int(done * 100 / max(1, total_entries))
            progress_fn(max(0, min(100, pct)))
        except Exception:
            pass

    _emit_progress()

    def _mark_dead(idx: int, reason: str):
        if idx in dead_indices:
            return
        dead_indices.add(idx)
        title = str(entries[idx].get("chapter_title") or f"Глава {idx + 1}").strip()
        url = str(entries[idx].get("chapter_url") or "").strip()
        log_fn(
            f"[CHINA_PARSE] ☠️ Глава помечена как мёртвая | "
            f"idx={idx + 1} | title={title} | reason={reason} | url={url}"
        )

    def _get_previous_saved_part(idx: int) -> dict | None:
        for prev_idx in range(idx - 1, -1, -1):
            prev = parts[prev_idx]
            if isinstance(prev, dict) and prev.get("block"):
                return prev
        return None

    def _browser_url_key(value: str) -> tuple[str, str, str]:
        try:
            parts = urlsplit(str(value or "").strip())
        except Exception:
            return "", "", ""
        host = str(parts.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        path = str(parts.path or "/")
        if path != "/":
            path = path.rstrip("/")
        return host, path, str(parts.query or "")

    def _same_browser_target(current_url: str, target_url: str) -> bool:
        current_key = _browser_url_key(current_url)
        target_key = _browser_url_key(target_url)
        return bool(current_key[0] and current_key == target_key)

    def _same_browser_path_target(current_url: str, target_url: str) -> bool:
        current_key = _browser_url_key(current_url)
        target_key = _browser_url_key(target_url)
        return bool(
            current_key[0]
            and current_key[0] == target_key[0]
            and current_key[1] == target_key[1]
        )

    def _same_browser_host(current_url: str, target_url: str) -> bool:
        current_host = _browser_url_key(current_url)[0]
        target_host = _browser_url_key(target_url)[0]
        return bool(current_host and current_host == target_host)

    def _page_snapshot() -> tuple[str, str, str]:
        try:
            current_url = str(getattr(page, "url", "") or "").strip()
        except Exception:
            current_url = ""
        try:
            title = str(page.title() or "")
        except Exception:
            title = ""
        try:
            html_now = str(page.content() or "")
        except Exception:
            html_now = ""
        return current_url, title, html_now

    def _chapter_content_ready(page_url: str, plan) -> bool:
        current_url, page_title, html_now = _page_snapshot()
        effective_url = current_url or page_url
        if not html_now:
            return False
        # Verification classification is site-owned and runs before selector
        # readiness.  This prevents a Cloudflare wrapper named `.content` from
        # masquerading as novel text while preserving sites whose custom hook
        # can prove that real prose beats a benign CDN marker.
        if plan.site.looks_like_verification(
            html_now,
            page_title=page_title,
            page_url=effective_url,
        ):
            return False
        try:
            decision = plan.site.chapter_browser_readiness(
                page,
                page_url=effective_url,
                html_text=html_now,
                content_css=list(plan.selectors.content_css or []),
            )
            return bool(decision.ready)
        except Exception:
            return page_has_nonempty_content(page, list(plan.selectors.content_css or []))

    def _wait_verification_if_present(page_url: str, plan) -> None:
        # Content-first remains valid, but "content" is now the site's verified
        # chapter-readiness decision rather than any non-empty CSS container.
        if _chapter_content_ready(page_url, plan):
            return

        current_url, page_title, html_now = _page_snapshot()
        effective_url = current_url or page_url
        if not plan.site.looks_like_verification(
            html_now,
            page_title=page_title,
            page_url=effective_url,
        ):
            return

        policy = plan.site.chapter_verification_policy()
        if policy == "skip":
            # ChinaManager semantics: verification is a soft failure of this one
            # chapter, not a fatal failure of the book/chunk. The outer pass keeps
            # walking later chapters and retries this index on a later pass.
            log_fn(
                f"[CHINA_PARSE][{(plan.site.domain or 'SITE').upper()}][VERIFY] "
                f"confirmed with no chapter content; defer current chapter and continue | "
                f"url={effective_url}"
            )
            raise ValueError(f"blocked: verification_challenge | url={effective_url}")

        verify_timeout = plan.site.chapter_verification_timeout_sec()
        log_fn(
            f"[CHINA_PARSE][{(plan.site.domain or 'SITE').upper()}][VERIFY] "
            f"confirmed with no chapter content; waiting up to {verify_timeout}s | url={effective_url}"
        )
        cleared = wait_for_cf_or_content_playwright(
            page,
            log_fn,
            list(plan.selectors.content_css or []),
            timeout_sec=max(3, min(10, int(plan.browser_timeout_sec or 10))),
            poll_sec=0.5,
            abort_cb=stop_flag,
            verification_timeout_sec=verify_timeout,
            content_ready_cb=lambda: _chapter_content_ready(page_url, plan),
        )
        if not cleared:
            # A blocked chapter is recoverable at book level. Do not let a RuntimeError
            # escape and kill the whole chunk; the pass machinery will defer/retry it.
            raise ValueError(
                f"blocked: verification_timeout after {verify_timeout}s | url={effective_url}"
            )

    def _load_browser_page(page_url: str, plan) -> str:
        current_url, page_title, html_now = _page_snapshot()

        # If Chrome is already on verification for the *same chapter* (the URL
        # often differs only by __cf_chl_rt_tk), handle that chapter without
        # restarting the challenge. For family profiles with policy=skip, a
        # challenge left by the previous chapter must not prevent navigating to
        # the next chapter.
        current_is_verification = bool(
            _same_browser_host(current_url, page_url)
            and plan.site.looks_like_verification(
                html_now,
                page_title=page_title,
                page_url=current_url or page_url,
            )
        )
        if current_is_verification and _same_browser_path_target(current_url, page_url):
            _wait_verification_if_present(page_url, plan)
            current_url, _page_title, _html_now = _page_snapshot()
        elif current_is_verification and plan.site.chapter_verification_policy() != "skip":
            _wait_verification_if_present(page_url, plan)
            current_url, _page_title, _html_now = _page_snapshot()
        elif current_is_verification:
            log_fn(
                f"[CHINA_PARSE][{(plan.site.domain or 'SITE').upper()}][VERIFY] "
                f"previous chapter is still on verification; navigate next target | url={page_url}"
            )

        if _same_browser_target(current_url, page_url):
            # External Chrome is launched with the first chapter URL.  Re-navigating
            # to exactly the same target can restart a WAF challenge and leave CDP
            # waiting even though the visible tab is already usable.
            log_fn(
                f"[CHINA_PARSE][{(plan.site.domain or 'SITE').upper()}] "
                f"reuse current chapter page | url={current_url}"
            )
            response = None
        else:
            log_fn(
                f"[CHINA_PARSE][{(plan.site.domain or 'SITE').upper()}] "
                f"navigate chapter | url={page_url}"
            )
            response = page.goto(
                page_url,
                timeout=max(1, int(plan.browser_timeout_sec)) * 1000,
                wait_until="commit",
            )
            log_fn(
                f"[CHINA_PARSE][{(plan.site.domain or 'SITE').upper()}] "
                f"navigation committed | url={page_url}"
            )

        if stop_flag():
            raise RuntimeError("STOP")

        _wait_verification_if_present(page_url, plan)

        current_url, _page_title, html_now = _page_snapshot()
        effective_url = current_url or page_url
        if plan.site.page_looks_missing(html_now, page_url=effective_url):
            raise ValueError(f"Страница главы недоступна | url={effective_url}")

        status = int(getattr(response, "status", 0) or 0) if response is not None else 0
        if status >= 400 and not plan.site.chapter_html_usable(
            html_now,
            page_url=effective_url,
            content_css=list(plan.selectors.content_css or []),
        ):
            if status == 403:
                raise ValueError(f"blocked: http_403 | url={effective_url}")
            raise ValueError(f"HTTP {status} при загрузке главы | url={effective_url}")

        ready = wait_for_chapter_browser_readiness(
            page,
            page_url=effective_url,
            plan=plan,
            timeout_sec=plan.browser_timeout_sec,
            stop_cb=stop_flag,
            log_fn=log_fn,
        )
        if not ready:
            raise ValueError("Страница главы не стала готовой")

        html_ready = str(page.content() or "")
        log_fn(
            f"[CHINA_PARSE][{(plan.site.domain or 'SITE').upper()}] "
            f"chapter page ready | url={effective_url}"
        )
        return html_ready

    def _collect_entry_text(url: str, title: str) -> tuple[str, str, int, object]:
        plan = build_chapter_execution_plan(url, selectors, requested_mode="external_chrome")
        max_chapter_pages = max(1, int(plan.selectors.max_pages or 1))
        current_url = url
        visited: set[str] = set()
        text_parts: list[str] = []
        last_url = url
        next_url = ""

        for page_no in range(1, max_chapter_pages + 1):
            if stop_flag():
                raise RuntimeError("STOP")
            if not current_url or current_url in visited:
                break
            visited.add(current_url)
            log_fn(
                f"[CHINA_PARSE][{(plan.site.domain or 'SITE').upper()}] часть {page_no}/{max_chapter_pages} | "
                f"title={title} | url={current_url}"
            )
            html = _load_browser_page(current_url, plan)
            parsed_page = extract_chapter_page(
                html,
                page_url=current_url,
                plan=plan,
                title_hint=title,
            )
            if parsed_page.text:
                text_parts.append(parsed_page.text)
            last_url = current_url

            if page_no >= max_chapter_pages:
                next_url = next_chapter_page_url(
                    html,
                    page_url=current_url,
                    plan=plan,
                    logical_url=url,
                    title_hint=title,
                    ui_log_fn=None,
                )
                break

            next_url = next_chapter_page_url(
                html,
                page_url=current_url,
                plan=plan,
                logical_url=url,
                title_hint=title,
                ui_log_fn=None,
            )
            if not next_url:
                break
            current_url = next_url

        if next_url and len(text_parts) >= max_chapter_pages:
            raise ValueError(
                f"{plan.site.domain or 'site'} pagination exceeds max_pages={max_chapter_pages}"
            )

        text = "\n\n".join(part for part in text_parts if part).strip()
        valid, warning = final_chapter_validation(
            text,
            title=title,
            page_url=last_url,
            plan=plan,
        )
        if not valid:
            raise ValueError("Пустой или невалидный текст главы")
        if warning:
            log_fn(f"[CHINA_PARSE] ⚠️ {warning} | title={title}")
        log_fn(
            f"[CHINA_PARSE][{(plan.site.domain or 'SITE').upper()}] логическая глава собрана | "
            f"parts={len(text_parts)} | title={title}"
        )
        return text, last_url, len(text_parts), plan

    def _parse_one(idx: int, entry: dict, *, pass_no: int, total_in_pass: int, pos_in_pass: int) -> dict:
        if stop_flag():
            raise RuntimeError("STOP")

        url = str(entry.get("chapter_url") or "").strip()
        title = str(entry.get("chapter_title") or f"Глава {idx + 1}").strip()

        if not url:
            raise ValueError("Пустой chapter_url")

        log_fn(
            f"[CHINA_PARSE] 📄 Проход {pass_no}/{max_passes} | "
            f"({pos_in_pass}/{total_in_pass}) | глава {idx + 1}/{len(entries)} | {title}"
        )

        text, last_url, logical_pages, plan = _collect_entry_text(url, title)

        if not text:
            raise ValueError("Пустой текст главы")

        if is_short_chapter_text(text, plan.selectors, default=200):
            short_warn_counts[idx] += 1
            log_fn(
                f"[CHINA_PARSE] ⚠️ Подозрительно короткая глава | "
                f"idx={idx + 1} | title={title} | len={len(text)}"
            )

        return {
            "title": title,
            "title_norm": _normalize_chapter_title_for_duplicate_check(title),
            "url": url,
            "last_url": last_url,
            "logical_pages": logical_pages,
            "text": text,
            "norm": _normalize_chapter_text_for_duplicate_check(text),
            "block": f"=== {title} ===\n\n{text}\n\n",
        }

    for pass_i in range(max_passes):
        if stop_flag():
            stopped_by_user = True
            log_fn("[CHINA_PARSE] 🛑 Сбор текста прерван пользователем.")
            pending = [idx for idx in pending if not _is_done_idx(idx)]
            break

        pending = [idx for idx in pending if idx not in dead_indices and not _is_done_idx(idx)]

        if not pending:
            log_fn("[CHINA_PARSE] ✅ Все доступные главы собраны.")
            break

        base_delay = pass_delays[min(pass_i, len(pass_delays) - 1)]
        dynamic = 0.0

        log_fn(
            f"[CHINA_PARSE] ===== НАЧАЛО ПРОХОДА {pass_i + 1}/{max_passes} ===== | "
            f"осталось активных глав: {len(pending)} | "
            f"базовая пауза: {base_delay:.1f} сек"
        )

        next_pending: list[int] = []
        success_now = 0
        fail_now = 0

        current_pending = pending[:]

        for pos, idx in enumerate(current_pending, start=1):
            if stop_flag():
                stopped_by_user = True
                log_fn("[CHINA_PARSE] 🛑 Сбор текста прерван пользователем.")
                pending = [j for j in current_pending[pos - 1:] if not _is_done_idx(j)]
                break

            if idx in dead_indices or _is_done_idx(idx):
                continue

            entry = entries[idx]
            title = str(entry.get("chapter_title") or f"Глава {idx + 1}").strip()
            total_attempts[idx] += 1

            try:
                parsed = _parse_one(
                    idx,
                    entry,
                    pass_no=pass_i + 1,
                    total_in_pass=len(current_pending),
                    pos_in_pass=pos,
                )

                prev = _get_previous_saved_part(idx)
                prev_norm = str(prev.get("norm") or "") if prev else ""
                current_norm = str(parsed.get("norm") or "")

                if prev_norm and current_norm and current_norm == prev_norm:
                    parts[idx] = None
                    skipped_duplicate_indices.add(idx)

                    success_now += 1
                    success_counts[idx] += 1
                    fail_streaks[idx] = 0
                    last_errors[idx] = ""
                    _emit_progress()

                    # По твоему требованию: после пропуска дубля счетчик сбрасываем.
                    dynamic = 0.0

                    sleep_time = base_delay
                    log_fn(
                        f"[CHINA_PARSE] ⏭️ Дубль предыдущей главы, пропускаю | "
                        f"idx={idx + 1} | title={title} | следующая пауза={sleep_time:.1f} сек"
                    )
                    time.sleep(sleep_time)
                    continue

                parts[idx] = parsed

                success_now += 1
                success_counts[idx] += 1
                fail_streaks[idx] = 0
                last_errors[idx] = ""
                _emit_progress()

                dynamic = max(0.0, dynamic - dynamic_step)

                sleep_time = base_delay + dynamic
                log_fn(
                    f"[CHINA_PARSE] ✅ Успех | title={title} | "
                    f"следующая пауза={sleep_time:.1f} сек"
                )
                time.sleep(sleep_time)

            except RuntimeError as e:
                if str(e) == "STOP":
                    stopped_by_user = True
                    log_fn("[CHINA_PARSE] 🛑 Парсинг остановлен пользователем.")
                    pending = [j for j in current_pending[pos - 1:] if not _is_done_idx(j)]
                    break
                raise

            except Exception as e:
                fail_now += 1
                fail_streaks[idx] += 1
                last_errors[idx] = str(e)

                dynamic = min(dynamic_max, dynamic + dynamic_step)
                sleep_time = base_delay + dynamic

                log_fn(
                    f"[CHINA_PARSE] ❌ Не удалось собрать | "
                    f"idx={idx + 1} | title={title} | "
                    f"fail_streak={fail_streaks[idx]} | "
                    f"attempts={total_attempts[idx]} | "
                    f"err={e} | next_sleep={sleep_time:.1f}"
                )

                if success_counts[idx] == 0 and fail_streaks[idx] >= death_fail_streak_limit:
                    _mark_dead(
                        idx,
                        f"{fail_streaks[idx]} подряд неудач | last_error={last_errors[idx]}"
                    )
                else:
                    next_pending.append(idx)

                time.sleep(sleep_time)

        if stop_flag():
            stopped_by_user = True
            pending = [idx for idx in pending if not _is_done_idx(idx)]
            break

        if success_now == 0:
            no_progress_streak += 1
            log_fn(
                f"[CHINA_PARSE] ⚠️ Нет прогресса на проходе {pass_i + 1} "
                f"({no_progress_streak}/{no_progress_limit})"
            )
        else:
            no_progress_streak = 0

        log_fn(
            f"[CHINA_PARSE] ===== КОНЕЦ ПРОХОДА {pass_i + 1}/{max_passes} ===== | "
            f"успешно={success_now} | ошибок={fail_now} | "
            f"останется на следующий проход={len(next_pending)} | "
            f"мёртвых={len(dead_indices)} | "
            f"дублей_пропущено={len(skipped_duplicate_indices)}"
        )

        pending = next_pending

        if not pending:
            log_fn("[CHINA_PARSE] ✅ После прохода больше нечего добирать.")
            break

        if no_progress_streak >= no_progress_limit:
            log_fn("[CHINA_PARSE] ❌ Досрочный стоп: 3 прохода подряд без прогресса.")
            break

        time.sleep(between_pass_pause)

    # ---------------------------------------------------------
    # ФИНАЛИЗАЦИЯ
    # ---------------------------------------------------------
    final_failed_indices: list[int] = []

    if not stopped_by_user:
        for idx in pending:
            if idx not in final_failed_indices and not _is_done_idx(idx):
                final_failed_indices.append(idx)

        for idx in dead_indices:
            if idx not in final_failed_indices and not _is_done_idx(idx):
                final_failed_indices.append(idx)

    final_failed_indices = sorted(set(final_failed_indices))

    for idx in final_failed_indices:
        title = str(entries[idx].get("chapter_title") or f"Глава {idx + 1}").strip()
        reason = last_errors[idx] or "неизвестная ошибка"
        parts[idx] = {
            "title": title,
            "title_norm": _normalize_chapter_title_for_duplicate_check(title),
            "url": str(entries[idx].get("chapter_url") or "").strip(),
            "text": f"[ОШИБКА СКАЧИВАНИЯ: {reason}]",
            "norm": "",
            "block": f"=== {title} ===\n\n[ОШИБКА СКАЧИВАНИЯ: {reason}]\n\n",
            "is_error": True,
        }

    _emit_progress()
    if callable(progress_fn):
        try:
            progress_fn(100)
        except Exception:
            pass

    # Финальная чистка соседних дублей:
    # если подряд идут главы с одинаковым названием и одинаковым текстом,
    # оставляем только первую.
    cleaned_parts: list[dict] = []
    removed_adjacent_duplicates = 0

    for item in parts:
        if not isinstance(item, dict) or not item.get("block"):
            continue

        # Ошибочные заглушки не выкидываем как дубли текста.
        if item.get("is_error"):
            cleaned_parts.append(item)
            continue

        if cleaned_parts:
            prev = cleaned_parts[-1]

            if not prev.get("is_error"):
                same_title = str(prev.get("title_norm") or "") == str(item.get("title_norm") or "")
                same_text = str(prev.get("norm") or "") == str(item.get("norm") or "")

                if same_title and same_text:
                    removed_adjacent_duplicates += 1
                    log_fn(
                        f"[CHINA_PARSE] 🧹 Финальный дубль соседней главы удалён | "
                        f"title={item.get('title')!r} | url={item.get('url') or ''}"
                    )
                    continue

        cleaned_parts.append(item)

    if removed_adjacent_duplicates:
        log_fn(
            f"[CHINA_PARSE] 🧹 Финальная чистка дублей: удалено={removed_adjacent_duplicates}"
        )

    ready_parts = [
        str(x.get("block") or "")
        for x in cleaned_parts
        if isinstance(x, dict) and x.get("block")
    ]
    successful_part_count = sum(
        1
        for x in cleaned_parts
        if isinstance(x, dict) and x.get("block") and not x.get("is_error")
    )

    result["text"] = "".join(ready_parts)
    result["pages"] = ready_parts
    result["text_len"] = len(result["text"])
    result["error_count"] = len(final_failed_indices)
    result["success_count"] = successful_part_count
    result["stopped"] = stopped_by_user
    result["skipped_duplicate_count"] = len(skipped_duplicate_indices)
    result["removed_adjacent_duplicate_count"] = removed_adjacent_duplicates

    # ---------------------------------------------------------
    # АВТОРЕПОРТ
    # ---------------------------------------------------------
    if dead_indices:
        log_fn("[CHINA_PARSE] ===== АВТОРЕПОРТ ПО МЁРТВЫМ ГЛАВАМ =====")
        for idx in sorted(dead_indices):
            title = str(entries[idx].get("chapter_title") or f"Глава {idx + 1}").strip()
            url = str(entries[idx].get("chapter_url") or "").strip()
            log_fn(
                f"[CHINA_PARSE][DEAD] idx={idx + 1} | "
                f"title={title} | "
                f"attempts={total_attempts[idx]} | "
                f"fail_streak={fail_streaks[idx]} | "
                f"last_error={last_errors[idx]} | "
                f"url={url}"
            )
        log_fn("[CHINA_PARSE] ===== КОНЕЦ АВТОРЕПОРТА =====")

    short_warn_total = sum(1 for x in short_warn_counts if x > 0)
    if short_warn_total:
        log_fn("[CHINA_PARSE] ===== КОРОТКИЕ ПОДОЗРИТЕЛЬНЫЕ ГЛАВЫ =====")
        for idx, cnt in enumerate(short_warn_counts):
            if cnt <= 0:
                continue
            title = str(entries[idx].get("chapter_title") or f"Глава {idx + 1}").strip()
            url = str(entries[idx].get("chapter_url") or "").strip()
            log_fn(
                f"[CHINA_PARSE][SHORT] idx={idx + 1} | "
                f"title={title} | warns={cnt} | url={url}"
            )
        log_fn("[CHINA_PARSE] ===== КОНЕЦ СПИСКА КОРОТКИХ ГЛАВ =====")

    log_fn(
        f"[CHINA_PARSE] ✅ Итог: успешно={successful_part_count}/{len(entries)} | "
        f"строк_результата={len(ready_parts)} | ошибок={len(final_failed_indices)} | "
        f"мёртвых={len(dead_indices)} | "
        f"дублей_пропущено={len(skipped_duplicate_indices)} | "
        f"финальных_дублей_удалено={removed_adjacent_duplicates} | "
        f"text_len={result['text_len']}"
    )

    return result
