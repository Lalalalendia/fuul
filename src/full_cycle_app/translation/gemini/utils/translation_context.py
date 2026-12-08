# -*- coding: utf-8 -*-
import json
from bs4 import BeautifulSoup, Comment
from .language_tools import GlossaryRegexService, LanguageDetector
from .chapter_context import detect_glossary_context_conflicts, format_chapter_context_block
from .glossary_enforcement import infer_enforcement
def _visible_text_nodes(html_content: str) -> list[str]:
    # Reuses the unified source snapshot so glossary matching does not parse the same chapter again.
    if not html_content:
        return []
    from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_source_chapter
    return list(prepare_source_chapter(html_content).visible_text_nodes)
def _normalize_glossary(glossary) -> dict:
    # Приводит list/dict glossary к единому словарю source key -> canonical data.
    if isinstance(glossary, list):
        return {item['original']: item for item in glossary if isinstance(item, dict) and item.get('original')}
    if isinstance(glossary, dict):
        return glossary
    return {}
def _context_glossary_authority(context_manager) -> dict:
    # Возвращает явный authority status либо совместимо выводит его из legacy context manager.
    authority = getattr(context_manager, 'glossary_authority', None)
    if not isinstance(authority, dict):
        authority = getattr(context_manager, 'glossary_authority_status', None)
    if isinstance(authority, dict) and authority.get('status'):
        return dict(authority)
    if isinstance(authority, str) and authority:
        return {'status': authority, 'source': 'legacy_status'}
    glossary = _normalize_glossary(getattr(context_manager, 'global_glossary', {}))
    return {'status': 'READY' if glossary else 'EMPTY_EXPECTED', 'entry_count': len(glossary), 'source': 'legacy_context'}
def _effective_glossary(context_manager, current_chapters_list=None) -> dict:
    # Применяет glossary только при READY authority и затем учитывает chapter-scoped versioning.
    authority = _context_glossary_authority(context_manager)
    if authority.get('status') not in {'READY', 'READY_WITH_WARNINGS'}:
        return {}
    base_glossary = _normalize_glossary(getattr(context_manager, 'global_glossary', {}))
    apply_versioning = getattr(context_manager, '_apply_versioning', None)
    effective = _normalize_glossary(apply_versioning(base_glossary, current_chapters_list)) if callable(apply_versioning) else base_glossary
    unresolved = set(authority.get('unresolved_target_keys') or [])
    return {key: value for key, value in effective.items() if key not in unresolved}
def _entry(original: str, data, authority: str | None = None) -> dict | None:
    # Создает компактную context-entry только для записей с реальным canonical target.
    if isinstance(data, dict):
        target = str(data.get('rus', '')).strip()
        note = str(data.get('note', '')).strip()
    else:
        target = str(data).strip() if data is not None else ''
        note = ''
    if not target:
        return None
    effective_authority = str(authority or (data.get('authority') if isinstance(data, dict) else '') or 'required')
    enforcement = infer_enforcement(
        original,
        target,
        note,
        data.get('provenance') if isinstance(data, dict) and isinstance(data.get('provenance'), dict) else {},
        explicit=str(data.get('enforcement') or '') if isinstance(data, dict) else '',
    )
    result = {'s': original, 't': target, 'authority': effective_authority, 'enforcement': enforcement}
    if note:
        result['i'] = note
    if isinstance(data, dict):
        result['scope'] = str(data.get('scope') or ('project' if effective_authority == 'required' else 'global'))
        if isinstance(data.get('provenance'), dict):
            result['provenance'] = dict(data['provenance'])
    return result
def _prompt_entry(entry: dict) -> dict:
    # Удаляет internal provenance из model-facing binding, сохраняя только переводческий контракт.
    return {key: entry[key] for key in ('s', 't', 'authority', 'enforcement', 'i', 'conflict_fields') if key in entry}
def _is_entity_data(data) -> bool:
    # Распознаёт project-local person/name entries, для которых literal repetition нельзя требовать в каждом target slot.
    note = str(data.get('note') or '').casefold() if isinstance(data, dict) else ''
    return any(marker in note for marker in ('персонаж', 'псевдоним', 'имя;', 'божество', 'type=person', 'type=alias'))
def _chapter_context_snapshots(context_manager, current_chapters_list=None) -> list[dict]:
    # Selects only frozen snapshots for the exact chapter scope of the current translation request.
    if not bool(getattr(context_manager, 'chapter_context_enabled', False)):
        return []
    context_map = getattr(context_manager, 'chapter_context_data', {})
    if not isinstance(context_map, dict):
        return []
    result = []
    for chapter in current_chapters_list or ():
        normalized = str(chapter or '').replace('\\', '/')
        snapshot = context_map.get(normalized)
        if isinstance(snapshot, dict):
            result.append(dict(snapshot))
    return result

