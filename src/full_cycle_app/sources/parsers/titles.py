# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Any
from typing import Dict
from typing import List
from typing import Optional
from full_cycle_app.sources.parsers.constants import TITLE_SPLIT_MARK
import os
import re

def natural_keys(text: str):
    return [int(c) if c.isdigit() else c.lower() for c in re.split(r"(\d+)", text or "")]

_RE_RU_NUM_HINT = re.compile(
    r"""(?ix)
    (?:\d)|
    (?:\bноль\b)|
    (?:\bодин\b|\bодна\b|\bодно\b|\bдва\b|\bдве\b|\bтри\b|\bчетыре\b|\bпять\b|\bшесть\b|\bсемь\b|\bвосемь\b|\bдевять\b)|
    (?:\bдесять\b|\bодиннадц\w*\b|\bдвенадц\w*\b|\bтринадц\w*\b|\bчетырнадц\w*\b|\bпятнадц\w*\b|\bшестнадц\w*\b|\bсемнадц\w*\b|\bвосемнадц\w*\b|\bдевятнадц\w*\b)|
    (?:\bдвадц\w*\b|\bтридц\w*\b|\bсорок\w*\b|\bпятьдесят\w*\b|\bшестьдесят\w*\b|\bсемьдесят\w*\b|\bвосемьдесят\w*\b|\bдевяност\w*\b)|
    (?:\bсто\b|\bдвест\w*\b|\bтрист\w*\b|\bчетырест\w*\b|\bпятьсот\b|\bшестьсот\b|\bсемьсот\b|\bвосемьсот\b|\bдевятьсот\b)|
    (?:\bтысяч\w*\b|\bмиллион\w*\b)|
    (?:\bперв\w*\b|\bвтор\w*\b|\bтрет\w*\b|\bчетверт\w*\b|\bпят\w*\b|\bшест\w*\b|\bседьм\w*\b|\bвосьм\w*\b|\bдевят\w*\b)
    """
)

_WRAPPER_PAIRS: tuple[tuple[str, str], ...] = (("【", "】"), ("[", "]"), ("(", ")"), ("「", "」"), ("『", "』"), ("《", "》"), ("〈", "〉"), ("{", "}"),)

_CHUNK_CUT_RE = re.compile(r"[.:!?\n\r]|—|–|-")

_RE_CH_RU_NUM = re.compile(r"\bглава\s*№?\s*0*(\d+)\b", re.IGNORECASE)

_RE_CH_EN_NUM = re.compile(r"\bchapter\s*0*(\d+)\b", re.IGNORECASE)

_RE_CH_ZH_NUM = re.compile(r"第\s*0*(\d+)\s*[章节回]\b")

_RE_CH_RU_START_NUM = re.compile(r"^\s*глава\s*№?\s*0*\d+\b", re.IGNORECASE)

_RE_CH_EN_START_NUM = re.compile(r"^\s*chapter\s*0*\d+\b", re.IGNORECASE)

_RE_CH_ZH_START_NUM = re.compile(r"^\s*第\s*0*\d+\s*[章节回]\b")

_RE_CH_RU_WORDS_AFTER = re.compile(r"\bглава\b\s+(.{3,80})", re.IGNORECASE)

_RE_CH_RU_WORDS_START = re.compile(r"^\s*глава\b\s+(.{3,80})", re.IGNORECASE)

_RE_FN_LEADING_DIGITS = re.compile(r"^\s*0*(\d{1,6})\b")

_RE_FN_CHAPTER_UNDERSCORE = re.compile(r"(?i)\bchapter\b[_\-\s]*0*(\d{1,6})\b")

_RE_FN_RU_Gлава = re.compile(r"(?i)\bглава\s*№?\s*0*(\d{1,6})\b")

_RE_FN_EN_Chapter = re.compile(r"(?i)\bchapter\s*0*(\d{1,6})\b")

_RE_FN_ZH_Di = re.compile(r"第\s*0*(\d{1,6})\s*[章节回]\b")

