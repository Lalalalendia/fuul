from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit


def normalize_source_url(value: str) -> str:
    # Канонизирует web/file source URL. Локальный file:// нужен для импортированных TXT/EPUB.
    text = str(value or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme == "file":
        # Path.as_uri() даёт file:///..., а UNC-пути могут иметь netloc.
        # Для локального source query/fragment не являются частью identity файла.
        path = re.sub(r"/{2,}", "/", parsed.path or "")
        if not path:
            return ""
        if not path.startswith("/"):
            path = f"/{path}"
        return urlunsplit(("file", parsed.netloc, path, "", ""))

    host = (parsed.hostname or "").lower()
    if scheme not in {"http", "https"} or not host:
        return ""
    port = parsed.port
    netloc = host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    bare_host = host[4:] if host.startswith("www.") else host
    if bare_host == "ixdzs8.com":
        match = re.search(r"/read/(\d+)(?:/|$)", path, flags=re.IGNORECASE)
        if match:
            path = f"/read/{match.group(1)}/"
            netloc = "ixdzs8.com"
            scheme = "https"
    return urlunsplit((scheme, netloc, path, parsed.query, ""))


def source_url_identity(value: str) -> str:
    # Возвращает устойчивый ключ URL, считая http/https, www и конечный slash одной книгой.
    normalized = normalize_source_url(value)
    if not normalized:
        return ""
    parsed = urlsplit(normalized)
    if parsed.scheme == "file":
        # В отличие от web URL локальный путь и есть полная устойчивая identity source.
        return normalized
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if path != "/":
        path = path.rstrip("/")
    return f"{host}{path}?{parsed.query}" if parsed.query else f"{host}{path}"
