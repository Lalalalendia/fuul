"""Safe, dependency-free Erolate identifiers, matching and advertising content."""
from __future__ import annotations

from difflib import SequenceMatcher
from hashlib import sha256
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

from full_cycle_app.advertising.block import _render_cell, _rng

EROLATE_HOST = "erolate.org"
EROLATE_REF_ID = 326  # User-specified fixed referral ID. Never modify per book.
NOTICE_MARKER = "FULL_CYCLE_EROLATE_MOVE_V1"
_BOOK_PATH = re.compile(r"^/book/(\d+)(?:/|$)", re.IGNORECASE)
_USER_PATH = re.compile(r"^/users/(\d+)(?:/(?:stat)?)?/?$", re.IGNORECASE)


def parse_erolate_account_url(url: str) -> int:
    parts = urlsplit(str(url or "").strip())
    if parts.scheme != "https" or parts.netloc.casefold() != EROLATE_HOST:
        raise ValueError("Укажите https://erolate.org/users/<id>/stat")
    matched = _USER_PATH.fullmatch(parts.path)
    if not matched or int(matched.group(1)) <= 0:
        raise ValueError("Некорректный Erolate User ID")
    return int(matched.group(1))


def erolate_stat_url(user_id: int) -> str:
    value = int(user_id or 0)
    if value <= 0:
        raise ValueError("Некорректный Erolate User ID")
    return f"https://erolate.org/users/{value}/stat"


def erolate_book_url(book_id: int) -> str:
    value = int(book_id or 0)
    if value <= 0:
        raise ValueError("Некорректный Erolate book ID")
    return f"https://erolate.org/book/{value}/?ref={EROLATE_REF_ID}"


def parse_erolate_book_id(url: str) -> int:
    absolute = urljoin("https://erolate.org/", str(url or "").strip())
    parts = urlsplit(absolute)
    if parts.scheme != "https" or parts.netloc.casefold() != EROLATE_HOST:
        return 0
    match = _BOOK_PATH.match(parts.path)
    return int(match.group(1)) if match and int(match.group(1)) > 0 else 0


def normalize_erolate_records(records: list[dict]) -> list[dict]:
    """Keep one canonical book per ID; never accept links to different domains."""
    found = []
    used = set()
    for row in records or []:
        if not isinstance(row, dict):
            continue
        book_id = parse_erolate_book_id(str(row.get("href") or ""))
        title = re.sub(r"\s+", " ", str(row.get("title") or "")).strip()
        # Statistics often have "Original / Russian" with the right title used on Rulate.
        if " / " in title:
            title = title.split(" / ", 1)[-1].strip()
        if book_id <= 0 or not title or book_id in used:
            continue
        used.add(book_id)
        found.append({"book_id": book_id, "title": title, "url": erolate_book_url(book_id)})
    return found


