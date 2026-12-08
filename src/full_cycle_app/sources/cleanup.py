from __future__ import annotations

import re
from urllib.parse import urlparse

_101KKS_HOST = "101kks.com"
_101KKS_TIMESTAMP_RE = re.compile(
    r"^\s*\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?\s*$"
)
_101KKS_AUTHOR_RE = re.compile(r"^\s*作者\s*[：:]\s*\S.*$")
_101KKS_TIMESTAMP_AUTHOR_RE = re.compile(
    r"^\s*\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?\s+作者\s*[：:]\s*\S.*$"
)
_101KKS_TAG_RE = re.compile(r"^[\w\u3400-\u9fff\uF900-\uFAFF·・-]{1,12}$", re.UNICODE)
_101KKS_SENTENCE_PUNCTUATION = frozenset("。！？!?；;，,：:“”‘’（）()【】[]《》〈〉…～~")


def source_host(value: str) -> str:
    """Return a normalized host from a source URL or bare domain."""
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if "://" in text:
        text = urlparse(text).netloc.lower()
    return text.split(":", 1)[0].removeprefix("www.").strip("./ ")


def is_101kks_source(value: str) -> bool:
    """Return True only for the 101kks source domain."""
    host = source_host(value)
    return host == _101KKS_HOST or host.endswith("." + _101KKS_HOST)


def _next_nonempty(lines: list[str], start: int) -> int | None:
    for index in range(max(0, int(start)), len(lines)):
        if lines[index].strip():
            return index
    return None


def _looks_like_101kks_tag(line: str) -> bool:
    text = str(line or "").strip()
    if not text or len(text) > 12:
        return False
    if any(char in _101KKS_SENTENCE_PUNCTUATION for char in text):
        return False
    return bool(_101KKS_TAG_RE.fullmatch(text))


def clean_101kks_source_text(text: str) -> str:
    """Remove only the known leading 101kks timestamp/author/tag boilerplate.

    The cleanup is deliberately anchored to the timestamp + author signature.  If
    that signature is absent, the source text is returned byte-for-byte unchanged.
    This keeps the fallback safe for normal prose that merely happens to start
    with a short line.
    """
    original = str(text or "")
    if not original.strip():
        return original

    normalized = original.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    first = _next_nonempty(lines, 0)
    if first is None:
        return original

    cursor: int
    first_text = lines[first].strip()
    if _101KKS_TIMESTAMP_AUTHOR_RE.fullmatch(first_text):
        cursor = first + 1
    elif _101KKS_TIMESTAMP_RE.fullmatch(first_text):
        author = _next_nonempty(lines, first + 1)
        if author is None or not _101KKS_AUTHOR_RE.fullmatch(lines[author].strip()):
            return original
        cursor = author + 1
    else:
        return original

    # The tag bar is rendered as a run of tiny standalone labels.  Remove only
    # those short non-sentence lines immediately after the timestamp/author block.
    tag_count = 0
    while tag_count < 32:
        index = _next_nonempty(lines, cursor)
        if index is None or not _looks_like_101kks_tag(lines[index]):
            break
        cursor = index + 1
        tag_count += 1

    remainder = "\n".join(lines[cursor:]).lstrip("\n")
    return remainder.strip() if remainder.strip() else ""


def clean_source_text_for_source(source: str, text: str) -> str:
    """Apply source-specific deterministic cleanup without touching other sites."""
    if is_101kks_source(source):
        return clean_101kks_source_text(text)
    return str(text or "")

# Conservative reader-noise cleanup shared by source parsers.  The broad
# site-specific selectors remain owned by each profile; this common subset is
# intentionally limited to conventional ad/script wrappers that should never be
# novel prose.  The reference parser used the same DOM-first idea, with wider
# per-site selectors for ads/google_ads/ad_ families.
COMMON_CHAPTER_REMOVE_CSS: tuple[str, ...] = (
    "script",
    "style",
    "noscript",
    "template",
    ".ads",
    ".ad",
    ".advert",
    ".advertisement",
    "#ad",
    "#ads",
    ".banner",
    "ins.adsbygoogle",
    ".adsbygoogle",
)