WNUM_ORD_UNITS = {
    # 1
    "первый": 1, "первая": 1, "первое": 1, "первую": 1, "первой": 1, "первого": 1, "первых": 1,
    # 2
    "второй": 2, "вторая": 2, "второе": 2, "вторую": 2, "второй": 2, "второго": 2, "вторых": 2,
    # 3
    "третий": 3, "третья": 3, "третье": 3, "третью": 3, "третьей": 3, "третьего": 3, "третьих": 3,
    # 4
    "четвертый": 4, "четвертая": 4, "четвертое": 4, "четвертую": 4, "четвертой": 4, "четвертого": 4,
    # 5
    "пятый": 5, "пятая": 5, "пятое": 5, "пятую": 5, "пятой": 5, "пятого": 5, "пятых": 5,
    # 6
    "шестой": 6, "шестая": 6, "шестое": 6, "шестую": 6, "шестой": 6, "шестого": 6,
    # 7
    "седьмой": 7, "седьмая": 7, "седьмое": 7, "седьмую": 7, "седьмого": 7,
    # 8
    "восьмой": 8, "восьмая": 8, "восьмое": 8, "восьмую": 8, "восьмого": 8,
    # 9
    "девятый": 9, "девятая": 9, "девятое": 9, "девятую": 9, "девятого": 9,
}

def _strip_outer_wrappers_once(s: str) -> str:
    if not s:
        return s
    s = s.strip()
    for l, r in _WRAPPER_PAIRS:
        if s.startswith(l) and s.endswith(r) and len(s) > 2:
            return s[1:-1].strip()
    return s

def _unbracket_leading_chapter(s: str) -> str:
    """
    "【Глава 050】Тайный сговор" -> "Глава 50 Тайный сговор"
    "[Глава 12]Текст" -> "Глава 12 Текст"
    """
    if not s:
        return s
    s2 = s.strip()

    for l, r in _WRAPPER_PAIRS:
        if not s2.startswith(l):
            continue
        pos = s2.find(r)
        if pos == -1:
            continue
        inner = s2[1:pos].strip()
        tail = s2[pos + 1 :].strip()

        m = re.match(r"^(глава)\s*№?\s*0*(\d+)\b(.*)$", inner, flags=re.IGNORECASE)
        if not m:
            continue

        n = int(m.group(2))
        inner_tail = (m.group(3) or "").strip()

        head = f"Глава {n}"
        combined_tail = inner_tail if inner_tail else tail
        return f"{head} {combined_tail}".strip() if combined_tail else head

    return s

def _maybe_ru_number_words(chunk: str) -> bool:
    if not chunk:
        return False
    c = (chunk or "").lower().replace("ё", "е").strip()
    if not c:
        return False
    return bool(_RE_RU_NUM_HINT.search(c))

WNUM_UNITS: dict[str, int] = {
    "ноль": 0,
    "один": 1, "одна": 1, "одно": 1,
    "два": 2, "две": 2,
    "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9,
    "первый": 1, "первая": 1, "первое": 1, "первую": 1, "первых": 1,
    "второй": 2, "вторая": 2, "второе": 2, "вторую": 2,
    "третий": 3, "третья": 3, "третье": 3, "третью": 3,
    "четвертый": 4, "четвертая": 4, "четвертое": 4, "четвертую": 4,
    "пятый": 5, "пятая": 5, "пятое": 5, "пятую": 5,
    "шестой": 6, "шестая": 6, "шестое": 6, "шестую": 6,
    "седьмой": 7, "седьмая": 7, "седьмое": 7, "седьмую": 7,
    "восьмой": 8, "восьмая": 8, "восьмое": 8, "восьмую": 8,
    "девятый": 9, "девятая": 9, "девятое": 9, "девятую": 9,
    "десятый": 10, "десятая": 10, "десятое": 10, "десятую": 10,
}

