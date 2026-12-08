from __future__ import annotations

import hashlib
import html
import random

from full_cycle_app.rulate.book_snapshot import normalize_rulate_cover_url, rulate_cover_identity
from full_cycle_app.advertising.policy import advertising_title


BORDER_COLORS = ["#d08770", "#81a1c1", "#b48ead", "#ebcb8b", "#a3be8c", "#bf616a", "#5e81ac", "#8fbcbb"]
AD_BLOCK_MARKER = "FULL_CYCLE_PROJECT_ADS_V1"

TITLE_COLORS = ["#4c566a", "#bf616a", "#a3be8c", "#5e81ac", "#2e3440", "#8fbcbb", "#b48ead", "#d08770"]


def _rng(seed_text: str) -> random.Random:
    # Создаёт deterministic shuffle generator по chapter URL как в старом рекламном модуле.
    digest = hashlib.md5(str(seed_text or "default-seed").encode("utf-8")).hexdigest()
    return random.Random(int(digest[:16], 16))


def _render_cell(project: dict, index: int) -> str:
    # Рендерит одну карточку другого проекта в application-style рекламной таблице.
    title = html.escape(advertising_title(project), quote=True)
    url = html.escape(str(project.get("rulate_url") or ""), quote=True)
    cover = html.escape(normalize_rulate_cover_url(str(project.get("cover_url") or "")), quote=True)
    border = BORDER_COLORS[index % len(BORDER_COLORS)]
    color = TITLE_COLORS[index % len(TITLE_COLORS)]
    image = f'<img src="{cover}" alt="Обложка книги {title}" style="height:87px; width:59px; display:block; margin-bottom:5px; border:2px solid {border};">' if cover else ""
    return f'''<td style="padding:10px; text-align:center; vertical-align:top; border:0;"><div style="width:59px; margin:0 auto;"><a href="{url}">{image}</a><a href="{url}" style="font-size:9px; font-weight:bold; color:{color}; text-decoration:none;">{title}</a></div></td>'''


def build_ad_block(projects: list[dict], *, seed_text: str, limit: int = 4) -> tuple[str, list[dict]]:
    # Выбирает до четырёх других проектов детерминированно и собирает отдельный HTML fragment рекламы.
    # Cover is a hard eligibility rule: text-only cards are no longer emitted even
    # when a caller accidentally passes an unfiltered project list.
    pool: list[dict] = []
    seen_cover_urls: set[str] = set()
    for item in projects:
        if not isinstance(item, dict):
            continue
        if int(item.get("rulate_book_id") or 0) <= 0 or not str(item.get("title_ru") or "").strip():
            continue
        normalized_cover = normalize_rulate_cover_url(str(item.get("cover_url") or ""))
        if not normalized_cover:
            continue
        # The same exact Rulate image URL attached to multiple different books is
        # usually a stale/corrupted opportunistic cover snapshot. Never show the
        # same cover under two different titles in one advertising block.
        cover_key = rulate_cover_identity(normalized_cover)
        if not cover_key or cover_key in seen_cover_urls:
            continue
        seen_cover_urls.add(cover_key)
        prepared = dict(item)
        prepared["cover_url"] = normalized_cover
        pool.append(prepared)
    if not pool:
        return "", []
    rnd = _rng(seed_text)
    rnd.shuffle(pool)
    chosen = pool[:min(max(1, int(limit or 1)), len(pool))]
    cells = "\n".join(_render_cell(project, index) for index, project in enumerate(chosen))
    block = f'''<!-- {AD_BLOCK_MARKER} -->\n<div style="background-color:transparent; color:#333; font-family:Arial, sans-serif; padding:20px; text-align:center;"><table style="width:100%; border-collapse:collapse; margin:0 auto; border:0; border-spacing:0;"><tbody><tr>{cells}</tr></tbody></table></div>'''
    return block, chosen