_COMMON_NAV_LABELS = frozenset(
    {
        "上一章", "下一章", "上一节", "下一节", "上一節", "下一節",
        "上一页", "下一页", "上页", "下页", "上一頁", "下一頁", "上頁", "下頁",
        "目录", "目錄", "返回目录", "返回目錄", "章节目录", "章節目錄",
        "加入书签", "加入書籤", "收藏本章", "回到顶部", "回到頂部",
        "首页", "首頁", "书页", "書頁",
    }
)
_COMMON_DOMAIN_RE = re.compile(
    r"(?i)(?:https?://|www\.)|(?:[a-z0-9][a-z0-9-]{1,62}\.)+(?:com|net|org|cc|tw|cn|com\.cn|net\.cn)\b"
)
_COMMON_URL_ONLY_RE = re.compile(
    r"(?i)^\s*(?:https?://\S+|www\.\S+|(?:[a-z0-9][a-z0-9-]{1,62}\.)+(?:com|net|org|cc|tw|cn)(?:/\S*)?)\s*$"
)
_COMMON_SITE_LINE_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"^\s*(?:请|請).{0,18}(?:收藏|记住|記住|牢记|牢記).{0,24}(?:本站|本网站|本網站|网址|網址|域名|书签|書籤).{0,100}$",
        r"^\s*(?:本站|本书|本書).{0,30}(?:首发|首發|最新网址|最新網址|最新域名|无弹窗|無彈窗|免费阅读|免費閱讀|阅读地址|閱讀地址).{0,100}$",
        r"^\s*(?:最新网址|最新網址|最新域名|备用网址|備用網址|备用域名|備用域名).{0,120}$",
        r"^\s*(?:手机用户|手機用戶|移动用户|移動用戶).{0,60}(?:浏览|瀏覽|阅读|閱讀|访问|訪問).{0,80}$",
        r"^\s*(?:本章未完|本章未完結|本章未完结).{0,80}(?:下一页|下一頁|继续阅读|繼續閱讀).{0,80}$",
        r"^\s*(?:推荐地址|推薦地址|阅读地址|閱讀地址)\s*[:：]?.{0,30}(?:https?://|www\.|[a-z0-9-]+\.(?:com|net|org|cc|tw|cn)).{0,80}$",
        r"^\s*(?:温馨提示|溫馨提示)\s*[:：].{0,100}(?:本站|网站|網站|阅读|閱讀|收藏|域名|书签|書籤).{0,80}$",
        r"^\s*(?:章节错误|章節錯誤|章节报错|章節報錯|章节举报|章節舉報)\s*[:：]?\s*$",
    )
)
_COMMON_INLINE_PROMO_MARKERS = (
    "请收藏本站", "請收藏本站", "请记住本站", "請記住本站",
    "记住本站域名", "記住本站域名", "本书首发", "本書首發",
    "最新网址", "最新網址", "最新域名",
)
_COMMON_PROSE_END_CHARS = frozenset("。！？!?…」』”’）)】]")


def merge_chapter_remove_css(values) -> list[str]:
    """Merge safe common noise selectors with a profile list, preserving order."""
    raw = [values] if isinstance(values, str) else list(values or [])
    out: list[str] = []
    seen: set[str] = set()
    for value in [*COMMON_CHAPTER_REMOVE_CSS, *raw]:
        item = str(value or "").strip()
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _common_reader_line_is_noise(line: str) -> bool:
    value = str(line or "").strip()
    if not value:
        return False
    compact = re.sub(r"\s+", "", value)
    if compact in _COMMON_NAV_LABELS:
        return True
    if _COMMON_URL_ONLY_RE.fullmatch(value):
        return True
    # Site chrome lines are expected to be short.  This length cap is an
    # additional guard against deleting a narrative paragraph that happens to
    # mention a website or bookmark.
    if len(value) <= 220 and any(pattern.fullmatch(value) for pattern in _COMMON_SITE_LINE_PATTERNS):
        return True
    return False


def _strip_common_inline_promo_tail(line: str) -> str:
    """Remove only a strong site-promo suffix attached after finished prose."""
    value = str(line or "").rstrip()
    best: int | None = None
    for marker in _COMMON_INLINE_PROMO_MARKERS:
        pos = value.find(marker)
        if pos <= 0:
            continue
        prefix = value[:pos].rstrip()
        tail = value[pos:].strip()
        if not prefix or prefix[-1] not in _COMMON_PROSE_END_CHARS:
            continue
        if not (_common_reader_line_is_noise(tail) or _COMMON_DOMAIN_RE.search(tail)):
            continue
        if best is None or pos < best:
            best = pos
    return value[:best].rstrip() if best is not None else value


def clean_common_source_reader_text(text: str) -> str:
    """Drop generic reader chrome while preserving ordinary prose fail-closed.

    This layer intentionally doesn't contain broad keywords such as "最新" or
    "广告" by themselves.  A line must be an exact navigation label, URL-only,
    or carry a strong website/bookmark/domain signature. Site-specific cleaners
    remain authoritative for more aggressive rules.
    """
    original = str(text or "")
    if not original:
        return original
    normalized = original.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    blank_pending = False
    for raw_line in normalized.split("\n"):
        line = raw_line.strip()
        if not line:
            blank_pending = bool(out)
            continue
        if _common_reader_line_is_noise(line):
            continue
        line = _strip_common_inline_promo_tail(line)
        if not line or _common_reader_line_is_noise(line):
            continue
        if blank_pending and out and out[-1] != "":
            out.append("")
        blank_pending = False
        out.append(line)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out).strip()