WNUM_TEENS: dict[str, int] = {
    "десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
    "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
    "одиннадцатая": 11, "одиннадцатый": 11,
    "двенадцатая": 12, "двенадцатый": 12,
    "тринадцатая": 13, "тринадцатый": 13,
    "четырнадцатая": 14, "четырнадцатый": 14,
    "пятнадцатая": 15, "пятнадцатый": 15,
    "шестнадцатая": 16, "шестнадцатый": 16,
    "семнадцатая": 17, "семнадцатый": 17,
    "восемнадцатая": 18, "восемнадцатый": 18,
    "девятнадцатая": 19, "девятнадцатый": 19,
}

WNUM_TENS: dict[str, int] = {
    "двадцать": 20, "тридцать": 30, "сорок": 40,
    "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90,
    "двадцатая": 20, "двадцатый": 20,
    "тридцатая": 30, "тридцатый": 30,
    "сороковая": 40, "сороковой": 40,
}

WNUM_HUNDREDS: dict[str, int] = {
    "сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500,
    "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900,
}

WNUM_THOUSAND_WORDS: set[str] = {"тысяча", "тысячи", "тысяч", "тысячная", "тысячной"}

WNUM_MILLION_WORDS: set[str] = {"миллион", "миллиона", "миллионов"}

def _words_to_num(text: str) -> int | None:
    """
    W00: вход/нормализация
    W10: токенизация
    W20: проход по словам (распознавание чисел)
    W30: thousand/million множители
    W90: итог

    ЛОГИ: полностью убраны, логика расчёта сохранена.
    """
    if not text:
        return None

    t = (text or "").lower().replace("ё", "е")
    t = t.replace("глава", " ")

    words = re.findall(r"[а-я]+", t)
    if not words:
        return None

    total = 0
    current = 0
    found = False

    for w in words:
        v = WNUM_HUNDREDS.get(w)
        if v is not None:
            current += v
            found = True
            continue

        v = WNUM_TENS.get(w)
        if v is not None:
            current += v
            found = True
            continue

        v = WNUM_TEENS.get(w)
        if v is not None:
            current += v
            found = True
            continue

        v = WNUM_UNITS.get(w)
        if v is not None:
            current += v
            found = True
            continue
    
        # ord units: разрешаем только как "финальное слово" (самое безопасное)
        if w in WNUM_ORD_UNITS and w == words[-1]:
            current += WNUM_ORD_UNITS[w]
            found = True
            continue

        if w in WNUM_THOUSAND_WORDS:
            total += (current if current > 0 else 1) * 1000
            current = 0
            found = True
            continue

        if w in WNUM_MILLION_WORDS:
            total += (current if current > 0 else 1) * 1_000_000
            current = 0
            found = True
            continue

        continue

    return (total + current) if found else None

def _int_or_none(x) -> int | None:
    try:
        return int(x)
    except Exception:
        return None

def _m_int(rx: re.Pattern, s: str, *, group: int = 1) -> int | None:
    m = rx.search(s or "")
    if not m:
        return None
    return _int_or_none(m.group(group))

def _extract_chapter_num_strict(s: str) -> int | None:
    """
    Достаёт номер главы из строки.
    Поддержка:
      - "Глава 12", "Глава №0012"
      - "Chapter 12"
      - "第12章/回/节"
      - "Глава тридцать шестая" (через _words_to_num, только если chunk похож на числительное)
    """
    if not s:
        return None

    s = _unbracket_leading_chapter(s)
    s = _strip_outer_wrappers_once(s)

    n = _m_int(_RE_CH_RU_NUM, s)
    if n is not None:
        return n

    n = _m_int(_RE_CH_EN_NUM, s)
    if n is not None:
        return n

    n = _m_int(_RE_CH_ZH_NUM, s)
    if n is not None:
        return n

    m_words = _RE_CH_RU_WORDS_AFTER.search(s)
    if m_words:
        chunk = (m_words.group(1) or "")
        chunk = _CHUNK_CUT_RE.split(chunk, maxsplit=1)[0].strip()
        if not _maybe_ru_number_words(chunk):
            return None
        return _words_to_num(chunk)

    return None

