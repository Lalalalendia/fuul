from __future__ import annotations

from bs4 import BeautifulSoup

from full_cycle_app.sources.chapter_titles import extract_chapter_number_smart, normalize_translated_chapter_title



def text_to_html(text: str) -> str:
    # Преобразует plain text в compatible paragraph/br HTML без UI-зависимостей.
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    html_parts = []
    for part in normalized.split("\n\n"):
        part = part.strip("\n")
        if not part.strip():
            continue
        escaped = part.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br />\n")
        html_parts.append(f"<p>{escaped}</p>")
    return "\n".join(html_parts) if html_parts else "<p></p>"

def extract_title_and_body(chapter_index: int, translated_html: str, translated_text: str) -> tuple[str, str]:
    # Извлекает русский заголовок и отделяет его от CKEditor body перед публикацией.
    html = str(translated_html or "")
    if html.strip():
        soup = BeautifulSoup(html, "html.parser")
        root = soup.body or soup
        heading = root.find(["h1", "h2", "h3", "h4", "h5", "h6"])
        if heading is not None:
            title = heading.get_text(" ", strip=True)
            if title:
                heading.extract()
                body_html = "".join(str(node) for node in root.contents).strip()
                return title, body_html or text_to_html(translated_text)
        first_paragraph = root.find("p")
        if first_paragraph is not None:
            title = first_paragraph.get_text(" ", strip=True)
            if extract_chapter_number_smart(title) is not None:
                first_paragraph.extract()
                body_html = "".join(str(node) for node in root.contents).strip()
                return title, body_html or text_to_html(translated_text)
    lines = [line.strip() for line in str(translated_text or "").splitlines() if line.strip()]
    if lines and extract_chapter_number_smart(lines[0]) is not None:
        title = lines[0]
        body_text = "\n".join(lines[1:]).strip()
        return title, text_to_html(body_text)
    return f"Глава {int(chapter_index or 0)}", html.strip() or text_to_html(translated_text)


def prepare_chapter_for_publish(row: dict) -> dict:
    # Превращает DB translation в existing chapter dict с HTML-телом и русским Rulate title.
    index = int(row.get("chapter_index") or 0)
    translated_html = str(row.get("translated_html") or "")
    translated_text = str(row.get("translated_text") or "")
    title, body_html = extract_title_and_body(index, translated_html, translated_text)
    source_number = extract_chapter_number_smart(str(row.get("chapter_title") or ""))
    title = normalize_translated_chapter_title(title, expected_number=source_number)
    return {
        "num": index,
        "title": title,
        "text": translated_text,
        "html": body_html,
        # A chapter can already exist remotely after a previous publish attempt
        # failed during edit/save verification.  Keep that identity in the
        # prepared payload so a later run resumes the existing Rulate chapter
        # instead of creating a duplicate.
        "rulate_chapter_id": max(0, int(row.get("rulate_chapter_id") or 0)),
    }
