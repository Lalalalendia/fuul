from __future__ import annotations

# This function is intentionally copied from the proven ChinaManager parser.
# Do not optimize its navigation/retry/delay mechanics without an explicit migration.

import time
from bs4 import BeautifulSoup

def parse_china_text_china_manager_exact(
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

    # --- селекторы ---
    if not selectors:
        content_css = "body"
        remove_css = []
        log_fn("[CHINA_PARSE] ⚠️ Селекторы не переданы, используем fallback (body)")
    else:
        if isinstance(selectors, dict):
            content_css = selectors.get("content_css") or "body"
            remove_css = selectors.get("remove_css") or []
        else:
            content_css = getattr(selectors, "content_css", "body") or "body"
            remove_css = getattr(selectors, "remove_css", []) or []

    if isinstance(content_css, list):
        content_css = ", ".join([str(x) for x in content_css if str(x).strip()])
    else:
        content_css = str(content_css or "body").strip() or "body"

    flat_remove_css: list[str] = []
    if isinstance(remove_css, str):
        sel = remove_css.strip()
        if sel:
            flat_remove_css.append(sel)
    elif isinstance(remove_css, list):
        for x in remove_css:
            if isinstance(x, list):
                for i in x:
                    s = str(i or "").strip()
                    if s:
                        flat_remove_css.append(s)
            else:
                s = str(x or "").strip()
                if s:
                    flat_remove_css.append(s)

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

    # Линейно растягиваем 30 значений от 0.8 до 18.0
    if max_passes <= 1:
        pass_delays = [first_delay]
    else:
        step = (last_delay - first_delay) / (max_passes - 1)
        pass_delays = [round(first_delay + step * i, 1) for i in range(max_passes)]

    # Динамика внутри прохода
    dynamic_step = 1.0
    dynamic_max = 12.0

    # Качество текста
    short_threshold_warn = 200
    short_threshold_error = 30

    # Досрочный стоп по отсутствию прогресса
    no_progress_limit = 3
    no_progress_streak = 0

    # Смерть главы:
    # если глава подряд фейлится много раз и ни разу не собралась
    # либо если уже очевидно застряла, помечаем как мёртвую и больше не долбим
    death_fail_streak_limit = 8

    # ---------------------------------------------------------
    # ХРАНИЛИЩА
    # ---------------------------------------------------------
    parts: list[str | None] = [None] * len(entries)

    # Сколько раз глава фейлилась подряд
    fail_streaks: list[int] = [0] * len(entries)

    # Сколько всего попыток было по главе
    total_attempts: list[int] = [0] * len(entries)

    # Сколько раз глава собиралась успешно
    success_counts: list[int] = [0] * len(entries)

    # Последняя ошибка по главе
    last_errors: list[str] = [""] * len(entries)

    # Мертвые главы
    dead_indices: set[int] = set()

    # Сколько раз глава считалась короткой
    short_warn_counts: list[int] = [0] * len(entries)

    pending = list(range(len(entries)))
    total_entries = len(entries)
    stopped_by_user = False
    def _emit_progress():
        if not callable(progress_fn):
            return
        try:
            done = sum(1 for x in parts if isinstance(x, str) and x is not None)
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

    def _parse_one(idx: int, entry: dict, *, pass_no: int, total_in_pass: int, pos_in_pass: int) -> str:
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

        page.goto(url, timeout=30000, wait_until="domcontentloaded")

        if stop_flag():
            raise RuntimeError("STOP")

        if content_css != "body":
            try:
                page.wait_for_selector(content_css, timeout=5000)
            except Exception:
                pass

        html = page.content()
        soup = BeautifulSoup(html, "lxml")

        for sel in flat_remove_css:
            try:
                for tag in soup.select(sel):
                    tag.decompose()
            except Exception as e:
                log_fn(f"[CHINA_PARSE] ⚠️ Неверный remove_css '{sel}': {e}")

        container = None
        try:
            container = soup.select_one(content_css)
        except Exception as e:
            raise ValueError(f"Ошибка select_one('{content_css}'): {e}")

        if not container:
            raise ValueError("Контейнер текста не найден")

        for br in container.find_all("br"):
            br.replace_with("\n")

        text = container.get_text("\n", strip=True)
        text = str(text or "").strip()

        if not text:
            raise ValueError("Пустой текст главы")

        if len(text) < short_threshold_error:
            raise ValueError(f"Слишком мало текста: {len(text)} симв")

        if len(text) < short_threshold_warn:
            short_warn_counts[idx] += 1
            log_fn(
                f"[CHINA_PARSE] ⚠️ Подозрительно короткая глава | "
                f"idx={idx + 1} | title={title} | len={len(text)}"
            )

        return f"=== {title} ===\n\n{text}\n\n"

    for pass_i in range(max_passes):
        if stop_flag():
            stopped_by_user = True
            log_fn("[CHINA_PARSE] 🛑 Сбор текста прерван пользователем.")
            pending = [idx for idx in pending if not isinstance(parts[idx], str)]
            break

        # Из pending убираем уже мертвые, их больше не трогаем
        pending = [idx for idx in pending if idx not in dead_indices]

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
                pending = [j for j in current_pending[pos - 1:] if not isinstance(parts[j], str)]
                break

            if idx in dead_indices:
                continue

            entry = entries[idx]
            title = str(entry.get("chapter_title") or f"Глава {idx + 1}").strip()
            total_attempts[idx] += 1

            try:
                parts[idx] = _parse_one(
                    idx,
                    entry,
                    pass_no=pass_i + 1,
                    total_in_pass=len(current_pending),
                    pos_in_pass=pos,
                )

                success_now += 1
                success_counts[idx] += 1
                fail_streaks[idx] = 0
                last_errors[idx] = ""
                _emit_progress()
                # успех -> шаг назад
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
                    pending = [j for j in current_pending[pos - 1:] if not isinstance(parts[j], str)]
                    break
                raise

            except Exception as e:
                fail_now += 1
                fail_streaks[idx] += 1
                last_errors[idx] = str(e)

                # неудача -> шаг вверх
                dynamic = min(dynamic_max, dynamic + dynamic_step)
                sleep_time = base_delay + dynamic

                log_fn(
                    f"[CHINA_PARSE] ❌ Не удалось собрать | "
                    f"idx={idx + 1} | title={title} | "
                    f"fail_streak={fail_streaks[idx]} | "
                    f"attempts={total_attempts[idx]} | "
                    f"err={e} | next_sleep={sleep_time:.1f}"
                )

                # Проверка на смерть главы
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
            pending = [idx for idx in pending if not isinstance(parts[idx], str)]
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
            f"мёртвых={len(dead_indices)}"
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
        # Всё, что осталось в pending, считается финальной неудачей
        for idx in pending:
            if idx not in final_failed_indices and not isinstance(parts[idx], str):
                final_failed_indices.append(idx)

        # Мертвые главы тоже финальные неудачи
        for idx in dead_indices:
            if idx not in final_failed_indices and not isinstance(parts[idx], str):
                final_failed_indices.append(idx)

    final_failed_indices = sorted(set(final_failed_indices))

    for idx in final_failed_indices:
        title = str(entries[idx].get("chapter_title") or f"Глава {idx + 1}").strip()
        reason = last_errors[idx] or "неизвестная ошибка"
        parts[idx] = f"=== {title} ===\n\n[ОШИБКА СКАЧИВАНИЯ: {reason}]\n\n"
    _emit_progress()
    if callable(progress_fn):
        try:
            progress_fn(100)
        except Exception:
            pass
    ready_parts = [x for x in parts if isinstance(x, str) and x]

    result["text"] = "".join(ready_parts)
    result["pages"] = ready_parts
    result["text_len"] = len(result["text"])
    result["error_count"] = len(final_failed_indices)
    result["stopped"] = stopped_by_user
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
        f"[CHINA_PARSE] ✅ Итог: собрано={len(entries) - len(final_failed_indices)}/{len(entries)} | "
        f"ошибок={len(final_failed_indices)} | "
        f"мёртвых={len(dead_indices)} | "
        f"text_len={result['text_len']}"
    )

    return result

