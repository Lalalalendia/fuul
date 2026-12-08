from .rules import (
    annotations,
    hashlib,
    re,
    Counter,
    defaultdict,
    Callable,
    extract_chapter_number_smart,
    performance_profiler,
    _RE_WS,
    _RE_BAD_MARKERS,
    _PREFIX_RICH,
    _RE_AUTHOR_NOTES_MARKER,
    _SPAM_PATTERNS,
    _RE_SPAM_SEARCH,
    _RE_LLM_META,
    _RE_HTML_TAG,
    _RE_ENTITY,
    _RE_MD,
    _RE_MARK,
    HAN_REGEX,
    _RE_HAN,
    _RE_EN,
    TITLE_SPLIT_MARK,
    _RE_SITE_GARBAGE,
    _RE_RECAP_ANCHOR,
    _RE_CTA_QUESTION,
    _RE_IN_CHAPTER_N,
    STRUCTURE_QC_KEYS,
    _norm_ws,
    _sha1_text,
    _median,
    _uniq_str_list,
    _iqr_bounds,
)

from .core import CoreQcServiceMixin
from .structure import StructureQcServiceMixin
from .terminology import TerminologyQcServiceMixin
from .reporting import ReportingQcServiceMixin

class QcService(CoreQcServiceMixin, StructureQcServiceMixin, TerminologyQcServiceMixin, ReportingQcServiceMixin, object):
    pass
