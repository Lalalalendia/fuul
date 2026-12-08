"""Conservative Rulate HTML chapter structure checks.

The page may contain correct paragraph markup with either editor setting.
Never infer correctness from the editor toggle itself: inspect the extracted
chapter and compare the complete visible text before selecting a fallback.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from bs4 import BeautifulSoup, NavigableString, Tag


_BLOCKS = {
    "p", "div", "li", "blockquote", "section", "article", "pre", "h1", "h2", "h3",
    "h4", "h5", "h6", "tr",
}
_WHITESPACE = re.compile(r"\s+", flags=re.UNICODE)
_HAS_HTML_BREAKS = re.compile(r"</?(?:p|div|br|li|blockquote|section|article|pre|h[1-6]|tr)\b", re.I)


def _paragraphs_from_html(value: str) -> list[str]:
    """Turn DOM block boundaries into paragraphs without inventing breaks at wraps.

    Raw newlines only imply line breaks when text is supplied without HTML
    block formatting (or inside a <pre>).  Otherwise source indentation in
    HTML is not a paragraph boundary.
    """
    soup = BeautifulSoup(value, "html.parser")
    blocks_present = soup.find(_BLOCKS) is not None
    parts: list[str] = []

    def walk(node, *, pre: bool = False) -> None:
        if isinstance(node, NavigableString):
            content = str(node).replace("\xa0", " ")
            if not pre and blocks_present:
                content = _WHITESPACE.sub(" ", content)
            parts.append(content)
            return
        if not isinstance(node, Tag):
            return
        tag = str(node.name or "").lower()
        if tag in {"script", "style", "template"}:
            return
        if tag == "br":
            parts.append("\n")
            return
        if tag in _BLOCKS:
            parts.append("\n")
        for child in node.children:
            walk(child, pre=pre or tag == "pre")
        if tag in _BLOCKS:
            parts.append("\n")

    for node in soup.contents:
        walk(node)
    raw = "".join(parts).replace("\r\n", "\n").replace("\r", "\n")
    return [p for part in re.split(r"\n+", raw) if (p := _WHITESPACE.sub(" ", part).strip())]


@dataclass(frozen=True)
class ChapterStructure:
    html: str
    paragraphs: tuple[str, ...]
    text_compact: str
    text_length: int
    longest_paragraph: int
    suspicious: bool
    reason: str

    @property
    def paragraph_count(self) -> int:
        return len(self.paragraphs)

    @property
    def summary(self) -> str:
        return (
            f"chars={self.text_length}, paragraphs={self.paragraph_count}, "
            f"max_paragraph={self.longest_paragraph}, "
            f"quality={'suspect: ' + self.reason if self.suspicious else 'ok'}"
        )


def inspect_chapter_html(html: str) -> ChapterStructure:
    html = str(html or "").strip()
    paragraphs = tuple(_paragraphs_from_html(html))
    joined = "".join(paragraphs)
    compact = _WHITESPACE.sub("", joined)
    length = len(compact)
    longest = max((len(_WHITESPACE.sub("", part)) for part in paragraphs), default=0)
    reason = ""
    if not length:
        reason = "empty chapter"
    elif length >= 1800 and (len(paragraphs) <= 2 or (longest >= 1600 and longest / length >= 0.75)):
        reason = "long unbroken paragraph"
    elif length >= 1200 and longest >= 1100 and longest / length >= 0.95:
        reason = "almost all text in one paragraph"
    return ChapterStructure(
        html=html,
        paragraphs=paragraphs,
        text_compact=compact,
        text_length=length,
        longest_paragraph=longest,
        suspicious=bool(reason),
        reason=reason,
    )


def same_chapter_text(a: ChapterStructure, b: ChapterStructure) -> bool:
    """Treat different whitespace/paragraph tags as layout only, not missing text.

    Intentionally strict: if the underlying chapter text differs, we cannot
    safely guess which candidate is complete without source evidence.
    """
    return bool(a.text_compact) and a.text_compact == b.text_compact


def ensure_html_paragraph_breaks(html: str) -> str:
    """Preserve raw-text newline layout in QTextBrowser/HTML exports.

    A browser may render bare newlines with CSS ``white-space: pre-line``,
    while Qt's HTML widget collapses the same source whitespace. Only add
    explicit <br> tags when there are *no* existing block/break tags; never
    synthesize boundaries within genuine HTML paragraphs.
    """
    html = str(html or "")
    if _HAS_HTML_BREAKS.search(html) or not re.search(r"[\r\n]", html):
        return html
    return re.sub(r"\r\n|\r|\n+", "<br>", html)