def _looks_like_chapter_title_smart(line: str) -> bool:
    """
    Похожа ли строка на заголовок главы:
      - "Глава 12 ..."
      - "Chapter 12 ..."
      - "第12章 ..."
      - "Глава тридцать шестая ..." (через _words_to_num, только если chunk похож на числительное)
    """
    if not line:
        return False

    s = str(line)
    s = s.lstrip("﻿​‌‍⁠")
    s = re.sub(r"^\s*#{1,6}\s*", "", s).strip()

    s = _unbracket_leading_chapter(s)
    s = _strip_outer_wrappers_once(s).strip()

    if _RE_CH_RU_START_NUM.match(s):
        return True
    if _RE_CH_EN_START_NUM.match(s):
        return True
    if _RE_CH_ZH_START_NUM.match(s):
        return True

    m = _RE_CH_RU_WORDS_START.match(s)
    if not m:
        return False

    chunk = (m.group(1) or "")
    chunk = _CHUNK_CUT_RE.split(chunk, maxsplit=1)[0].strip()

    if not _maybe_ru_number_words(chunk):
        return False

    return _words_to_num(chunk) is not None

def is_trash_title(t: str) -> bool:
    tl = (t or "").lower()
    return (not tl) or ("chapter_" in tl) or ("translated" in tl)

def split_title_and_body(text: str):
    """
    Если заголовок "склеен" с телом — пытаемся отделить.
    Возвращает: title, tail, was_split
    """
    if not text:
        return "", "", False

    t = text.strip()
    if len(t) <= 120:
        return t, "", False

    m = re.search(r"[.!?。！？]", t)
    if not m:
        return t[:120].strip(), t[120:].strip(), True

    cut = m.end()
    title = t[:cut].strip()
    tail = t[cut:].strip()

    if len(title) < 10:
        return t[:120].strip(), t[120:].strip(), True

    return title, tail, True

def _normalize_chapter_title_smart(title: str, *, pad: int | None = None) -> str:
    """
    Нормализует заголовок:
      - приводит "【Глава 005】" -> "Глава 5"
      - по возможности вставляет ":" + хвост
    """
    if not title:
        return title

    s = _strip_outer_wrappers_once(_unbracket_leading_chapter(title))
    n = _extract_chapter_num_strict(s)
    if n is None:
        return s.strip()

    head = f"Глава {n:0{pad}d}" if pad is not None else f"Глава {n}"

    m = _RE_CH_RU_NUM.search(s)
    tail = ""
    if m:
        m_tail = re.search(r"глава\s*№?\s*0*\d+(.*)$", s, flags=re.IGNORECASE)
        tail = (m_tail.group(1) or "").strip() if m_tail else ""
    else:
        m2 = re.search(r"глава\s+(.{3,80})(.*)$", s, flags=re.IGNORECASE)
        if m2:
            chunk = m2.group(1)
            rest = m2.group(2) or ""
            chunk_cut = _CHUNK_CUT_RE.split(chunk, maxsplit=1)[0]
            tail = (chunk[len(chunk_cut):] + rest).strip()

    tail = re.sub(r"^[:.\s\-–—]*", "", tail).strip()
    tail = re.sub(rf"^0*{n}", "", tail).strip()
    tail = re.sub(r"^[:.\s\-–—]*", "", tail).strip()

    return f"{head}: {tail}" if tail else head

def _canonical_title_for_cmp(s: str) -> str:
    """
    Каноническая форма заголовка для сравнения (dedupe):
      - unbracket + strip wrappers + normalize + remove TSPLIT + lower
    """
    if not s:
        return ""
    s = _unbracket_leading_chapter(s)
    s = _strip_outer_wrappers_once(s)
    s = _normalize_chapter_title_smart(s)
    s = s.replace(TITLE_SPLIT_MARK, "")
    return s.strip().lower()

