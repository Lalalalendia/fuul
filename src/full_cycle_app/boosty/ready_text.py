from __future__ import annotations

from html import escape

from bs4 import BeautifulSoup, Comment

from full_cycle_app.advertising.block import AD_BLOCK_MARKER
from full_cycle_app.advertising.fragment import _looks_like_ad_block
from full_cycle_app.sources.chapter_titles import extract_chapter_number_smart


def rulate_ready_chapters(rows: list[dict], *, start_chapter_index: int) -> list[dict]:
    """Adapt collected Russian text without mutating original/translation rows."""
    ready = []
    seen = set()
    for ordinal, row in enumerate(rows, start=1):
        title = str(row.get("chapter_title") or "").strip()
        index = int(row.get("chapter_number") or 0)
        if index <= 0:
            index = extract_chapter_number_smart(title) or int(row.get("toc_order") or ordinal)
        if index < int(start_chapter_index):
            continue
        title = title or f"Глава {index}"
        soup = BeautifulSoup(str(row.get("chapter_html") or ""), "html.parser")
        for node in soup.find_all(["script", "style", "noscript", "template"]):
            node.decompose()
        for marker in list(soup.find_all(string=lambda text: isinstance(text, Comment))):
            if AD_BLOCK_MARKER.casefold() in str(marker).casefold():
                following = marker.find_next_sibling()
                if following is not None and following.name in {"div", "table"}:
                    following.decompose()
                marker.extract()
        for table in list(soup.find_all("table")):
            if table.parent is not None and _looks_like_ad_block(str(table)):
                table.decompose()
        heading = soup.find(["h1", "h2", "h3", "h4", "h5", "h6"])
        if heading is not None and (
            heading.get_text(" ", strip=True) == title
            or extract_chapter_number_smart(heading.get_text(" ", strip=True)) == index
        ):
            heading.extract()
        first_paragraph = soup.find("p")
        if first_paragraph is not None and first_paragraph.get_text(" ", strip=True) == title:
            first_paragraph.extract()
        body = soup.get_text("\n", strip=True).strip()
        if not body:
            continue
        if body.startswith(title + "\n"):
            body = body[len(title):].strip()
        if not body:
            continue
        if index in seen:
            raise ValueError(f"В собранной книге повторяется номер главы {index}. Загрузите файл и проверьте нумерацию в предпросмотре.")
        seen.add(index)
        ready.append({
            "chapter_index": index, "chapter_title": title,
            "translated_text": title + "\n\n" + body,
            "translated_html": f"<h2>{escape(title)}</h2>" + str(soup),
            "translated_text_len": len(body), "translation_status": "edited",
        })
    return ready
