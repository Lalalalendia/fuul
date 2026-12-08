from __future__ import annotations
from typing import Any, NotRequired, TypedDict
class AccountRow(TypedDict, total=False):
    id: int
    login: str
    site_user_id: int
    account_url: str
    user_agent: str
    ads_pool_mode: str
    ads_new_min_book_id: int
    auth_status: str
    created_at: str
    updated_at: str
class ProjectRow(TypedDict, total=False):
    id: int
    account_id: int
    rulate_book_id: int
    rulate_url: str
    title_ru: str
    ad_title: str
    ads_is_new: int
    ads_new_excluded: int
    lifecycle_status: str
    stage: str
    status: str
    last_error: str
    cover_url: str
    rulate_chapter_count: int
    rulate_local_total_count: int
    rulate_synced_chapter_count: int
    source_chapter_count: int
    translated_chapter_count: int
    delayed_chapter_count: int
    delayed_until: str
    source_domain_display: str
    source_url_display: str
class ProjectSourceRow(TypedDict, total=False):
    id: int
    project_id: int
    source_url: str
    source_domain: str
    source_title: str
    source_type: str
    created_at: str
    updated_at: str
class SourceChapterRow(TypedDict, total=False):
    id: int
    project_source_id: int
    chapter_index: int
    chapter_title: str
    chapter_url: str
    source_text: str
    normalized_source_text: str
    normalization_status: str
    normalization_meta_json: str
    normalized_at: str
    edited_source_text: str
    translated_html: str
    translated_text: str
    translation_status: str
    translation_error: str
    publish_status: str
    publish_error: str
    rulate_chapter_id: int
    translation_revision_id: int
class RulateChapterRow(TypedDict, total=False):
    id: int
    project_id: int
    rulate_chapter_id: int
    chapter_index: int
    chapter_title: str
    chapter_url: str
    chapter_html: str
    text_status: str
class AutomationRunRow(TypedDict, total=False):
    id: int
    status: str
    current_stage: str
    current_project_id: int
    current_chapter_index: int
    plan_json: str
    last_error: str
    created_at: str
    updated_at: str
    finished_at: str
class FullSyncRunRow(TypedDict, total=False):
    id: int
    account_id: int
    status: str
    current_stage: str
    stage_index: int
    options_json: str
    last_error: str
    created_at: str
    updated_at: str
    finished_at: str
JsonDict = dict[str, Any]
__all__ = [
    "AccountRow",
    "AutomationRunRow",
    "FullSyncRunRow",
    "JsonDict",
    "ProjectRow",
    "ProjectSourceRow",
    "RulateChapterRow",
    "SourceChapterRow",
]
