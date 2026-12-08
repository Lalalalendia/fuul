import os
import re
import sys
from pathlib import Path


def _resolve_app_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # .../src/full_cycle_app/sources/parsers/constants.py -> full_cycle_app package root
    return Path(__file__).resolve().parents[2]


_BASE_DIR = _resolve_app_base_dir()

PARSER_TITLE = "P3 Парсер"
CONFIG_PATH = str(_BASE_DIR / "resources" / "source_parser" / "config_lxml_parser.json")
UPDATES_URL = "https://disk.yandex.ru/d/e_20URAvj8gyiw"

CONVERTED_DIR = str(_BASE_DIR / "converted_inputs")
TITLE_SPLIT_MARK = "⟦TSPLIT⟧"
RENAME_SOURCE_HTML_DEFAULT = True

HIDE_CLASS_RE = re.compile(r"(?:^|\s)(hide|hidden|d-none|sr-only|visually-hidden)(?:\s|$)", re.I)

HAN_CHARS_PATTERN = (
    r'['
    r'\u4E00-\u9FFF'          # основной блок
    r'\u3400-\u4DBF'          # Extension A
    r'\uF900-\uFAFF'          # Compatibility Ideographs (важно добавить)
    r'\U00020000-\U0002A6DF'  # Extension B
    r'\U0002A700-\U0002B73F'  # Extension C
    r'\U0002B740-\U0002B81F'  # Extension D
    r'\U0002B820-\U0002CEAF'  # Extension E
    r'\U0002CEB0-\U0002EBEF'  # Extension F
    r'\U00030000-\U0003134F'  # Extension G
    r']'
)

CHAPTER_HEADER_RE = re.compile(
    r"(?i)^\s*(?:#{1,6}\s*)?глава\s+(\d+)\s*([:\-–—\.\)])\s*(.+?)\s*$"
)
SEP_RE = re.compile(r"^\s*={10,}\s*$")  # опционально, если есть разделители


_RE_PUNCT_FOR_HASH = re.compile(r"[\W_]+", re.UNICODE)
_RE_WS_HEAVY = re.compile(r"[ 	\u00A0]+", re.UNICODE)

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

_RE_PUNCT_LINE = re.compile(r"[\W_]+", re.UNICODE)

_WRAPPER_PAIRS: tuple[tuple[str, str], ...] = (
    ("【", "】"),
    ("[", "]"),
    ("(", ")"),
    ("「", "」"),
    ("『", "』"),
    ("《", "》"),
    ("〈", "〉"),
    ("{", "}"),
)

_CHUNK_CUT_RE = re.compile(r"[.:!?\n\r]|—|–|-", re.UNICODE)
