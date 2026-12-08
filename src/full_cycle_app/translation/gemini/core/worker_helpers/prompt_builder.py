import zipfile
import json
import re
from bs4 import BeautifulSoup, NavigableString
# --- Импорты из нашего проекта ---
from full_cycle_app.translation.gemini.api import config as api_config
from full_cycle_app.translation.gemini.utils.text import (
    safe_format,
    process_body_tag
)
from full_cycle_app.translation.gemini.utils.glossary_tools import GlossaryAggregator
from full_cycle_app.translation.gemini.utils.glossary_discovery import select_known_glossary_terms_for_source, select_known_non_terms_for_source
from full_cycle_app.translation.gemini.utils.translation_context import compile_translation_context, format_translation_context
from full_cycle_app.translation.gemini.utils.helpers import TokenCounter
from full_cycle_app.translation.gemini.api.errors import ProvenanceConflictError
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import strip_source_boilerplate
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_provider_chunk
from full_cycle_app.translation.gemini.core.translation_units import (
    build_semantic_groups, build_source_atoms, expected_render_domain_rows, serialize_source_atoms_for_prompt,
)
class PromptBuilder:
    BOUNDARY_MARKER = "<!-- {chapter_id} -->"
    MEDIA_PLACEHOLDER = "<!-- MEDIA_{index} -->"
    def __init__(self, custom_prompt, context_manager, use_system_instruction, context_preflight=None):
        # Инициализирует prompt builder и переиспользует session-level context preflight без повторных chapter warnings.
        self.custom_prompt = custom_prompt
        self.context_manager = context_manager
        self.use_system_instruction = use_system_instruction
        self.system_instruction = None
        self.media_map = {}
        self.last_context_warnings = []
        self.last_compiled_translation_context = None
        self.context_preflight = dict(context_preflight or {})
    def _detect_prompt_context_warnings(self, text_for_api: str, glossary_string: str) -> list[str]:
        # Ищет stale CJK anchors только без уже выполненного session-level preflight.
        if self.context_preflight.get('status') in {'COMPLETED', 'NOT_APPLICABLE', 'UNAVAILABLE'}:
            return []
        template = self.custom_prompt or ''
        anchors = sorted(set(re.findall(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]{2,16}', template)))
        if not anchors:
            return []
        current_context = (text_for_api or '') + '\n' + (glossary_string or '')
        stale = [anchor for anchor in anchors if anchor not in current_context]
        if not stale:
            return []
        sample = ', '.join(stale[:6])
        return [f"[PROMPT-CONTEXT-WARN] Custom prompt содержит CJK anchors, которых нет в текущем source/glossary: {sample}. Prompt сохранен без автоматической замены."]
    def _replace_media_with_placeholders(self, html_content, return_maps=False):
        # Заменяет media/link атрибуты на компактные placeholders и при необходимости возвращает карты восстановления.
        if not html_content:
            return ({}, {}) if return_maps else ""
        media_map, link_map = {}, {}
        soup = BeautifulSoup(html_content, 'html.parser')
        def analyze_position(tag):
            """Определяет позицию тега внутри родителя: START, END или MIDDLE."""
            parent = tag.parent
            if not parent: return 'MIDDLE'
            # Проверяем соседей, игнорируя пустые строки
            prev_sib = tag.previous_sibling
            while prev_sib and isinstance(prev_sib, NavigableString) and not prev_sib.strip():
                prev_sib = prev_sib.previous_sibling
            next_sib = tag.next_sibling
            while next_sib and isinstance(next_sib, NavigableString) and not next_sib.strip():
                next_sib = next_sib.next_sibling
            if not prev_sib and next_sib: return 'START'
            if prev_sib and not next_sib: return 'END'
            if not prev_sib and not next_sib: return 'SOLO' # Единственный ребенок
            return 'MIDDLE'
        # --- 1. МЕДИА (Картинки) ---
        media_tags = soup.find_all(['img', 'svg', 'picture'])
        for i, media_tag in enumerate(media_tags):
            placeholder = self.MEDIA_PLACEHOLDER.format(index=i)
            parent_name = media_tag.parent.name if media_tag.parent else 'body'
            rel_pos = analyze_position(media_tag)
            media_map[placeholder] = {
                'tag_str': str(media_tag),
                'parent_tag': parent_name,
                'rel_pos': rel_pos
            }
            if not return_maps:
                media_tag.replace_with(BeautifulSoup(placeholder, 'html.parser'))
        # --- 2. ССЫЛКИ ---
        link_tags = soup.find_all('a')
        placeholder_counter = 0
        for link_tag in link_tags:
            placeholder_id = f"link_{placeholder_counter}"
            # Эвристика экономии токенов: пропускаем мелкие ссылки
            original_attrs_len = len(str(link_tag)) - len(link_tag.decode_contents()) - 5
            new_attr_len = len(f'id="{placeholder_id}"')
            if (original_attrs_len - new_attr_len) < 10:
                continue
            placeholder_counter += 1
            parent_name = link_tag.parent.name if link_tag.parent else 'body'
            rel_pos = analyze_position(link_tag)
            link_map[placeholder_id] = {
                'tag_str': str(link_tag), 
                'text': link_tag.get_text(),
                'parent_tag': parent_name, # <-- Записываем тип родителя (h1, p...)
                'rel_pos': rel_pos         # <-- Записываем позицию (START, END...)
            }
            if not return_maps:
                link_tag.attrs = {}
                link_tag['id'] = placeholder_id
        if return_maps:
            return media_map, link_map
        else:
            self.media_map = media_map
            self.link_map = link_map
            return str(soup)
    def _example_preserves_tseg_boundaries(self, example: str) -> bool:
        # Оставляет в TSEG-mode только примеры с тем же порядком и числом block-level контейнеров Src/Tgt.
        match = re.search(r'Src:\s*(.*?)\nTgt:\s*(.*?)(?:\n\*\(Context:|$)', example or '', re.DOTALL)
        if not match:
            return True
        block_names = ['p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'blockquote']
        source_blocks = [tag.name for tag in BeautifulSoup(match.group(1), 'html.parser').find_all(block_names)]
        target_blocks = [tag.name for tag in BeautifulSoup(match.group(2), 'html.parser').find_all(block_names)]
        return source_blocks == target_blocks
    def _build_translation_context(self, text_content: str, current_chapters_list=None) -> str:
        # Компилирует REQUIRED/ADVISORY translation context и сохраняет fallback для test/legacy context manager.
        if hasattr(self.context_manager, 'global_glossary'):
            compiled = compile_translation_context(self.context_manager, text_content, current_chapters_list)
            self.last_compiled_translation_context = {
                'mode': 'single', 'chapters': list(current_chapters_list or []),
                'required': compiled.get('required', []), 'advisory': compiled.get('advisory', []),
                'authority_status': compiled.get('authority_status'),
                'chapter_context_fingerprints': [
                    str(item.get('context_fingerprint') or '') for item in compiled.get('chapter_contexts', []) if isinstance(item, dict)
                ],
            }
            return format_translation_context(compiled)
        self.last_compiled_translation_context = None
        return self.context_manager.format_glossary_for_prompt(text_content=text_content, current_chapters_list=current_chapters_list)
    def _build_batch_translation_context(self, original_contents: dict, chapter_list: list[str], fallback_text: str) -> str:
        # Компилирует chapter-scoped batch context без смешивания versioned bindings разных глав.
        if hasattr(self.context_manager, 'global_glossary'):
            sections, diagnostics = [], []
            for index, chapter in enumerate(chapter_list):
                compiled = compile_translation_context(self.context_manager, original_contents[chapter], [chapter] if chapter else None)
                diagnostics.append({
                    'chapter': chapter, 'required': compiled.get('required', []), 'advisory': compiled.get('advisory', []),
                    'authority_status': compiled.get('authority_status'),
                    'chapter_context_fingerprints': [
                        str(item.get('context_fingerprint') or '') for item in compiled.get('chapter_contexts', []) if isinstance(item, dict)
                    ],
                })
                formatted = format_translation_context(compiled)
                if formatted:
                    sections.append(f'### BATCH CHAPTER {index} CONTEXT: {chapter}\n{formatted}')
            self.last_compiled_translation_context = {'mode': 'batch', 'chapters': diagnostics}
            return '\n\n'.join(sections)
        self.last_compiled_translation_context = None
        return self.context_manager.format_glossary_for_prompt(text_content=fallback_text, current_chapters_list=chapter_list)
    def _load_glossary_context(self, settings: dict, task_manager) -> tuple[list, dict]:
        # Загружает canonical reference glossary один раз, не копируя global terms в локальный project state.
        merge_mode = settings.get('glossary_merge_mode', 'supplement')
        db_terms = task_manager.fetch_and_clean_glossary(mode=merge_mode)
        initial_glossary = settings.get('reference_glossary_list', settings.get('initial_glossary_list', []))
        if initial_glossary:
            aggregator = GlossaryAggregator(initial_glossary, merge_mode)
            full_context_glossary = aggregator.merge(db_terms)
        else:
            full_context_glossary = db_terms
        log_info = {'total_in_db': len(db_terms)} if db_terms else {}
        return full_context_glossary, log_info
    def prepare_for_glossary_discovery(self, source_documents: list[dict], settings: dict, task_manager) -> tuple:
        # Строит discovery prompt с exact source evidence и только релевантными known non-terms.
        full_context_glossary, log_info = self._load_glossary_context(settings, task_manager)
        prompts_config = api_config.internal_prompts()
        template_raw = prompts_config.get('glossary_discovery_prompt', [])
        template = "\n".join(template_raw) if isinstance(template_raw, list) else str(template_raw)
        if not template.strip():
            raise ValueError('В internal_prompts.json отсутствует glossary_discovery_prompt.')
        merge_mode = settings.get('glossary_merge_mode', 'supplement')
        known_non_terms = select_known_non_terms_for_source(settings.get('effective_non_terms', []), source_documents)
        known_term_entries = select_known_glossary_terms_for_source(full_context_glossary, source_documents) if merge_mode == 'supplement' else []
        known_terms = []
        for item in known_term_entries:
            source_key = item if isinstance(item, str) else item.get('original') if isinstance(item, dict) else None
            if source_key:
                known_terms.append(str(source_key))
        log_info['known_non_terms'] = len(known_non_terms)
        log_info['known_terms'] = len(known_terms)
        source_json = json.dumps(source_documents, ensure_ascii=False, separators=(',', ':'))
        non_terms_json = json.dumps(known_non_terms, ensure_ascii=False, separators=(',', ':'))
        known_terms_json = json.dumps(known_terms, ensure_ascii=False, separators=(',', ':'))
        prompt = safe_format(template, source_documents=source_json, merge_mode=merge_mode, known_non_terms=non_terms_json, known_terms=known_terms_json)
        self.system_instruction = settings.get('system_instruction') if self.use_system_instruction else None
        return prompt, self.system_instruction, 'Промпт evidence-backed glossary discovery.', log_info, full_context_glossary
    def prepare_for_glossary_generation(self, combined_text: str, settings: dict, task_manager) -> tuple:
        # Строит legacy/canonization glossary prompt, используя только переданный processing target.
        """
        Готовит промпт для генерации глоссария.
        Динамически собирает примеры ({examples}) в зависимости от языка текста.
        """
        prompt_template = settings.get('glossary_generation_prompt', api_config.default_glossary_prompt())
        include_notes = settings.get('send_notes_in_sequence', True)
        is_supplement = settings.get('glossary_merge_mode', 'supplement') == 'supplement'
        full_context_glossary, log_info = self._load_glossary_context(settings, task_manager)
        # --- 2. БЛОК ФОРМАТИРОВАНИЯ {glossary} ---
        formatted_data = None
        glossary_content = "" 
        if full_context_glossary and combined_text:
            formatted_data, filtered_terms_count = self.context_manager.format_glossary_for_ai_generation(
                full_context_glossary=full_context_glossary,
                text_content=combined_text,
                include_notes=include_notes,
                settings=settings
            )
            log_info['used_for_context'] = filtered_terms_count
            if formatted_data:
                if include_notes:
                    glossary_content = f"```json\n{formatted_data}\n```"
                else:
                    glossary_content = formatted_data
        # --- 3. БЛОК ФОРМАТИРОВАНИЯ {mode} ---
        DEFAULT_HEADER = "" # (сокращено для краткости кода)
        prompts_config = api_config.internal_prompts()
        runtime_mode = settings.get('glossary_runtime_mode')
        mode_instruction_raw = []
        if runtime_mode == 'canonization':
            mode_instruction_raw = prompts_config.get('glossary_context_canonization', DEFAULT_HEADER)
        elif include_notes:
            if is_supplement:
                mode_instruction_raw = prompts_config.get('glossary_context_simple', DEFAULT_HEADER)
            else:
                mode_instruction_raw = prompts_config.get('glossary_context_full_update_mode', DEFAULT_HEADER)
        else:
            mode_instruction_raw = prompts_config.get('glossary_context_simple', DEFAULT_HEADER)
        mode_content = "\n".join(mode_instruction_raw) if isinstance(mode_instruction_raw, list) else str(mode_instruction_raw)
        # --- 4. БЛОК ДИНАМИЧЕСКИХ ПРИМЕРОВ {examples} ---
        examples_db = prompts_config.get('glossary_output_examples', {})
        selected_examples_list = list(examples_db.get('base', [])) 
        sample_text = combined_text[:5000]
        found_specific_lang = False
        if re.search(r'[\u4e00-\u9fff]', sample_text):
            selected_examples_list.extend(examples_db.get('zh', []))
            found_specific_lang = True
        if re.search(r'[\uac00-\ud7af]', sample_text):
            selected_examples_list.extend(examples_db.get('ko', []))
            found_specific_lang = True
        if re.search(r'[\u3040-\u309f\u30a0-\u30ff]', sample_text):
            selected_examples_list.extend(examples_db.get('jp', []))
            found_specific_lang = True
        if not found_specific_lang:
            selected_examples_list.extend(examples_db.get('en', []))
        examples_content = "```json\n{\n" + ",\n".join(selected_examples_list) + "\n}\n```"
        # --- 5. СБОРКА ФИНАЛЬНОГО ПРОМПТА ---
        prompt = safe_format(
            prompt_template, 
            mode=mode_content,      
            glossary=glossary_content, 
            text=combined_text,
            examples=examples_content
        )
        self.system_instruction = settings.get('system_instruction') if self.use_system_instruction else None
        debug_report = 'Промпт canonization после evidence-backed discovery.' if runtime_mode == 'canonization' else 'Промпт для пакетной генерации (Smart Examples v1).'
        return prompt, self.system_instruction, debug_report, log_info, full_context_glossary
    def prepare_batch_for_api(self, epub_path, chapter_list, system_instruction_text):
        # Собирает batch prompt из immutable EPUB source без translation-time lexical preprocessing.
        original_contents = {}
        # Собираем весь СЫРОЙ текст пакета в одну строку
        full_raw_text_for_glossary_filter = ""
        with open(epub_path, "rb") as epub_file:
            with zipfile.ZipFile(epub_file, "r") as epub_zip:
                for chapter_path in chapter_list:
                    content = epub_zip.read(chapter_path).decode("utf-8", "ignore")
                    original_contents[chapter_path] = content
                    full_raw_text_for_glossary_filter += strip_source_boilerplate(content, current_chapter_path=chapter_path) + "\n"
        # --- Этап 1: Фильтруем глоссарий ОДИН РАЗ на основе всего СЫРОГО текста ---
        glossary_string = self._build_batch_translation_context(original_contents, chapter_list, full_raw_text_for_glossary_filter)
        # --- Этап 2: В цикле сохраняем source главы без lexical/semantic mutation ---
        combined_content_for_ai = []
        for i, chapter_path in enumerate(chapter_list):
            original_chapter_content = strip_source_boilerplate(original_contents[chapter_path], current_chapter_path=chapter_path)
            # Извлекаем исходный <body> без CJK-сегментации и text-prettify.
            content_to_add = process_body_tag(original_chapter_content, return_parts=False, body_content_only=False)
            provider_prepared = prepare_provider_chunk(content_to_add, self)
            content_with_placeholders = provider_prepared.content_with_placeholders
            combined_content_for_ai.append(self.BOUNDARY_MARKER.format(chapter_id=i))
            combined_content_for_ai.append(content_with_placeholders)
        combined_content_for_ai.append(self.BOUNDARY_MARKER.format(chapter_id=len(chapter_list)))
        # --- Этап 3: Собираем финальный промпт из immutable source частей и ОТФИЛЬТРОВАННОГО глоссария ---
        full_text_for_api = "\n".join(combined_content_for_ai)
        # Загружаем шаблон и форматируем его
        # ДЕФОЛТНАЯ СТРОКА НА СЛУЧАЙ ОШИБКИ КОНФИГА
        DEFAULT_BATCH_INSTR = (
            "\n\n### ИНСТРУКЦИЯ ПО ПАКЕТНОЙ ОБРАБОТКЕ\n"
            "Требуется обработать каждый документ ниже и **ПОЛНОСТЬЮ И В ТОЧНОСТИ СОХРАНИТЬ** эти разделительные маркеры с их номерами в итоговом ответе.\n\n"
            "*   Начало первого документа:\n```html\n{full_text_for_api}\n```\n*   Конец последнего документа.\n\n"
        )
        template = api_config.internal_prompts().get('batch_instruction', DEFAULT_BATCH_INSTR)
        final_text_for_api = safe_format(template, full_text_for_api=full_text_for_api)
        user_prompt, _, debug_report = self._build_with_placeholders(final_text_for_api, glossary_string, system_instruction_text, batch_mode=True)
        return user_prompt, self.system_instruction, debug_report, original_contents
    def _build_unit_style_guidance(self) -> str:
        # Извлекает только литературные пожелания custom prompt, отбрасывая format/HTML/output инструкции, которые конфликтуют с machine contract.
        text = self.custom_prompt or ''
        if not text.strip():
            return ''
        banned = (
            'html', 'dom', 'tag', 'tseg', 'tsrc', 'json', 'output contract', 'source fragment',
            'formatting_examples', 'dash_logic_example', 'trigger operator', 'u+2500', 'unit_id',
            'source_units', 'source_atoms', '```', '<glossary>', '</glossary>', '{glossary}',
        )
        kept = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            lowered = line.casefold()
            if not line or any(token in lowered for token in banned):
                continue
            if re.search(r'\{[A-Za-z_][^}]{0,80}\}', line):
                continue
            if line.startswith('#') and not any(token in lowered for token in ('style', 'стил', 'objective', 'цель', 'content', 'содерж', 'literary', 'литератур')):
                continue
            kept.append(line)
            if sum(len(item) + 1 for item in kept) >= 5000:
                break
        return '\n'.join(kept)[:5000]
    def _build_alignment_recovery_style_guidance(self) -> str:
        # Alignment не переводит главу с нуля: он перераскладывает уже готовый current_translation по atom_id.
        # Поэтому не тащим 5k-символьный общий style prompt; оставляем только правила, которые реально могут
        # повлиять на локальную починку, и требуем минимальных правок вместо литературного переписывания.
        return (
            "Preserve current_translation wording, voice, register, punctuation, and terminology unless a change is required "
            "to align source meaning with the requested atom_ids. Prefer redistribution and minimal edits over fresh rewriting. "
            "If missing source meaning must be restored, write fluent contemporary Russian literary prose consistent with "
            "current_translation and the read-only target context; preserve facts, quantities, sensory and psychological detail, "
            "deliberate repetition, humor/idioms, speech defects, and SFX; never invent plot facts or Russify names/realia. "
            "GLOSSARY_CONTEXT is authoritative for canonical lexical bindings. Identity/gender metadata is authoritative only when "
            "UNRESOLVED GLOSSARY / CHAPTER-CONTEXT CONFLICTS does not flag that field; on a flagged field, source evidence for the cited chapter wins locally. "
            "Project typography: use U+2500 ─ only at "
            "spoken-speech↔narration boundaries; do not quote spoken dialogue; use en dash – for internal pauses and … for "
            "interrupted speech; use «...» (nested «„...“») for thoughts/quotes/names; preserve source special brackets for "
            "telepathy/chat/AI/system text; never use em dash —. Do not rewrite already-correct text merely to restyle it."
        )
    @staticmethod
    def _render_domain_rows(atoms):
        # Reuses the exact same machine-owned rows that the reconciler later enforces.
        return [[domain_id, list(covers)] for domain_id, covers in expected_render_domain_rows(list(atoms or ()))]

    def _serialize_render_domain_contract(self, atoms_by_job: dict[str, list] | None = None, *, atoms=None, job_id: str = 'j0') -> str:
        # Compact machine-owned contract. Empty render_domain_id is intentionally emitted as singleton runs.
        if atoms_by_job is None:
            payload = {'covers': [covers for _domain_id, covers in self._render_domain_rows(list(atoms or ()))]}
        else:
            payload = {
                'jobs': [
                    [str(owner), [covers for _domain_id, covers in self._render_domain_rows(list(owner_atoms or ()))]]
                    for owner, owner_atoms in atoms_by_job.items()
                ]
            }
        return json.dumps(payload, ensure_ascii=False, separators=(',', ':'))

    @staticmethod
    def _inject_render_domain_contract(prompt: str, contract_json: str) -> str:
        # This invariant is appended at runtime even when internal_prompts.json/custom resources are stale.
        block = (
            'RUNTIME RENDER-DOMAIN CONTRACT (machine invariant; overrides STYLE_GUIDANCE and any looser merge wording):\n'
            'Emit exactly ONE TARGET_SEGMENT for every contract covers row, in listed order. '
            'For that segment, covers MUST equal that covers row exactly. Never split one contract row into multiple output segments and never merge two rows, even when Russian fluency would improve. '
            'semantic_group_id never overrides render_domain_id; both are subordinate to the exact RENDER_DOMAIN_CONTRACT rows. '
            'Keep every source atom meaning inside its own contract row; the application performs literary paragraph reflow only AFTER provenance is captured.\n'
            f'RENDER_DOMAIN_CONTRACT:\n{contract_json}\n\n'
        )
        marker = 'SOURCE_ATOMS_JSON:\n'
        if marker in prompt:
            return prompt.replace(marker, block + marker, 1)
        return block + prompt

    def prepare_translation_units_for_api(self, source_html, source_units, current_chapters_list=None, job_id='j0'):
        # Строит protocol-v2 prompt: immutable source atoms + explicit target coverage, а custom prompt влияет только на literary style.
        glossary_string = self._build_translation_context(source_html, current_chapters_list)
        chapter_id = str(current_chapters_list[0]) if current_chapters_list else ''
        atoms = build_source_atoms(source_units, job_id=job_id, chapter_id=chapter_id)
        groups = build_semantic_groups(atoms)
        source_atoms = serialize_source_atoms_for_prompt(atoms, groups)
        style_guidance = self._build_unit_style_guidance()
        default_template = (
            'You are a professional source-language-to-Russian literary translator.\n'
            'Translate all SOURCE_ATOMS completely and naturally into Russian while preserving every fact, action, number, name, tone, and semantic detail.\n'
            'SOURCE_ATOMS have immutable atom_id identity owned by the application. Semantic groups are context hints, not output boundaries.\n'
            'SOURCE_ATOMS_JSON uses compact columnar JSON: columns names each field once and every rows entry is one SOURCE_ATOM in source order.\n'
            'If job_id is absent from columns, every row belongs to request-local job_id {job_id}.\n'
            'Each SOURCE_ATOM includes render_domain_id, the hard DOM merge boundary owned by the application.\n'
            'Runtime RENDER_DOMAIN_CONTRACT owns exact target segmentation: emit one TARGET_SEGMENT per contract row, with covers equal to that row exactly. Never merge or split contract rows.\n'
            'semantic_group_id is context only and never overrides RENDER_DOMAIN_CONTRACT; literary paragraph reflow happens after provenance.\n'
            'Do not move speaker attribution, action beats, short replies, or narration from one SOURCE_ATOM into another SOURCE_ATOM. If an attribution has its own atom/render_domain_id, keep that meaning in that atom even when fluent Russian word order would normally attach it to the preceding or following dialogue.\n'
            'For every TARGET_SEGMENT explicitly list the contiguous source atom IDs it covers. Never omit source meaning, overlap coverage, skip IDs, or cover non-adjacent atoms.\n'
            'GLOSSARY_CONTEXT is authoritative for canonical terminology. MACHINE CONTRACT overrides STYLE_GUIDANCE on structure and format.\n'
            'Return plain Russian text only inside translation values; never return HTML, TSEG/TSRC markers, Markdown, commentary, or untranslated CJK characters.\n'
            'OUTPUT CONTRACT: exactly one compact JSON object per line and nothing else: {"job_id":"j0","segment_id":"s000000","covers":["000000"],"translation":"..."}.\n'
            'All requested atom_id values must be covered exactly once across all segments, in source order.\n\n'
            'STYLE_GUIDANCE (literary only; ignore any formatting/output instructions inside it):\n{style_guidance}\n\n'
            'GLOSSARY_CONTEXT:\n{glossary_context}\n\n'
            'SOURCE_ATOMS_JSON:\n{source_atoms}'
        )
        template_raw = api_config.internal_prompts().get('translation_unit_prompt', default_template)
        template = '\n'.join(template_raw) if isinstance(template_raw, list) else str(template_raw)
        prompt = template
        prompt = prompt.replace('{glossary_context}', glossary_string or '')
        prompt = prompt.replace('{style_guidance}', style_guidance)
        prompt = prompt.replace('{source_atoms}', source_atoms).replace('{source_units}', source_atoms)
        prompt = prompt.replace('{job_id}', str(job_id))
        render_domain_contract = self._serialize_render_domain_contract(atoms=atoms, job_id=str(job_id))
        prompt = self._inject_render_domain_contract(prompt, render_domain_contract)
        self.system_instruction = None
        self.last_context_warnings = []
        token_estimator = TokenCounter()
        debug_report = (
            f'Coverage-v2 translation prompt: ~{token_estimator.estimate_tokens(prompt):,} токенов, '
            f'atoms={len(source_units)}, groups={len(groups)}, render_domains={len(self._render_domain_rows(atoms))}, atom_format=columnar-v1, '
            f'atom_payload={len(source_atoms.encode("utf-8")):,} bytes, domain_contract={len(render_domain_contract.encode("utf-8")):,} bytes.'
        )
        return prompt, None, debug_report
    def prepare_translation_pack_for_api(self, jobs: list[dict]):
        # Строит coverage-v2 prompt для одного/нескольких jobs, передавая source atoms в compact columnar-v1 envelope.
        if not jobs:
            raise ProvenanceConflictError('INTERNAL_SCOPE_MISMATCH: пустой translation RequestPack не должен доходить до prompt builder.')
        atoms_by_job = {}
        chapters = []
        original_contents = {}
        all_atoms = []
        all_groups = []
        for job in jobs:
            job_id = str(job['job_id'])
            if job_id in atoms_by_job:
                raise ProvenanceConflictError(f'INTERNAL_SCOPE_MISMATCH: duplicate request-local job_id {job_id!r} до provider call.')
            chapter_id = str(job.get('chapter_path') or '')
            chapters.append(chapter_id)
            original_contents[chapter_id or job_id] = str(job.get('source_html') or '')
            atoms = build_source_atoms(
                list(job.get('source_units') or ()), job_id=job_id, chapter_id=chapter_id,
                source_unit_ids=job.get('source_unit_ids'),
            )
            atoms_by_job[job_id] = atoms
            all_atoms.extend(atoms)
            all_groups.extend(build_semantic_groups(atoms))
        fallback_text = '\n'.join(atom.source_text for atom in all_atoms)
        glossary_string = self._build_batch_translation_context(original_contents, [chapter for chapter in chapters if chapter], fallback_text)
        style_guidance = self._build_unit_style_guidance()
        is_multi_job = len(atoms_by_job) > 1
        source_atoms = serialize_source_atoms_for_prompt(all_atoms, all_groups, include_job_id=is_multi_job)
        default_template = (
            'You are a professional source-language-to-Russian literary translator.\n'
            'Translate all SOURCE_ATOMS completely and naturally into Russian while preserving every fact, action, number, name, tone, and semantic detail.\n'
            'SOURCE_ATOMS_JSON uses compact columnar JSON: columns names each field once and every rows entry is one SOURCE_ATOM in source order.\n'
            'If job_id is absent from columns, every row belongs to request-local job_id {job_id}.\n'
            'Each SOURCE_ATOM includes render_domain_id; runtime RENDER_DOMAIN_CONTRACT owns exact target segmentation for every job.\n'
            'Emit one TARGET_SEGMENT per contract row, with covers equal to that row exactly. Never merge or split contract rows; every atom_id of every job must be covered exactly once.\n'
            'semantic_group_id is context only and never overrides RENDER_DOMAIN_CONTRACT; literary paragraph reflow happens after provenance.\n'
            'Do not move speaker attribution, action beats, short replies, or narration from one SOURCE_ATOM into another SOURCE_ATOM. If an attribution has its own atom/render_domain_id, keep that meaning in that atom even when fluent Russian word order would normally attach it to the preceding or following dialogue.\n'
            'MACHINE CONTRACT overrides STYLE_GUIDANCE. Return plain Russian text only; no HTML, Markdown, TSEG/TSRC, commentary, or CJK residue.\n'
            'OUTPUT CONTRACT: compact JSONL only: {"job_id":"j0001","segment_id":"s000000","covers":["000000"],"translation":"..."}.\n\n'
            'STYLE_GUIDANCE:\n{style_guidance}\n\nGLOSSARY_CONTEXT:\n{glossary_context}\n\nSOURCE_ATOMS_JSON:\n{source_atoms}'
        )
        template_raw = api_config.internal_prompts().get('translation_unit_prompt', default_template)
        template = '\n'.join(template_raw) if isinstance(template_raw, list) else str(template_raw)
        valid_job_ids = list(atoms_by_job)
        output_contract = (
            'OUTPUT CONTRACT: return exactly one compact JSON object per line and nothing else. '
            'For every line, job_id MUST identify the corresponding request-local source job; '
            f'allowed job_id values are {json.dumps(valid_job_ids, ensure_ascii=False, separators=(",", ":"))}. '
            'Example shape only: {"job_id":"' + valid_job_ids[0] + '","segment_id":"s000000","covers":["000000"],"translation":"..."}.'
        )
        template = re.sub(r'^OUTPUT CONTRACT:.*$', output_contract, template, flags=re.MULTILINE)
        prompt = template.replace('{glossary_context}', glossary_string or '').replace('{style_guidance}', style_guidance)
        prompt = prompt.replace('{source_atoms}', source_atoms).replace('{source_units}', source_atoms)
        prompt = prompt.replace('{job_id}', valid_job_ids[0])
        render_domain_contract = self._serialize_render_domain_contract(atoms_by_job=atoms_by_job)
        prompt = self._inject_render_domain_contract(prompt, render_domain_contract)
        if is_multi_job:
            transport_contract = (
                'MULTI-JOB CONTRACT: SOURCE_ATOMS_JSON includes a job_id column; every job_id is a request-local ownership boundary. '
                'Never move, repeat, paraphrase, or borrow meaning between different job_id values.\n'
            )
        else:
            transport_contract = (
                f'SINGLE-JOB CONTRACT: SOURCE_ATOMS_JSON omits the repeated job_id column because every row belongs to '
                f'request-local job_id {valid_job_ids[0]!r}. Do not infer any other job ownership.\n'
            )
        prompt = transport_contract + prompt
        self.system_instruction = None
        self.last_context_warnings = []
        debug_report = (
            f'Coverage-v2 translation pack: jobs={len(jobs)}, atoms={len(all_atoms)}, '
            f'atom_format=columnar-v1, job_column={"yes" if is_multi_job else "no"}, '
            f'render_domains={sum(len(self._render_domain_rows(values)) for values in atoms_by_job.values())}, '
            f'atom_payload={len(source_atoms.encode("utf-8")):,} bytes, domain_contract={len(render_domain_contract.encode("utf-8")):,} bytes, '
            f'~{TokenCounter().estimate_tokens(prompt):,} tokens.'
        )
        return prompt, atoms_by_job, debug_report
    def prepare_for_api(self, text_content, system_instruction_text, completion_data=None, current_chapters_list=None, prepared_text_content=None):
        # Готовит translation prompt и позволяет caller-у передать уже размеченный HTML без повторной сегментации.
        """
        Готовит промпт. Версия 3.0: Корректно поддерживает режим завершения,
        сохраняя оригинальный промпт.
        """
        # --- НАЧАЛО НОВОЙ ЛОГИКИ: КОНТЕКСТ ДЛЯ ГЛОССАРИЯ ---
        # В режиме завершения глоссарий всегда фильтруется по ПОЛНОМУ ОРИГИНАЛУ,
        # который мы передаем в completion_data.
        # В обычном режиме `text_content` и есть оригинал.
        original_text_for_glossary = completion_data['original_content'] if completion_data else text_content
        glossary_string = self._build_translation_context(original_text_for_glossary, current_chapters_list)
        # --- КОНЕЦ НОВОЙ ЛОГИКИ ---
        # Берем уже размеченный caller-ом source либо точный исходный HTML без lexical preprocessing.
        source_text_for_ai = prepared_text_content if prepared_text_content is not None else text_content
        text_content_with_placeholders = self._replace_media_with_placeholders(source_text_for_ai)
        # Собираем основной translation payload без text-prettify, способного менять source semantics.
        base_text_for_api = f"\n```html\n{text_content_with_placeholders}\n```\n"
        user_prompt_base, _, _ = self._build_with_placeholders(base_text_for_api, glossary_string, system_instruction_text)
        # --- Если это задача на завершение, ДОБАВЛЯЕМ "ХВОСТ" ---
        if completion_data:
            partial_translation = completion_data.get('partial_translation', '')
            DEFAULT_COMPLETION_INSTR = (
                "\n---\n### ЗАДАЧА: ЗАВЕРШЕНИЕ ПРЕРВАННОГО ОТВЕТА ###\n"
                "**ИНСТРУКЦИЯ:** Текущая задача — вернуть **ТОЛЬКО НЕДОСТАЮЩУЮ ЧАСТЬ** от полного и цельного текста, чтобы он бесшовно продолжил уже существующий фрагмент.\n"
                "\n--- ПРЕРВАННЫЙ ОТВЕТ:\n\n```html\n{partial_translation}"
            )
            # Загружаем шаблон целиком (вместе с заголовком 'ПРЕРВАННЫЙ ОТВЕТ' и плейсхолдером)
            completion_template = api_config.internal_prompts().get('completion_instruction', DEFAULT_COMPLETION_INSTR)
            # Форматируем шаблон, вставляя частичный перевод
            completion_block = safe_format(completion_template, partial_translation=partial_translation)
            final_user_prompt = user_prompt_base + completion_block
            # Системная инструкция уже встроена в user_prompt_base через _build_with_placeholders
            return final_user_prompt, self.system_instruction, "Промпт для завершения перевода"
        else:
            # Если это обычная задача, возвращаем базовый промпт
            return user_prompt_base, self.system_instruction, "Стандартный промпт"
    def _build_with_placeholders(self, text_for_api, glossary_string, system_instruction_text, batch_mode=False):
        # Собирает prompt и закрепляет обязательное сохранение translation-unit markers.
        """
        Собирает промпт. Версия с прямой поддержкой системных инструкций.
        """
        # --- НОВАЯ УНИВЕРСАЛЬНАЯ ЛОГИКА ---
        # 1. Определяем, какой будет системная инструкция
        self.system_instruction = system_instruction_text if self.use_system_instruction else None
        # 1.1 СБОРКА ДИНАМИЧЕСКИХ ПРИМЕРОВ ФОРМАТИРОВАНИЯ
        # Загружаем базу примеров
        prompts_config = api_config.internal_prompts()
        examples_db = prompts_config.get('translation_output_examples', {})
        # Очищаем HTML перед анализом (используем get_text, как указано в требовании)
        # Берем срез, чтобы не анализировать слишком большие объемы
        sample_text = BeautifulSoup(text_for_api, 'html.parser')
        sample_text = sample_text.get_text()[:4000]
        # Считаем вес каждого языка (количество символов)
        # Английский теперь тоже участвует в конкуренции
        lang_counts = {
            'zh': len(re.findall(r'[\u4e00-\u9fff]', sample_text)), # Chinese
            'ko': len(re.findall(r'[\uac00-\ud7af]', sample_text)), # Korean
            'jp': len(re.findall(r'[\u3040-\u309f\u30a0-\u30ff]', sample_text)), # Japanese
            'en': len(re.findall(r'[a-zA-Z]', sample_text))        # English
        }
        # Находим язык с максимальным вхождением
        most_frequent_lang = max(lang_counts, key=lang_counts.get)
        # Если символов языков > 0, используем победителя, иначе по умолчанию 'en'
        target_key = most_frequent_lang if lang_counts[most_frequent_lang] > 0 else 'en'
        # Строгая цепочка фолбека: Целевой язык -> en -> base -> пустой список
        if target_key in examples_db:
            selected_examples_list = list(examples_db[target_key])
        elif 'en' in examples_db:
            selected_examples_list = list(examples_db['en'])
        elif 'base' in examples_db:
            selected_examples_list = list(examples_db['base'])
        else:
            selected_examples_list = []
        tseg_mode = '<!-- TSEG_' in text_for_api
        if tseg_mode and isinstance(selected_examples_list, list):
            selected_examples_list = [example for example in selected_examples_list if self._example_preserves_tseg_boundaries(example)]
        examples_content = "\n".join(selected_examples_list) if isinstance(selected_examples_list, list) else str(selected_examples_list)
        # 2. Формируем пользовательский промпт, который теперь НИЧЕГО не знает о системных инструкциях.
        #    Он просто заполняет шаблон основного промпта.
        user_prompt = safe_format(
            self.custom_prompt,
            text=text_for_api,
            glossary=glossary_string if glossary_string and "Глоссарий пуст" not in glossary_string else "",
            format_examples=examples_content # <-- Вставляем динамические примеры
        )
        if tseg_mode:
            user_prompt = re.sub(r'(?mi)^.*\*\*Свобода тега `<p>`:\*\*.*(?:\n|$)', '', user_prompt)
        user_prompt += (
            "\n\n### DETERMINISTIC QA CONTRACT\n"
            "The final Russian visible text must not contain untranslated Chinese/Japanese/Korean characters. "
            "Translate dates and quantities naturally in Russian; their numeric notation does not need to mirror the source literally."
        )
        if tseg_mode:
            user_prompt += (
                "\n\n### КОНТРАКТ ПОЛНОТЫ\n"
                "Сохрани каждый комментарий <!-- TSEG_XXXXXX --> ТОЧНО ОДИН РАЗ, в исходном порядке. "
                "Сразу после каждого TSEG сохрани связанный комментарий <!-- TSRC_XXXXXXXXXXXX --> без изменения hash. "
                "Не удаляй, не дублируй, не переименовывай и не разлучай эти пары маркеров. "
                "Каждый TSEG/TSRC envelope — жесткая граница source unit: можно литературно перестраивать текст только внутри одного envelope, "
                "но нельзя переносить текст между соседними TSEG, объединять, разделять или переставлять их содержимое. "
                "Этот TSEG-контракт ИМЕЕТ ПРИОРИТЕТ над любыми общими инструкциями выше о свободе <p>, объединении, разделении или перестановке абзацев."
            )
        # 3. Собираем отчет (без изменений)
        token_estimator = TokenCounter()
        report_lines = ["--- ОТЧЕТ О СТРУКТУРЕ ПРОМПТА (v3 - Dynamic Examples) ---"]
        self.last_context_warnings = self._detect_prompt_context_warnings(text_for_api, glossary_string)
        report_lines.extend(self.last_context_warnings)
        if self.system_instruction:
            report_lines.append("РЕЖИМ: Системные инструкции")
            est_sys_tokens = token_estimator.estimate_tokens(self.system_instruction)
            report_lines.append(f"Системная инструкция: ~{est_sys_tokens:,} токенов")
        else:
            report_lines.append("РЕЖИМ: Классический (весь промпт в одном запросе)")
        est_user_tokens = token_estimator.estimate_tokens(user_prompt)
        report_lines.append(f"Пользовательский контент: ~{est_user_tokens:,} токенов")
        report_lines.append(f"ИТОГО НА ВХОД: ~{(est_sys_tokens if self.system_instruction else 0) + est_user_tokens:,} токенов")
        debug_report = "\n".join(report_lines)
        return user_prompt, self.system_instruction, debug_report
