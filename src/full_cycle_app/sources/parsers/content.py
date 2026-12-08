# -*- coding: utf-8 -*-
from __future__ import annotations

from full_cycle_app.sources.parsers.constants import HIDE_CLASS_RE
from typing import List
from typing import Optional
from typing import Tuple
from full_cycle_app.common.utils import normalize_text
import re
import unicodedata
from .config import SiteSelectors

def _norm_line_for_compare(s: str) -> str:
    """Нормализует строку для сравнения (убираем пробелы/пунктуацию/варианты точек)."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = s.strip()

    # убираем распространённую пунктуацию/разделители
    s = re.sub(r"[·•\-\—\–:：,，。\.!！\?？\(\)（）\[\]【】<>《》“”\"'`~]", "", s)
    # схлопываем все пробелы
    s = re.sub(r"\s+", "", s)
    return s.lower()

def strip_leading_title_and_meta(text: str, title: str, max_drop: int = 6) -> str:
    """
    Убирает в начале текста:
    - строки, дублирующие заголовок (в разных форматах)
    - строки метадаты (дата/автор/источник), которые сайты часто вставляют перед контентом
    """
    if not text:
        return ""

    lines = text.splitlines()

    nt = _norm_line_for_compare(title)
    dropped = 0
    out = []

    meta_re = re.compile(
        r"^\s*(\d{4}[-/\.]\d{1,2}[-/\.]\d{1,2}).{0,20}(作者|author|作\s*者)\s*[:：]",
        flags=re.I
    )

    for i, ln in enumerate(lines):
        if i < max_drop:
            ln_stripped = ln.strip()
            nln = _norm_line_for_compare(ln_stripped)

            # 1) выкинуть строки-метадату в первых N строках
            if meta_re.search(ln_stripped):
                dropped += 1
                continue

            # 2) выкинуть строку, если она = title или очень похожа (с номером главы)
            #   - точное совпадение нормализованных
            if nt and nln == nt:
                dropped += 1
                continue

            # 3) иногда title чуть короче/длиннее (добавили "第7章7" vs "第7章 7.")
            #    поэтому допускаем "вхождение" при близости
            if nt and (nln in nt or nt in nln) and len(nln) >= max(6, int(len(nt) * 0.6)):
                dropped += 1
                continue

        out.append(ln)

    cleaned = "\n".join(out).strip()
    return cleaned

def _normalize_for_loose_prefix_compare(s: str) -> str:
    """
    Мягкая нормализация для сравнения заголовка из TOC с началом тела главы.
    Нужна именно для "почти одинаковых" строк, где есть:
    - битые символы
    - лишние пробелы / пунктуация
    - склейка заголовка с первым абзацем
    """
    if not s:
        return ""

    s = unicodedata.normalize("NFKC", s)
    s = s.strip().lower()

    # схлопываем пробелы
    s = re.sub(r"\s+", "", s)

    # выкидываем частую пунктуацию/разделители
    s = re.sub(r"[·•\-\—\–:：,，。\.!！\?？\(\)（）\[\]【】<>《》“”\"'`~…]", "", s)

    return s

def strip_duplicated_toc_title_prefix(text: str, toc_title: str, ui_log_fn=None) -> str:
    """
    Удаляет дублирующийся заголовок главы в начале text,
    если этот заголовок уже пришёл из TOC.

    Ловит случаи:
    - точный дубль первой строки
    - дубль, склеенный с первым абзацем
    - слегка битый/искажённый дубль в начале текста

    Пример:
        toc_title = "第724章 數值的魅力"
        text = "第724章 數值的魅꺆葉川突破到..."
    =>
        "葉川突破到..."
    """
    ui_log_fn = ui_log_fn or (lambda x: None)

    text = (text or "").strip()
    toc_title = normalize_text(toc_title or "").strip()

    if not text or not toc_title:
        return text

    text_norm = text.replace("\r\n", "\n").replace("\r", "\n")
    first_line = text_norm.split("\n", 1)[0].strip()

    toc_num = extract_chapter_number(toc_title)
    first_num = extract_chapter_number(first_line)

    toc_cmp = _normalize_for_loose_prefix_compare(toc_title)
    first_cmp = _normalize_for_loose_prefix_compare(first_line)

    print(f"[TOC DEDUPE] toc_title={toc_title!r}")
    print(f"[TOC DEDUPE] first_line={first_line!r}")
    print(f"[TOC DEDUPE] toc_num={toc_num} first_num={first_num}")
    print(f"[TOC DEDUPE] toc_cmp={toc_cmp!r}")
    print(f"[TOC DEDUPE] first_cmp_head={first_cmp[:120]!r}")

    # -------------------------------------------------
    # 1) самый простой случай: первая строка == заголовку
    # -------------------------------------------------
    if first_cmp == toc_cmp:
        print("[TOC DEDUPE] exact first-line duplicate detected")
        rest = text_norm.split("\n", 1)
        cleaned = rest[1].strip() if len(rest) > 1 else ""
        return cleaned

    # -------------------------------------------------
    # 2) точный префикс: заголовок приклеен к телу
    # -------------------------------------------------
    if toc_cmp and first_cmp.startswith(toc_cmp):
        print("[TOC DEDUPE] glued exact-prefix duplicate detected")
        cut_len = len(toc_title)
        candidate = text_norm[cut_len:].lstrip(" \t\r\n-—–:：")
        if candidate:
            return candidate.strip()

    # -------------------------------------------------
    # 3) мягкий режим:
    #    если номер главы совпадает и начало очень похоже
    # -------------------------------------------------
    if toc_num is not None and first_num is not None and toc_num == first_num:
        # сравниваем только разумный хвост начала строки
        probe_src = first_cmp[: max(len(toc_cmp) + 8, 40)]

        if toc_cmp:
            same = sum(1 for a, b in zip(toc_cmp, probe_src) if a == b)
            ratio = same / max(1, len(toc_cmp))
        else:
            ratio = 0.0

        print(f"[TOC DEDUPE] fuzzy ratio={ratio:.3f}")

        if ratio >= 0.72:
            print("[TOC DEDUPE] fuzzy duplicate detected")

            # Пытаемся откусить реальный префикс по номеру главы и короткому хвосту
            # Сначала ищем старт формата 第N章
            m = re.match(r"^\s*(第\s*\d+\s*章)", text_norm)
            if m:
                after_head = text_norm[m.end():]

                # если есть кусок конца заголовка — пробуем его тоже убрать
                tail = toc_title
                tail = re.sub(r"^\s*第\s*\d+\s*章\s*", "", tail).strip()
                tail_cmp = _normalize_for_loose_prefix_compare(tail)

                if tail_cmp:
                    window = after_head[: max(20, len(tail) + 8)]
                    window_cmp = _normalize_for_loose_prefix_compare(window)

                    # ищем самый длинный похожий префикс
                    consumed = 0
                    for i in range(min(len(after_head), max(20, len(tail) + 8)), 0, -1):
                        part = after_head[:i]
                        part_cmp = _normalize_for_loose_prefix_compare(part)
                        if not part_cmp:
                            continue

                        same2 = sum(1 for a, b in zip(tail_cmp, part_cmp) if a == b)
                        ratio2 = same2 / max(1, len(tail_cmp))

                        if ratio2 >= 0.60:
                            consumed = i
                            break

                    if consumed > 0:
                        cleaned = after_head[consumed:].lstrip(" \t\r\n-—–:：")
                        if cleaned:
                            print(f"[TOC DEDUPE] removed fuzzy tail consumed={consumed}")
                            return cleaned.strip()

                cleaned = after_head.lstrip(" \t\r\n-—–:：")
                if cleaned:
                    print("[TOC DEDUPE] removed chapter header by number only")
                    return cleaned.strip()

    print("[TOC DEDUPE] no duplicate detected")
    return text

def strip_leading_lines_by_candidates(text: str, candidates: List[str], max_drop: int = 8) -> str:
    """
    Удаляет в начале текста строки, совпадающие с любым из candidate-заголовков.
    Нужна для TOC-режима, где заголовок должен браться только из оглавления.
    """
    if not text:
        return ""

    lines = text.splitlines()
    norms = []

    for c in (candidates or []):
        cc = (c or "").strip()
        if not cc:
            continue
        norms.append(_norm_line_for_compare(cc))

    if not norms:
        return text.strip()

    out = []
    for i, ln in enumerate(lines):
        if i < max_drop:
            nln = _norm_line_for_compare(ln.strip())
            matched = False

            for nt in norms:
                if not nt:
                    continue

                if nln == nt:
                    matched = True
                    break

                if nt and (nln in nt or nt in nln) and len(nln) >= max(6, int(len(nt) * 0.6)):
                    matched = True
                    break

            if matched:
                continue

        out.append(ln)

    return "\n".join(out).strip()

def strip_leading_chapter_title_for_toc(text: str, toc_title: str, page_title: str = "") -> str:
    """
    Для TOC-режима:
    - убирает заголовок из тела главы
    - приоритетно чистит по title из оглавления
    - дополнительно чистит по title страницы, если он есть
    """
    candidates = []
    if toc_title and toc_title.strip():
        candidates.append(toc_title.strip())
    if page_title and page_title.strip():
        candidates.append(page_title.strip())

    cleaned = strip_leading_lines_by_candidates(text, candidates, max_drop=8)
    cleaned = strip_leading_title_and_meta(cleaned, toc_title or page_title or "", max_drop=8)
    return cleaned.strip()

def remove_nodes_by_css(root, css_list: List[str]):
    for css in css_list:
        try:
            nodes = root.cssselect(css)
        except Exception:
            continue
        for n in nodes:
            p = n.getparent()
            if p is not None:
                try:
                    p.remove(n)
                except Exception:
                    pass

def pick_first_by_css(root, css_list: List[str]):
    for css in css_list:
        try:
            nodes = root.cssselect(css)
        except Exception:
            continue
        if nodes:
            return nodes[0]
    return None

def node_text_with_newlines(node) -> str:
    parts: List[str] = []

    def safe_tag(x) -> str:
        """Возвращает tag в нижнем регистре, только если это строка."""
        try:
            t = getattr(x, "tag", None)
            return t.lower() if isinstance(t, str) else ""
        except Exception:
            return ""

    def walk(n):
        tag = safe_tag(n)
        if tag in ("script", "style", "noscript"):
            return

        # text
        try:
            if getattr(n, "text", None):
                parts.append(n.text)
        except Exception:
            pass

        # children
        try:
            children = n.getchildren() if hasattr(n, "getchildren") else []
        except Exception:
            children = []

        for c in children:
            walk(c)
            ctag = safe_tag(c)
            if ctag == "br":
                parts.append("\n")
            elif ctag in ("p", "div", "section", "article", "hr", "li"):
                parts.append("\n")

            # tail
            try:
                if getattr(c, "tail", None):
                    parts.append(c.tail)
            except Exception:
                pass

        # tail for current node (обычно не нужно, но оставим безопасно)
        try:
            if getattr(n, "tail", None):
                parts.append(n.tail)
        except Exception:
            pass

    walk(node)

    text = "".join(parts)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    return normalize_text(text)

def looks_like_verification(raw) -> bool:
    try:
        if isinstance(raw, tuple):
            raw = raw[0]
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", "ignore")
        if not isinstance(raw, str):
            raw = str(raw)
        s = raw.lower()
        markers = (
            "security verification",
            "cloudflare",
            "verify you are human",
            "verification",
            "just a moment",
            "checking your browser",
            "attention required",
            "cf-browser-verification",
            "cf-challenge",
            "cf-turnstile",
            "/cdn-cgi/challenge-platform",
            "challenges.cloudflare.com",
            "安全验证",
            "安全驗證",
            "正在进行安全验证",
            "正在進行安全驗證",
            "请稍等",
            "請稍等",
        )
        return any(marker in s for marker in markers)
    except Exception:
        return True

_CJK_DIGITS = {"零":0,"〇":0,"一":1,"二":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9,"两":2,"兩":2}

_CJK_UNITS  = {"十":10,"百":100,"千":1000}

_CJK_BIG    = {"万":10000,"萬":10000,"亿":100000000,"億":100000000}

def _cjk_to_int(cjk_s: str) -> Optional[int]:
    if not cjk_s:
        return None
    cjk_s = unicodedata.normalize("NFKC", cjk_s).strip()
    if not cjk_s:
        return None
    if cjk_s.isdigit():
        try:
            return int(cjk_s)
        except Exception:
            return None

    total = 0
    section = 0
    number = 0

    for ch in cjk_s:
        if ch in _CJK_DIGITS:
            number = _CJK_DIGITS[ch]
        elif ch in _CJK_UNITS:
            unit = _CJK_UNITS[ch]
            if number == 0:
                number = 1  # "十"=10, "百"=100 и т.п.
            section += number * unit
            number = 0
        elif ch in _CJK_BIG:
            big = _CJK_BIG[ch]
            section += number
            number = 0
            if section == 0:
                section = 1
            total += section * big
            section = 0
        else:
            # неизвестный символ — игнорируем
            pass

    section += number
    return total + section  # может быть 0, если "零"

_EN_UNITS = {
    "zero":0, "one":1, "two":2, "three":3, "four":4, "five":5, "six":6, "seven":7, "eight":8, "nine":9,
    "ten":10, "eleven":11, "twelve":12, "thirteen":13, "fourteen":14, "fifteen":15, "sixteen":16,
    "seventeen":17, "eighteen":18, "nineteen":19
}

_EN_TENS = {
    "twenty":20, "thirty":30, "forty":40, "fifty":50, "sixty":60, "seventy":70, "eighty":80, "ninety":90
}

_EN_SCALES = {"hundred":100, "thousand":1000, "million":1000000}

def _english_words_to_int(text: str) -> Optional[int]:
    if not text:
        return None
    t = unicodedata.normalize("NFKC", text).lower().replace("-", " ")
    # выкинем пунктуацию, оставим слова/пробелы
    t = re.sub(r"[^a-z\s]", " ", t)
    tokens = [w for w in t.split() if w and w not in ("and",)]

    total = 0
    current = 0
    saw = False

    for w in tokens:
        if w in ("chapter", "ch", "chap", "episode", "part", "book", "volume", "vol"):
            continue
        if w in _EN_UNITS:
            current += _EN_UNITS[w]
            saw = True
        elif w in _EN_TENS:
            current += _EN_TENS[w]
            saw = True
        elif w in _EN_SCALES:
            scale = _EN_SCALES[w]
            saw = True
            if scale == 100:
                current = (current if current else 1) * 100
            else:
                total += (current if current else 1) * scale
                current = 0

    if not saw:
        return None
    return total + current

_ROMAN_MAP = {'i':1,'v':5,'x':10,'l':50,'c':100,'d':500,'m':1000}

def _roman_to_int(tok: str) -> Optional[int]:
    if not tok:
        return None
    tok = tok.lower()
    if not re.fullmatch(r"[ivxlcdm]+", tok):
        return None
    res, prev = 0, 0
    for ch in reversed(tok):
        val = _ROMAN_MAP[ch]
        if val < prev:
            res -= val
        else:
            res += val
            prev = val
    return res if res > 0 else None

def _looks_like_title_line(s: str) -> bool:
    """
    Быстрая эвристика: строка похожа на заголовок главы (а не дата/мусор).
    """
    if not s:
        return False
    ss = s.strip()
    if len(ss) > 160:
        return False
    low = ss.lower()

    # выкинуть URL/проценты/время/даты
    if "http://" in low or "https://" in low:
        return False
    if re.search(r"\b\d{4}[-/\.]\d{1,2}[-/\.]\d{1,2}\b", low):  # 2024-01-12
        return False
    if re.search(r"\b\d{1,2}:\d{2}\b", low):  # 12:34
        return False
    if "%" in low:
        return False

    return True

def extract_chapter_number(text: str) -> Optional[int]:
    """
    Экстрактор номера главы для английских/китайских сайтов.
    Поддержка: арабские цифры, CJK числительные, английские слова, римские цифры.
    """
    if not text:
        return None

    s = unicodedata.normalize("NFKC", text).strip()
    if not s:
        return None

    # 1) Самое надёжное: маркеры + цифры
    m = re.search(r"(?i)\b(?:chapter|ch\.?|chap\.?|episode|part|vol\.?|volume)\b\D{0,6}(\d{1,8})\b", s)
    if m:
        return int(m.group(1))

    m = re.search(r"第\s*(\d{1,8})\s*(?:章|回|节|節)?\b", s)
    if m:
        return int(m.group(1))

    # 2) CJK словами: 第十二章
    m = re.search(r"第\s*([0-9零〇一二三四五六七八九十百千万兩两萬亿億]+)\s*(?:章|回|节|節)?\b", s)
    if m:
        v = _cjk_to_int(m.group(1))
        if v is not None:
            return v

    # 3) Римские (после Chapter/Ch)
    m = re.search(r"(?i)\b(?:chapter|ch\.?|chap\.?)\b\W*([ivxlcdm]{1,12})\b", s)
    if m:
        v = _roman_to_int(m.group(1))
        if v is not None:
            return v

    # 4) English words (после Chapter/Ch)
    m = re.search(r"(?i)\b(?:chapter|ch\.?|chap\.?)\b\W*([a-z][a-z\s-]{0,60})", s)
    if m:
        v = _english_words_to_int(m.group(1))
        if v is not None:
            return v

    # 5) Последний шанс: "просто число в строке" — ТОЛЬКО если строка похожа на заголовок
    if _looks_like_title_line(s):
        m = re.search(r"\b(\d{1,6})\b", s)
        if m:
            return int(m.group(1))

    return None

def _has_hidden_ancestor(node) -> bool:
    """Пытаемся отсечь скрытые блоки (inline style / типовые классы)."""
    try:
        cur = node
        while cur is not None:
            # inline style
            st = (cur.get("style") or "").lower()
            if "display:none" in st or "visibility:hidden" in st:
                return True

            cls = (cur.get("class") or "")
            if cls and HIDE_CLASS_RE.search(cls):
                return True

            cur = cur.getparent()
    except Exception:
        pass
    return False

def dedupe_obvious_double_text(text: str) -> str:
    """
    Лечит два типичных паттерна:
    1) Каждая строка идёт дважды подряд: A,A,B,B,C,C...
    2) Весь текст = первая половина + такая же вторая половина.
    """
    if not text:
        return ""

    lines = text.splitlines()

    # 1) A,A,B,B,... (двойники подряд)
    if len(lines) >= 4:
        paired = True
        for i in range(0, len(lines) - 1, 2):
            if lines[i].strip() != lines[i + 1].strip():
                paired = False
                break
        if paired:
            lines = [lines[i] for i in range(0, len(lines), 2)]
            return normalize_text("\n".join(lines))

    # 2) Половина+половина (иногда без построчного совпадения из-за пустых строк)
    norm = normalize_text(text)
    half = len(norm) // 2
    if half > 200 and len(norm) % 2 == 0:
        if norm[:half] == norm[half:]:
            return norm[:half].strip()

    return text

def suggest_chapter_markers(text: str) -> list[tuple[str, str]]:
    """
    Возвращает список (name, regex)
    """
    candidates = [
        ("RU: Глава N",   r"(?im)^\s*глава\s*№?\s*\d+\b"),
        ("EN: Chapter N", r"(?im)^\s*chapter\s*#?\s*\d+\b"),
        ("NUM: 1.",       r"(?m)^\s*\d+\.\s+"),
        ("NUM: 1",        r"(?m)^\s*\d+\s*$"),
        ("CJK: 第N章",     r"(?m)^\s*第\s*[0-9零一二三四五六七八九十百千万两]+\s*[章节回]\b"),
    ]

    # Можно добавить эвристику: сортировать по кол-ву совпадений
    lines = (text or "").splitlines()
    scored = []
    for name, rx in candidates:
        try:
            r = re.compile(rx)
        except re.error:
            continue
        hits = 0
        for ln in lines[:15000]:  # ограничение, чтобы не тормозить
            if r.match(ln.strip()):
                hits += 1
        if hits >= 3:
            scored.append((hits, name, rx))

    scored.sort(reverse=True)
    return [(name, rx) for hits, name, rx in scored] or candidates[:3]

def extract_title_and_text(doc, sel: SiteSelectors) -> Tuple[str, str]:
    remove_nodes_by_css(doc, ["script", "style", "noscript"])

    # --- title ---
    title_node = pick_first_by_css(doc, sel.title_css)
    title = normalize_text(title_node.text_content()) if title_node is not None else ""

    # --- content ---
    content_node = pick_first_by_css(doc, sel.content_css)
    if content_node is None:
        return title, ""

    # удалить мусор внутри контента
    for css in sel.remove_css:
        try:
            for n in content_node.cssselect(css):
                p = n.getparent()
                if p is not None:
                    p.remove(n)
        except Exception:
            continue

    # ---------- 1️⃣ P-режим ----------
    ps = []
    try:
        ps = content_node.cssselect("p")
    except Exception:
        ps = []

    if ps:
        lines = []
        for p in ps:
            t = normalize_text(p.text_content())
            if t:
                lines.append(t)
        text = normalize_text("\n".join(lines))

    else:
        # ---------- 2️⃣ BR-режим (ТВОЙ СЛУЧАЙ) ----------
        # Берём только text nodes, игнорируя tail
        raw = content_node.text_content()

        # text_content() склеивает всё, поэтому:
        # заменяем <br><br> на абзац
        raw = re.sub(r"\n\s*\n\s*\n+", "\n\n", raw)

        text = normalize_text(raw)

    # убрать дублирующийся заголовок в начале
    if title and text.startswith(title):
        text = normalize_text(text[len(title):])

    return title, text
