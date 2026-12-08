from __future__ import annotations

import re
from dataclasses import dataclass

import requests
from lxml import html as lxml_html

BASE_URL = "https://tl.rulate.ru"
_BOOK_ID_RE = re.compile(r"(?:^|/)book/(\d+)(?:/|$|[?#])", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class RulateProjectInfo:
    book_id: int
    url: str
    title_ru: str
    chapter_count: int
    bookmark_count: int | None = None


def extract_rulate_book_id(raw: str) -> int:
    # Извлекает numeric Rulate book ID из URL или чистого числа.
    value = str(raw or "").strip().replace("\\", "/")
    if value.isdigit():
        return int(value)
    match = _BOOK_ID_RE.search(value)
    return int(match.group(1)) if match else 0


def canonical_rulate_book_url(raw: str) -> str:
    # Нормализует пользовательский ввод в канонический URL проекта Rulate.
    book_id = extract_rulate_book_id(raw)
    if book_id <= 0:
        raise ValueError("Укажи ссылку вида https://tl.rulate.ru/book/150269")
    return f"{BASE_URL}/book/{book_id}"


def parse_rulate_project_html(*, raw_url: str, html_text: str) -> RulateProjectInfo:
    # Извлекает русское название и число уникальных глав из HTML страницы Rulate.
    url = canonical_rulate_book_url(raw_url)
    book_id = extract_rulate_book_id(url)
    try:
        doc = lxml_html.fromstring(html_text or "")
    except Exception as exc:
        raise ValueError(f"Не удалось разобрать страницу Rulate: {exc}") from exc

    title = ""
    for node in doc.xpath("//h1"):
        candidate = " ".join(str(x).strip() for x in node.itertext() if str(x).strip()).strip()
        if candidate:
            title = candidate
            break
    if not title:
        title_nodes = doc.xpath("//title/text()")
        if title_nodes:
            title = str(title_nodes[0] or "").strip()
            title = re.sub(r"\s*[|—-]\s*Rulate.*$", "", title, flags=re.IGNORECASE).strip()
    if not title:
        raise ValueError("На странице Rulate не найдено название книги")

    chapter_ids: set[int] = set()
    href_re = re.compile(rf"(?:https?://tl\.rulate\.ru)?/book/{book_id}/(\d+)/", re.IGNORECASE)
    for href in doc.xpath("//a/@href"):
        match = href_re.search(str(href or ""))
        if match:
            chapter_ids.add(int(match.group(1)))

    from full_cycle_app.rulate.book_snapshot import extract_rulate_bookmark_count_from_html
    return RulateProjectInfo(
        book_id=book_id,
        url=url,
        title_ru=title,
        chapter_count=len(chapter_ids),
        bookmark_count=extract_rulate_bookmark_count_from_html(html_text),
    )


def fetch_rulate_project(raw_url: str, *, timeout_sec: int = 25) -> RulateProjectInfo:
    # Загружает публичную страницу Rulate и возвращает данные для регистрации проекта.
    url = canonical_rulate_book_url(raw_url)
    response = requests.get(
        url,
        timeout=max(5, int(timeout_sec or 25)),
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7",
        },
    )
    response.raise_for_status()
    return parse_rulate_project_html(raw_url=url, html_text=response.text)
