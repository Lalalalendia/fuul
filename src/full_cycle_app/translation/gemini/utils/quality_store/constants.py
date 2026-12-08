from __future__ import annotations

QUALITY_STATUSES = {'pending', 'deterministic_accepted', 'audit_unavailable', 'review_required', 'repair_pending_verify', 'accepted', 'rejected', 'error'}
FINDING_SEVERITIES = {'info', 'warning', 'medium', 'high', 'critical'}
REPAIR_CANDIDATE_STATUSES = {'pending', 'accepted', 'rejected', 'review_required'}
ALIGNMENT_REVIEW_ACTIONS = {'add', 'remove'}
TERM_FORM_DECISIONS = {'accepted', 'rejected'}
