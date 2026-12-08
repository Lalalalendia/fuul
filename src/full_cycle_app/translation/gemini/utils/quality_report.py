# -*- coding: utf-8 -*-
import html
import json
import os
from datetime import datetime, timezone
from .atomic_io import atomic_write_json, atomic_write_text
def build_quality_report(quality_store) -> dict:
    # Строит детерминированный project-level quality report из durable SQLite snapshot.
    snapshot = quality_store.build_quality_report_snapshot()
    snapshot['generated_at'] = datetime.now(timezone.utc).isoformat()
    snapshot['schema_version'] = 3
    return snapshot
def _finding_html(finding: dict) -> str:
    # Форматирует один unresolved finding как безопасный HTML-фрагмент без исполнения evidence содержимого.
    evidence = finding.get('evidence')
    evidence_text = json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True) if evidence is not None else ''
    return (
        '<div class="finding">'
        f'<div><strong>{html.escape(str(finding.get("check_code", "")))}</strong> '
        f'<span class="severity">{html.escape(str(finding.get("severity", "")))}</span></div>'
        f'<div>{html.escape(str(finding.get("message", "")))}</div>'
        + (f'<pre>{html.escape(evidence_text)}</pre>' if evidence_text else '')
        + '</div>'
    )
def render_quality_report_html(report: dict) -> str:
    # Рендерит автономный HTML quality report без внешних ресурсов и недетерминированного порядка данных.
    summary = report.get('summary', {})
    chapters = report.get('chapters', [])
    rows = []
    detail_blocks = []
    for chapter in chapters:
        findings = chapter.get('unresolved_findings', [])
        rows.append(
            '<tr>'
            f'<td>{html.escape(str(chapter.get("original_path", "")))}</td>'
            f'<td>{chapter.get("revision_id", "")}</td>'
            f'<td>{html.escape(str(chapter.get("quality_status", "")))}</td>'
            f'<td>{len(findings)}</td>'
            f'<td>{chapter.get("resolved_findings_count", 0)}</td>'
            f'<td>{len(chapter.get("repairs", []))}</td>'
            f'<td>{len(chapter.get("pending_repair_candidates", []))}</td>'
            '</tr>'
        )
        if findings:
            detail_blocks.append(
                f'<section><h3>{html.escape(str(chapter.get("original_path", "")))}</h3>'
                + ''.join(_finding_html(finding) for finding in findings)
                + '</section>'
            )
    status_counts = summary.get('status_counts', {})
    severity_counts = summary.get('unresolved_severity_counts', {})
    return f'''<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Translation Quality Report</title>
<style>
body {{ font-family: sans-serif; margin: 24px; line-height: 1.4; }}
h1, h2, h3 {{ margin-bottom: 8px; }}
.cards {{ display: flex; flex-wrap: wrap; gap: 12px; margin: 16px 0; }}
.card {{ border: 1px solid #bbb; border-radius: 8px; padding: 10px 14px; min-width: 150px; }}
table {{ border-collapse: collapse; width: 100%; margin: 16px 0; }}
th, td {{ border: 1px solid #bbb; padding: 6px 8px; text-align: left; vertical-align: top; }}
.finding {{ border-left: 4px solid #b26a00; padding: 8px 12px; margin: 8px 0; background: rgba(127,127,127,.08); }}
.severity {{ font-size: .9em; opacity: .8; }}
pre {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
</style></head><body>
<h1>Translation Quality Report</h1>
<p>Сформирован: {html.escape(str(report.get('generated_at', '')))}</p>
<div class="cards">
<div class="card"><strong>Итог</strong><br>{html.escape(str(summary.get('overall_status', 'empty')))}</div>
<div class="card"><strong>Глав</strong><br>{summary.get('chapter_count', 0)}</div>
<div class="card"><strong>Quality accepted</strong><br>{summary.get('accepted_count', 0)}</div>
<div class="card"><strong>Только deterministic QA</strong><br>{summary.get('deterministic_accepted_count', 0)}</div>
<div class="card"><strong>Audit unavailable</strong><br>{summary.get('audit_unavailable_count', 0)}</div>
<div class="card"><strong>Review required</strong><br>{summary.get('review_required_count', 0)}</div>
<div class="card"><strong>Rejected</strong><br>{summary.get('rejected_count', 0)}</div>
<div class="card"><strong>Требуют внимания</strong><br>{summary.get('needs_review_count', 0)}</div>
<div class="card"><strong>Repair links</strong><br>{summary.get('repair_count', 0)}</div>
<div class="card"><strong>Repair pending verify</strong><br>{summary.get('pending_repair_candidate_count', 0)}</div>
<div class="card"><strong>Статусы</strong><br>{html.escape(json.dumps(status_counts, ensure_ascii=False, sort_keys=True))}</div>
<div class="card"><strong>Unresolved severity</strong><br>{html.escape(json.dumps(severity_counts, ensure_ascii=False, sort_keys=True))}</div>
</div>
<h2>Последняя revision каждой главы</h2>
<table><thead><tr><th>Глава</th><th>Revision</th><th>Status</th><th>Open findings</th><th>Resolved</th><th>Repairs</th><th>Pending verify</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<h2>Требующие внимания findings</h2>
{''.join(detail_blocks) if detail_blocks else '<p>Неразрешённых findings нет.</p>'}
</body></html>'''
def write_quality_report(quality_store, project_folder: str | None = None) -> tuple[str, str]:
    # Атомарно обновляет JSON и HTML представления quality report рядом с project quality DB.
    folder = project_folder or os.path.dirname(quality_store.db_path)
    os.makedirs(folder, exist_ok=True)
    report = build_quality_report(quality_store)
    json_path = os.path.join(folder, 'translation_quality_report.json')
    html_path = os.path.join(folder, 'translation_quality_report.html')
    atomic_write_json(json_path, report, ensure_ascii=False, indent=2)
    atomic_write_text(html_path, render_quality_report_html(report), encoding='utf-8')
    return json_path, html_path