def normalized_title(title: str) -> str:
    value = unicodedata.normalize("NFKC", str(title or "")).casefold().replace("ё", "е")
    value = re.sub(r"[^\w]+", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


def confident_matches(rulate_books: list[dict], erolate_books: list[dict], *, used_remote_ids: set[int] | None = None) -> list[dict]:
    """Conservative one-to-one auto matching: exact or unique strongly similar titles.

    Ambiguous duplicates and near-ties require explicit manual resolution.
    """
    unavailable = set(used_remote_ids or ())
    pool = [(int(b["book_id"]), normalized_title(b["title"])) for b in erolate_books if int(b.get("book_id") or 0) > 0]
    candidates = []
    for book in rulate_books:
        project_id = int(book.get("id") or 0)
        title = normalized_title(book.get("title_ru") or "")
        if not project_id or len(title) < 4:
            continue
        ranked = sorted(
            ((SequenceMatcher(None, title, other).ratio(), book_id) for book_id, other in pool if book_id not in unavailable and other),
            key=lambda x: (-x[0], x[1]),
        )
        if not ranked:
            continue
        score, best_id = ranked[0]
        second_score = ranked[1][0] if len(ranked) > 1 else 0
        if score < 0.93 or second_score >= score - 0.09:
            continue
        candidates.append((score, project_id, best_id))
    # Two local books competing for a single remote book are both left for review.
    counts: dict[int, int] = {}
    for _score, _project_id, book_id in candidates:
        counts[book_id] = counts.get(book_id, 0) + 1
    return [
        {"project_id": project_id, "erolate_book_id": book_id, "confidence": round(score, 3)}
        for score, project_id, book_id in sorted(candidates, key=lambda x: x[1])
        if counts[book_id] == 1
    ]


def build_migration_notice(
    current_book: dict, matched_pool: list[dict], *, max_books: int = 4,
    seed_text: str = "",
) -> tuple[str, list[int]]:
    """Render up to four Erolate links with the ordinary Rulate ad-card layout.

    Only explicitly matched books enter the pool.  The owner is always the
    first card, and the other three rotate deterministically per chapter.
    Covers come from matched Rulate book metadata; a missing cover shows a
    text card rather than silently dropping a confirmed migration link.
    """
    current_id = int(current_book.get("book_id") or 0)
    if current_id <= 0:
        raise ValueError("Для этой книги нет сопоставления с Erolate")
    limit = min(4, max(1, int(max_books)))
    pool = {
        int(book["book_id"]): dict(book)
        for book in matched_pool
        if int(book.get("book_id") or 0) > 0 and str(book.get("title") or "").strip()
    }
    if current_id not in pool:
        raise ValueError("Сопоставленная книга отсутствует в рекламном пуле")
    others = [pool[bid] for bid in sorted(pool) if bid != current_id]
    _rng(seed_text or str(current_id)).shuffle(others)
    chosen = [pool[current_id], *others[:limit-1]]
    card_items = [
        {
            "title_ru": book["title"],
            "rulate_url": erolate_book_url(int(book["book_id"])),
            "cover_url": book.get("cover_url") or "",
        }
        for book in chosen
    ]
    cells = "".join(_render_cell(book, index) for index, book in enumerate(card_items))
    content = (
        f'<!-- {NOTICE_MARKER} -->'
        f'<div data-fca-erolate-migration="{NOTICE_MARKER}" '
        'style="background-color:transparent; color:#333; font-family:Arial,sans-serif; '
        'padding:20px; text-align:center;">'
        '<p><strong>Переводы переехали на Erolate</strong></p>'
        '<table style="width:100%; border-collapse:collapse; margin:0 auto; '
        'border:0; border-spacing:0;"><tbody><tr>'
        + cells + '</tr></tbody></table></div>'
    )
    return content, [int(book["book_id"]) for book in chosen]


def notice_hash(html: str) -> str:
    return sha256(str(html or "").encode("utf-8")).hexdigest()


def select_target_chapters(chapters: list[dict], mode: str) -> list[dict]:
    """Select one or all existing remote chapters; never modify access flags."""
    choices = list(chapters or [])
    if mode not in {"first_free", "last_free", "first_all", "last_all", "all_chapters"}:
        raise ValueError("Некорректный режим выбора глав")
    if mode == "all_chapters":
        # Explicit all-chapters mode also includes paid and delayed chapters.
        selected = choices
    elif mode.endswith("_free"):
        selected = [r for r in choices if not bool(int(r.get("is_paid") or 0))
                    and not bool(int(r.get("is_delayed") or 0))]
    else:
        selected = [r for r in choices if not bool(int(r.get("is_delayed") or 0))]
    if not selected:
        raise ValueError("Не найдены подходящие существующие главы Rulate")
    if mode == "all_chapters":
        return [dict(r) for r in selected]
    return [dict(selected[0] if mode.startswith("first") else selected[-1])]


def select_target_chapter(chapters: list[dict], mode: str) -> dict:
    """Backwards compatible single-chapter selection."""
    result = select_target_chapters(chapters, mode)
    if len(result) != 1:
        raise ValueError("Для этого режима требуется выбрать одну главу")
    return result[0]