def _chapter_context_conflicts(context_manager, chapter_contexts: list[dict]) -> list[dict]:
    # Recomputes conflicts against chapter-scoped effective glossary; registry remains diagnostics only.
    result = []
    for snapshot in chapter_contexts or ():
        if not isinstance(snapshot, dict):
            continue
        chapter_path = str(snapshot.get('chapter_path') or '').replace('\\', '/')
        effective = _effective_glossary(context_manager, [chapter_path] if chapter_path else None)
        result.extend(
            detect_glossary_context_conflicts(snapshot, effective, chapter_path=chapter_path)
        )
    return result

def _prompt_conflict(conflict: dict) -> dict:
    # Keeps the model-facing conflict compact and excludes internal persistence metadata.
    glossary = []
    for item in conflict.get('glossary_evidence') or ():
        if not isinstance(item, dict):
            continue
        glossary.append({
            's': str(item.get('source_term') or ''),
            't': str(item.get('target') or ''),
            'claim': str(item.get('glossary_value') or ''),
            'authority': str(item.get('authority') or 'required'),
        })
    return {
        'chapter': str(conflict.get('chapter_path') or ''),
        'entity': str(conflict.get('entity_source_name') or ''),
        'field': str(conflict.get('field') or ''),
        'chapter_context_claim': str(conflict.get('context_value') or ''),
        'chapter_context_text': str(conflict.get('context_text') or ''),
        'glossary_claims': glossary,
        'status': 'UNRESOLVED',
    }

def _compile_translation_context_uncached(context_manager, source_html: str, current_chapters_list=None, advisory_limit: int = 24) -> dict:
    # Делит exact source matches на project REQUIRED и cross-project ADVISORY bindings.
    authority = _context_glossary_authority(context_manager)
    authority_status = str(authority.get('status') or 'EMPTY_EXPECTED')
    effective = _effective_glossary(context_manager, current_chapters_list)
    chapter_contexts = _chapter_context_snapshots(context_manager, current_chapters_list)
    if authority_status not in {'READY', 'READY_WITH_WARNINGS'} or not effective:
        return {
            'required': [], 'session': [], 'advisory': [], 'entity_catalog': [], 'authority_status': authority_status,
            'authority': authority, 'chapter_contexts': chapter_contexts, 'context_conflicts': [],
        }
    text_nodes = _visible_text_nodes(source_html)
    regex_service = getattr(context_manager, 'regex_service', None)
    if regex_service is None or not set(effective).issubset(getattr(regex_service, 'source_keys', frozenset())):
        regex_service = GlossaryRegexService(effective)
    matched_keys = regex_service.find_exact_matches_in_nodes(text_nodes).intersection(effective)
    required, session, advisory = [], [], []
    for original in sorted(matched_keys, key=lambda item: (item.casefold(), item)):
        data = effective[original]
        binding_authority = str(data.get('authority') or 'required') if isinstance(data, dict) else 'required'
        entry = _entry(original, data, binding_authority)
        if not entry:
            continue
        if binding_authority == 'advisory':
            advisory.append(entry)
        elif binding_authority == 'session_canonical':
            session.append(entry)
        else:
            required.append(entry)
    if advisory_limit >= 0:
        advisory = advisory[:advisory_limit]
    entity_catalog = [
        entry for original, data in effective.items()
        if isinstance(data, dict) and str(data.get('authority') or 'required') != 'advisory' and _is_entity_data(data)
        if (entry := _entry(original, data, 'required'))
    ]
    context_conflicts = _chapter_context_conflicts(context_manager, chapter_contexts)
    conflicted_terms = {
        str(item.get('source_term') or '')
        for conflict in context_conflicts
        for item in (conflict.get('glossary_evidence') or ())
        if isinstance(item, dict) and str(item.get('source_term') or '')
    }
    if conflicted_terms:
        for entry in required + session + advisory:
            if str(entry.get('s') or '') in conflicted_terms:
                entry['conflict_fields'] = ['gender_or_grammar']
    return {
        'required': required, 'session': session, 'advisory': advisory, 'entity_catalog': entity_catalog,
        'authority_status': authority_status, 'authority': authority, 'chapter_contexts': chapter_contexts,
        'context_conflicts': context_conflicts,
    }