def _extract_local_index_from_filename(path: str) -> int | None:
    """
    COLLECT helper.
    Извлекает номер главы из имени файла.
    Поддерживает:
      - 0050 - ...
      - 50 - ...
      - Глава 50 ...
      - Chapter 50 ...
      - 第50章 / 第50回 / 第50节
      - chapter_50
    """
    base = os.path.basename(path or "")
    name, _ = os.path.splitext(base)
    s = (name or "").strip()
    if not s:
        return None

    m = _RE_FN_LEADING_DIGITS.match(s)
    if m:
        n = _int_or_none(m.group(1))
        if n is not None:
            return n

    n = _m_int(_RE_FN_CHAPTER_UNDERSCORE, s)
    if n is not None:
        return n

    n = _m_int(_RE_FN_RU_Gлава, s)
    if n is not None:
        return n

    n = _m_int(_RE_FN_EN_Chapter, s)
    if n is not None:
        return n

    n = _m_int(_RE_FN_ZH_Di, s)
    if n is not None:
        return n

    return None

def split_into_chapters_from_txt(text: str) -> List[Dict[str, Any]]:
    norm = (text or "").replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = norm.splitlines()

    # Разрешаем только:
    # - цифры
    # - римские
    # - частые словесные числительные (можно расширять)
    num_words = (
        r"перв(ая|ый|ое|ые)|втор(ая|ой|ое|ые)|трет(ья|ий|ье|ьи)|четверт(ая|ый|ое|ые)|"
        r"пят(ая|ый|ое|ые)|шест(ая|ой|ое|ые)|седьм(ая|ой|ое|ые)|восьм(ая|ой|ое|ые)|"
        r"девят(ая|ый|ое|ые)|десят(ая|ый|ое|ые)|"
        r"одиннадцат(ая|ый|ое|ые)|двенадцат(ая|ый|ое|ые)|тринадцат(ая|ый|ое|ые)|"
        r"четырнадцат(ая|ый|ое|ые)|пятнадцат(ая|ый|ое|ые)|шестнадцат(ая|ый|ое|ые)|"
        r"семнадцат(ая|ый|ое|ые)|восемнадцат(ая|ый|ое|ые)|девятнадцат(ая|ый|ое|ые)|"
        r"двадцат(ая|ый|ое|ые)"
    )

    hdr_re = re.compile(
        rf"""(?ix)
        ^\s*(?:\#+\s*)?              # опциональный markdown заголовок
        глава\s+
        (?P<num>
            \d{{1,4}}                # 1..9999
            |[ivxlcdm]{{1,8}}        # римские I..MMMM (примерно)
            |(?:{num_words})         # словесные числительные (ограниченно)
        )
        (?:\s*[\.:：\-—\)]\s*.*|\s+.*)?$
        """
    )

    def roman_to_int(s: str) -> Optional[int]:
        s = s.upper()
        vals = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
        total = 0
        prev = 0
        for ch in reversed(s):
            v = vals.get(ch)
            if not v:
                return None
            total += -v if v < prev else v
            prev = v
        return total or None

    def extract_chapter_number_ru(line: str) -> Optional[int]:
        m = hdr_re.match(line.strip())
        if not m:
            return None
        token = (m.group("num") or "").strip()
        if token.isdigit():
            return int(token)
        if re.fullmatch(r"(?i)[ivxlcdm]{1,8}", token):
            return roman_to_int(token)
        # словесные ("первая") оставляем None (или сделаем словарь — если нужно)
        return None

    chapters: List[Dict[str, Any]] = []
    cur_title: Optional[str] = None
    cur_num: Optional[int] = None
    buf: List[str] = []

    def flush():
        nonlocal cur_title, cur_num, buf
        if cur_title is None and not any(x.strip() for x in buf):
            buf = []
            return
        body = "\n".join(buf).strip()
        chapters.append({"num": cur_num, "title": (cur_title or "").strip(), "body": body})
        buf = []

    for ln in lines:
        raw = ln or ""
        line = raw.strip()
        m = hdr_re.match(line) if line else None
        if m:
            flush()
            cur_title = line
            cur_num = extract_chapter_number_ru(line)
            continue
        buf.append(raw)

    flush()
    if not chapters:
        chapters = [{"num": None, "title": "Документ", "body": norm.strip()}]
    return chapters
