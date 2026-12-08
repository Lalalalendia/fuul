from __future__ import annotations


def project_translation_in_progress(project: dict) -> bool:
    """Return True while a project is in a live translator preparation/execution phase."""
    stage = str(project.get("stage") or "").strip().lower()
    status = str(project.get("status") or "").strip().lower()
    return stage == "translator" and status in {
        "translation_preparing",
        "glossary_preparing",
        "glossary_running",
        "translation_running",
    }