def compile_translation_context(context_manager, source_html: str, current_chapters_list=None, advisory_limit: int = 24) -> dict:
    # Reuses one compiled glossary context; the uncached builder remains the find_exact_matches_in_nodes hot path shared by every consumer.
    from full_cycle_app.translation.gemini.core.prepared_chapter import glossary_context_dict
    return glossary_context_dict(context_manager, source_html, current_chapters_list, advisory_limit=advisory_limit)

def format_translation_context(compiled: dict) -> str:
    # Форматирует project REQUIRED и cross-project ADVISORY bindings с разной силой контракта.
    required = compiled.get('required', [])
    session = compiled.get('session', [])
    advisory = compiled.get('advisory', [])
    chapter_contexts = compiled.get('chapter_contexts', [])
    context_conflicts = compiled.get('context_conflicts', [])
    authority_status = str(compiled.get('authority_status') or 'EMPTY_EXPECTED')
    if not required and not session and not advisory and not chapter_contexts:
        return ''
    lines = []
    if required or session or advisory:
        lines.extend([
            '### TRANSLATION CONTEXT AUTHORITY',
            f'GLOSSARY_STATUS: {authority_status}',
        ])
    if required:
        required_instruction = (
            'REQUIRED_BINDINGS are project-local lexical decisions. Obey each binding according to its enforcement class: '
            'strict = use the canonical lexical anchor (grammatical inflection is allowed; synonym/name substitution is not); '
            'lexical_family = preserve the same canonical lexical family, including natural Russian derivation such as noun↔adjective when meaning is unchanged; '
            'flexible = prefer the listed wording for consistency, but natural synonym/coreference variation is allowed and is not a hard per-occurrence contract.'
        )
        if any(
            _is_entity_data({'note': entry.get('i', '')})
            and len(str(entry.get('s') or '').strip()) == 1
            and LanguageDetector.is_cjk_text(str(entry.get('s') or ''))
            for entry in required
        ):
            required_instruction += (
                ' Exception: a one-character CJK entity key is context-sensitive. Apply its canonical name only when that occurrence clearly denotes the named entity; '
                'do not force the entity reading when the same glyph is used as a common lexical morpheme or inside a compound phrase.'
            )
        lines.extend([
            required_instruction,
            '```json',
            json.dumps({'REQUIRED_BINDINGS': [_prompt_entry(entry) for entry in required]}, ensure_ascii=False, indent=2),
            '```',
        ])
    if session:
        lines.extend([
            'SESSION_BINDINGS are canonical only for this translation session. They were reduced from the same source-grounded semantic preflight that built chapter memory. Use them consistently across parallel chapters; permanent REQUIRED_BINDINGS override them if a conflict exists.',
            '```json',
            json.dumps({'SESSION_BINDINGS': [_prompt_entry(entry) for entry in session]}, ensure_ascii=False, indent=2),
            '```',
        ])
    if advisory:
        lines.extend([
            'ADVISORY_BINDINGS come from other enabled projects. Use them only when the current source context clearly has the same meaning; they never override the source or project-local bindings.',
            '```json',
            json.dumps({'ADVISORY_BINDINGS': [_prompt_entry(entry) for entry in advisory]}, ensure_ascii=False, indent=2),
            '```',
        ])
    if context_conflicts:
        lines.extend([
            '### UNRESOLVED GLOSSARY / CHAPTER-CONTEXT CONFLICTS',
            'The application detected conflicting entity metadata. Do NOT guess a permanent canonical resolution and do NOT rewrite the glossary. '
            'For the cited chapter, SOURCE text is authoritative for local identity/grammar evidence. Keep glossary target spellings as lexical bindings, '
            'but do not propagate a conflicted gender/identity note as a fact. If the source itself is ambiguous, preserve that ambiguity.',
            '```json',
            json.dumps({'CONFLICTS': [_prompt_conflict(item) for item in context_conflicts]}, ensure_ascii=False, indent=2),
            '```',
        ])
    chapter_block = format_chapter_context_block(chapter_contexts)
    if chapter_block:
        if lines:
            lines.append('')
        lines.append(chapter_block)
    return '\n'.join(lines)
def format_batch_translation_context(context_manager, source_documents: list[dict]) -> str:
    # Форматирует только chapter contexts с exact bindings и не добавляет пустой glossary block.
    sections = []
    for index, document in enumerate(source_documents):
        chapter = document.get('chapter', '')
        compiled = compile_translation_context(context_manager, document.get('html', ''), [chapter] if chapter else None)
        formatted = format_translation_context(compiled)
        if formatted:
            sections.append(f'### BATCH CHAPTER {index} CONTEXT: {chapter}\n{formatted}')
    return '\n\n'.join(sections)