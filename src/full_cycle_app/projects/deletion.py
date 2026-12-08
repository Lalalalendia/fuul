from __future__ import annotations

from typing import Any

from full_cycle_app.common.activity import activity_registry


def delete_projects_with_optional_backup(
    *,
    project_store,
    backup_manager,
    project_ids: list[int],
    create_backup: bool = True,
) -> dict[str, Any]:
    """Create the safety snapshot and delete projects without any UI dependency."""
    ids = sorted({int(value or 0) for value in project_ids if int(value or 0) > 0})
    if not ids:
        return {"ok": True, "deleted": 0, "project_ids": []}

    backup_name = ""
    if create_backup:
        try:
            with activity_registry.track("backup"):
                info = backup_manager.create_backup(
                    reason="pre_delete_project",
                    skip_if_unchanged=False,
                )
            if info is not None:
                backup_name = str(info.path.name)
        except Exception as exc:
            return {
                "ok": False,
                "kind": "backup",
                "message": str(exc),
                "project_ids": ids,
            }

    try:
        with activity_registry.track("project_delete"):
            deleted = project_store.delete_projects(ids)
    except Exception as exc:
        return {
            "ok": False,
            "kind": "delete",
            "message": str(exc),
            "project_ids": ids,
            "backup_name": backup_name,
        }

    return {
        "ok": True,
        "deleted": int(deleted or 0),
        "project_ids": ids,
        "backup_name": backup_name,
    }
