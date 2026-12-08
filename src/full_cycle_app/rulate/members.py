from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

from full_cycle_app.common.performance import profiled_page_goto
from full_cycle_app.rulate.constants import BASE_URL

_PERCENT_RE = re.compile(r"\((\d+(?:[.,]\d+)?)\s*%\)")
_SITE_USER_ID_RES = (
    re.compile(r"/user/(\d+)", re.I),
    re.compile(r"/users?/(\d+)", re.I),
    re.compile(r"/profile/(\d+)", re.I),
)
_ROLE_LABELS = {
    "создател": "creator",
    "переводчик": "translator",
    "редактор": "editor",
    "модератор": "moderator",
}


def build_members_url(rulate_book_id: int) -> str:
    return f"{BASE_URL}/book/{int(rulate_book_id)}/members"


def _to_float_percent(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace("%", "").replace(",", ".")
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if number < 0 or number > 100:
        return None
    return round(number, 4)


def _extract_site_user_id(href: str) -> int | None:
    text = str(href or "").strip()
    for pattern in _SITE_USER_ID_RES:
        match = pattern.search(text)
        if not match:
            continue
        try:
            return int(match.group(1))
        except (TypeError, ValueError):
            return None
    return None


def _extract_share(row: dict[str, Any]) -> float | None:
    for item in row.get("inputs") or []:
        value = _to_float_percent(item.get("value"))
        if value is not None:
            return value

    candidates = [str(row.get("text") or "")]
    candidates.extend(str(item.get("text") or "") for item in (row.get("cells") or []) if isinstance(item, dict))
    candidates.extend(str(item.get("text") or "") for item in (row.get("links") or []) if isinstance(item, dict))
    for text in candidates:
        match = _PERCENT_RE.search(text)
        if match:
            return _to_float_percent(match.group(1))
    return None


def _detect_role(row_text: str, cells: list[dict[str, Any]]) -> tuple[str, bool]:
    haystack = " ".join(
        [str(row_text or "")]
        + [str(cell.get("text") or "") for cell in cells]
        + [str(cell.get("html") or "") for cell in cells]
    ).casefold()
    is_creator = "создател" in haystack
    for needle, role in _ROLE_LABELS.items():
        if needle in haystack:
            return role, is_creator
    return "", is_creator


def _row_payloads(page) -> list[dict[str, Any]]:
    rows = page.evaluate(
        r"""
() => {
  const root = document.querySelector("table#people") || document.querySelector("section.span8") || document.body;
  const rows = Array.from(root.querySelectorAll("table tr, tr"));
  return rows.map(tr => ({
    text: (tr.innerText || tr.textContent || "").trim(),
    links: Array.from(tr.querySelectorAll("a[href]")).map(a => ({
      text: (a.textContent || "").trim(), href: a.getAttribute("href") || ""
    })),
    cells: Array.from(tr.querySelectorAll("td")).map(td => ({
      text: (td.innerText || td.textContent || "").trim(),
      html: td.innerHTML || "",
      dataId: td.getAttribute("data-id") || ""
    })),
    inputs: Array.from(tr.querySelectorAll("input")).map(input => ({
      value: input.value || input.getAttribute("value") || "",
      cls: input.className || "",
      onchange: input.getAttribute("onchange") || ""
    }))
  })).filter(row => row.text || row.links.length || row.cells.length);
}
"""
    )
    return [dict(row) for row in (rows or []) if isinstance(row, dict)]


def parse_members_translators(page) -> list[dict[str, Any]]:
    """Parse the Rulate /members table without inventing missing shares.

    The legacy worker normalized unknown shares to 100%. That behavior is unsafe
    for money allocation. Here an absent share remains ``None`` and is persisted
    with ``share_source='unknown'`` until Rulate exposes it or the data is corrected.
    """
    try:
        page.wait_for_timeout(200)
    except Exception:
        pass

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in _row_payloads(page):
        text = str(row.get("text") or "").strip()
        links = [dict(item) for item in (row.get("links") or []) if isinstance(item, dict)]
        cells = [dict(item) for item in (row.get("cells") or []) if isinstance(item, dict)]
        role, is_creator = _detect_role(text, cells)

        site_user_id: int | None = None
        login = ""
        display_name = ""
        profile_url = ""

        for link in links:
            href = str(link.get("href") or "").strip()
            link_text = str(link.get("text") or "").strip()
            extracted = _extract_site_user_id(href)
            if extracted is None:
                continue
            site_user_id = extracted
            login = link_text
            display_name = link_text
            profile_url = urljoin(BASE_URL + "/", href)
            break

        if site_user_id is None:
            for cell in cells:
                raw_id = str(cell.get("dataId") or "").strip()
                if not raw_id:
                    continue
                try:
                    site_user_id = int(raw_id)
                    break
                except ValueError:
                    continue

        if not login:
            for link in links:
                candidate = str(link.get("text") or "").strip()
                if not candidate or "%" in candidate:
                    continue
                if candidate.casefold() in {"модератор", "переводчик", "редактор", "создатель"}:
                    continue
                login = candidate
                display_name = candidate
                href = str(link.get("href") or "").strip()
                if href:
                    profile_url = urljoin(BASE_URL + "/", href)
                break

        if not login:
            for cell in cells:
                candidate = str(cell.get("text") or "").strip()
                if not candidate or "%" in candidate or candidate.isdigit():
                    continue
                if candidate.casefold() in {"модератор", "переводчик", "редактор", "создатель"}:
                    continue
                login = candidate
                display_name = candidate
                break

        if not login:
            continue

        dedupe = (str(site_user_id or ""), login.casefold())
        if dedupe in seen:
            continue
        seen.add(dedupe)
        share = _extract_share(row)
        out.append(
            {
                "site_user_id": site_user_id,
                "login": login,
                "display_name": display_name or login,
                "profile_url": profile_url,
                "share_percent": share,
                "share_source": "site" if share is not None else "unknown",
                "is_creator": bool(is_creator),
                "role": role,
                "raw_label": text,
            }
        )
    return out


def collect_rulate_members_snapshot(page, rulate_book_id: int) -> list[dict[str, Any]]:
    site_book_id = int(rulate_book_id or 0)
    if site_book_id <= 0:
        raise ValueError("Некорректный ID Rulate")
    profiled_page_goto(
        page,
        build_members_url(site_book_id),
        wait_until="domcontentloaded",
        operation="rulate.members",
    )
    try:
        page.wait_for_selector("table#people, section.span8", timeout=7_000)
    except Exception:
        # Some layouts do not keep the legacy #people id. The parser still has
        # a document.body fallback, so let it inspect the loaded page once.
        pass
    members = parse_members_translators(page)
    if not members:
        raise RuntimeError("На странице /members не найдены участники книги; проверьте авторизацию и верстку Rulate")
    return members


__all__ = [
    "build_members_url",
    "collect_rulate_members_snapshot",
    "parse_members_translators",
]
