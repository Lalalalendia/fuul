from pathlib import Path
from types import SimpleNamespace

from full_cycle_app.translation.gemini.utils.language_tools import GlossaryRegexService
from full_cycle_app.translation.gemini.utils.glossary_discovery import partition_canonization_candidates, select_known_glossary_terms_for_source
from full_cycle_app.translation.gemini.utils.run_diagnostics import RunDiagnostics
from full_cycle_app.translation.gemini.utils.session_preflight import build_glossary_authority
from full_cycle_app.translation.gemini.utils.targeted_repair import build_deterministic_repair_prompt
from full_cycle_app.translation.gemini.utils.translation_context import compile_translation_context, format_translation_context
from full_cycle_app.translation.gemini.utils.translation_gates import localize_blocking_gate_findings, run_translation_gates


def _context(glossary: dict):
    # Строит минимальный READY context с тем же exact matcher, что используется translation runtime.
    return SimpleNamespace(
        global_glossary=glossary,
        glossary_authority={'status': 'READY'},
        regex_service=GlossaryRegexService(glossary),
    )


def _local(target: str, note: str = 'Термин') -> dict:
    # Создаёт project-local REQUIRED glossary entry для regression сценариев.
    return {'rus': target, 'note': note, 'scope': 'project', 'authority': 'required', 'provenance': {'kind': 'project'}}


def _global(target: str) -> dict:
    # Создаёт cross-project ADVISORY glossary entry без ложной локальной authority.
    return {'rus': target, 'note': '', 'scope': 'global', 'authority': 'advisory', 'provenance': {'kind': 'cross_project_consensus'}}


def test_russian_inflections_from_chapter_206_do_not_raise_required_missing():
    # Проверяет реальные склонения chapter 206, которые раньше ошибочно считались отсутствием canonical term.
    glossary = {
        '世界樹': _local('Древо Мира', 'Система; Концепт; Грамматика: Ср. род'),
        '大源': _local('Великий Исток', 'Система; Космология; Грамматика: Муж.род'),
        '帽匠': _local('Шляпники', 'Организация; Грамматика: Мн.число; Одуш.'),
        '魔王之手原型機': _local('Прототип Руки Владыки Демонов', 'Артефакт; Муж.род'),
        '七環': _local('седьмое кольцо', 'Ранг; Ср. род; Уровень силы'),
        '魔族': _local('демоны', 'Раса; Грамматика: Мн.число'),
    }
    source = '<body><p>世界樹</p><p>大源</p><p>帽匠</p><p>魔王之手原型機</p><p>七環</p><p>魔族</p></body>'
    target = '<body><p>силой Древа Мира</p><p>благословение Великого Истока</p><p>отряд Шляпников</p><p>тринадцать Прототипов Руки Владыки Демонов</p><p>силы седьмого кольца</p><p>армия демонов</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter_000206.xhtml'])
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']


def test_cross_project_term_is_advisory_and_not_a_qa_requirement():
    # Проверяет, что чужой consensus term остаётся подсказкой модели и не создаёт TERM_REQUIRED_MISSING.
    glossary = {'教團': _global('Культ')}
    context = _context(glossary)
    compiled = compile_translation_context(context, '<p>邪神教團已經消失。</p>')
    assert compiled['required'] == []
    assert [entry['s'] for entry in compiled['advisory']] == ['教團']
    assert 'ADVISORY_BINDINGS' in format_translation_context(compiled)
    findings = run_translation_gates('<p>邪神教團已經消失。</p>', '<p>Секты злых богов почти исчезли.</p>', context)
    assert not [finding for finding in findings if finding['code'].startswith('TERM_')]


def test_glossary_authority_reports_required_and_advisory_counts_separately():
    # Проверяет, что session preflight больше не скрывает состав aggregate glossary за одним entries count.
    authority = build_glossary_authority({'full_glossary_data': {'世界樹': _local('Древо Мира'), '教團': _global('Культ')}})
    assert authority['entry_count'] == 2
    assert authority['required_entry_count'] == 1
    assert authority['advisory_entry_count'] == 1


def test_cross_project_advisory_does_not_block_local_glossary_discovery_or_canonization():
    # Проверяет, что advisory term может стать новым local candidate вместо ложного статуса already-known.
    glossary = [
        {'original': '教團', **_global('Культ')},
        {'original': '世界樹', **_local('Древо Мира')},
    ]
    documents = [{'chapter': 'chapter.xhtml', 'text': '邪神教團靠近世界樹。'}]
    assert select_known_glossary_terms_for_source(glossary, documents) == ['世界樹']
    candidates = [
        {'original': '教團', 'type': 'organization', 'evidence': '邪神教團', 'chapter_path': 'chapter.xhtml'},
        {'original': '世界樹', 'type': 'system', 'evidence': '世界樹', 'chapter_path': 'chapter.xhtml'},
    ]
    existing, new, skipped = partition_canonization_candidates(candidates, glossary)
    assert [item['original'] for item in existing] == ['世界樹']
    assert [item['original'] for item in new] == ['教團']
    assert skipped == []


def test_longest_exact_source_match_suppresses_embedded_known_subterm():
    # Проверяет, что известный составной термин подавляет известный короткий ключ на том же CJK span.
    glossary = {
        '灰燼教團': _local('Пепельный Орден', 'Организация'),
        '教團': _global('Культ'),
    }
    context = _context(glossary)
    assert context.regex_service.find_exact_matches_in_nodes(['灰燼教團']) == {'灰燼教團'}
    compiled = compile_translation_context(context, '<p>灰燼教團</p>')
    assert [entry['s'] for entry in compiled['required']] == ['灰燼教團']
    assert compiled['advisory'] == []


def test_person_name_can_use_coreference_after_canonical_name_is_established():
    # Проверяет, что повторное source имя можно естественно заменить местоимением после наличия canonical имени в главе.
    glossary = {'羅蘭': _local('Роланд', 'Персонаж; Мужчина; Роланд (Муж.род; Скл.)')}
    source = '<body><p>羅蘭 вошёл.</p><p>羅蘭 ответил.</p></body>'
    target = '<body><p>Роланд вошёл.</p><p>Он ответил.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary))
    assert not [finding for finding in findings if finding['code'].startswith('TERM_ENTITY_')]


def test_wrong_project_local_character_is_reported_as_entity_substitution():
    # Проверяет отдельный high finding для подмены Старика Ланселота другим canonical персонажем Коулом Ланселотом.
    glossary = {
        '老蘭斯洛': _local('Старик Ланселот', 'Персонаж; Мужчина; Старик (Скл.) + Ланселот (Скл.)'),
        '考爾·蘭斯洛': _local('Коул Ланселот', 'Персонаж; Мужчина; Коул (Скл.) + Ланселот (Скл.)'),
    }
    findings = run_translation_gates('<p>老蘭斯洛留下了文字。</p>', '<p>Коул Ланселот оставил запись.</p>', _context(glossary))
    substitution = [finding for finding in findings if finding['code'] == 'TERM_ENTITY_SUBSTITUTION']
    assert len(substitution) == 1
    assert substitution[0]['blocking'] is True
    assert substitution[0]['evidence']['source'] == '老蘭斯洛'
    assert substitution[0]['evidence']['substitutions'] == [{'source': '考爾·蘭斯洛', 'target': 'Коул Ланселот'}]
    localized = localize_blocking_gate_findings('<p>老蘭斯洛留下了文字。</p>', '<p>Коул Ланселот оставил запись.</p>', findings)
    assert localized[0]['code'] == 'TERM_ENTITY_SUBSTITUTION'
    assert localized[0]['evidence']['target_slot_id'] == 'TGT_000000'
    prompt, payload = build_deterministic_repair_prompt('<p>老蘭斯洛留下了文字。</p>', '<p>Коул Ланселот оставил запись.</p>', findings)
    assert payload['repair_targets'][0]['target_slot_id'] == 'TGT_000000'
    assert payload['repair_targets'][0]['findings'][0]['code'] == 'TERM_ENTITY_SUBSTITUTION'
    assert 'canonical character/entity substitution' in prompt


def test_effective_glossary_preserves_scope_authority_and_available_provenance(tmp_path):
    # Проверяет, что aggregation не стирает происхождение global term и делает current-project term строгим authority.
    import pytest
    pytest.importorskip('PyQt6')
    from full_cycle_app.translation.gemini.utils.settings import SettingsManager
    other = tmp_path / 'other'
    current = tmp_path / 'current'
    other.mkdir()
    current.mkdir()
    fake = SimpleNamespace()
    fake.load_project_history = lambda: [{'name': 'Other Book', 'output_folder': str(other), 'glossary_enabled_globally': True}]
    fake._load_project_glossary_file = lambda folder: [
        {'original': '教團', 'rus': 'Культ', 'note': 'Организация из другой книги', 'timestamp': 123.0}
    ] if Path(folder) == other else []
    fake._load_project_non_terms_file = lambda _folder: []
    effective, _ = SettingsManager.build_effective_glossary_context(
        fake, str(current), [{'original': '世界樹', 'rus': 'Древо Мира', 'note': 'Система', 'timestamp': 456.0}],
    )
    assert effective['教團']['scope'] == 'global'
    assert effective['教團']['authority'] == 'advisory'
    assert effective['教團']['provenance']['kind'] == 'cross_project_consensus'
    assert effective['教團']['provenance']['sources'][0]['project_name'] == 'Other Book'
    assert effective['世界樹']['scope'] == 'project'
    assert effective['世界樹']['authority'] == 'required'
    assert effective['世界樹']['provenance']['timestamp'] == 456.0


def test_translation_attempt_persists_compact_glossary_bindings_with_provenance(tmp_path):
    # Проверяет, что обычный translation attempt получает отдельный glossary_bindings.json даже при normal diagnostics.
    diagnostics = RunDiagnostics('session-test', {'diagnostics_folder': str(tmp_path), 'diagnostics_level': 'normal'})
    prompt_builder = SimpleNamespace(
        system_instruction=None,
        last_compiled_translation_context={
            'mode': 'single', 'chapters': ['chapter_000206.xhtml'],
            'required': [{'s': '世界樹', 't': 'Древо Мира', 'authority': 'required', 'scope': 'project', 'provenance': {'kind': 'project'}}],
            'advisory': [{'s': '教團', 't': 'Культ', 'authority': 'advisory', 'scope': 'global', 'provenance': {'kind': 'cross_project_consensus'}}],
            'authority_status': 'READY',
        },
    )
    worker = SimpleNamespace(api_provider_name='Gemini', model_id='model', worker_id='worker', api_key='secret-key', prompt_builder=prompt_builder)
    call_id = diagnostics.start_api_call(
        worker, 'prompt', '[TRANSLATION-PACK] jobs=1 atoms=2', allow_incomplete=False, use_stream=True,
        debug=False, max_output_tokens=1024, request_role='translation',
    )
    artifact = diagnostics.attempts_dir / f'{call_id:06d}' / 'glossary_bindings.json'
    assert artifact.exists()
    payload = artifact.read_text(encoding='utf-8')
    assert 'Древо Мира' in payload
    assert 'cross_project_consensus' in payload


def test_irregular_palace_inflection_does_not_raise_required_missing():
    glossary = {
        '神府': _local('Божественный Дворец', 'Локация; Муж.род'),
    }
    source = '<body><p>他回到了神府。</p></body>'
    target = '<body><p>Он вернулся из Божественного Дворца.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']


def test_embedded_required_subterm_is_suppressed_by_longest_source_match():
    # QA использует тот же longest exact source span, что и prompt glossary selection:
    # 葬寶境 внутри 葬寶境控制令 не должно создавать второй ложный TERM_REQUIRED_MISSING.
    glossary = {
        '葬寶境': _local('Мир Захороненных Сокровищ', 'Локация'),
        '葬寶境控制令': _local('жетон управления Миром Захороненных Сокровищ', 'Артефакт'),
    }
    source = '<body><p>葬寶境控制令在他手中。</p></body>'
    target = '<body><p>Жетон управления Миром Захороненных Сокровищ был у него в руках.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    missing = [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']
    assert missing == []


def test_established_multiword_canonical_allows_literary_short_form_without_high_missing():
    # После первого полного canonical mention русский текст может естественно сократить повторный термин:
    # «темный демон» -> «демонов». Это фиксируется как info evidence, а не high missing.
    glossary = {'陰魔': _local('темный демон', 'Раса')}
    source = '<body><p>陰魔 появился.</p><p>陰魔 отступили.</p></body>'
    target = '<body><p>Появился темный демон.</p><p>Демоны отступили.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']
    short = [finding for finding in findings if finding['code'] == 'TERM_CANONICAL_SHORT_FORM']
    assert len(short) == 1
    assert short[0]['severity'] == 'info'
    assert short[0]['evidence']['target_slot_ids'] == ['TGT_000001']
    assert short[0]['evidence']['slot_evidence'][0]['observed_core_surface'] == 'Демоны'


def test_unestablished_short_form_still_reports_required_missing():
    # Short form не может легализовать термин, если полный canonical anchor ни разу не установлен в главе.
    glossary = {'陰魔': _local('темный демон', 'Раса')}
    source = '<body><p>陰魔 отступили.</p></body>'
    target = '<body><p>Демоны отступили.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    missing = [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']
    assert len(missing) == 1
    assert missing[0]['evidence']['slot_evidence'][0]['observed_core_surface'] == 'Демоны'


def test_diagnostics5_irregular_people_inflection_is_not_missing():
    glossary = {'X戰警': _local('Люди Икс', 'Организация')}
    source = '<body><p>X戰警 появились.</p></body>'
    target = '<body><p>Он сражался против Людей Икс.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']


def test_diagnostics5_adamantium_noun_iy_inflection_is_not_missing():
    glossary = {'艾德曼合金': _local('адамантий', 'Материал')}
    source = '<body><p>艾德曼合金非常坚固。</p></body>'
    target = '<body><p>Скелет был выплавлен из адамантия.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']


def test_diagnostics5_established_mutant_allows_feminine_and_anti_adjective_family_forms():
    glossary = {'變種人': _local('мутант', 'Раса')}
    source = '<body><p>變種人 появился.</p><p>變種人 бежала.</p><p>變種人 протесты.</p></body>'
    target = '<body><p>Появился мутант.</p><p>Мутантка бежала.</p><p>Начались антимутантские протесты.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']
    short = [finding for finding in findings if finding['code'] == 'TERM_CANONICAL_SHORT_FORM']
    assert short
    surfaces = [e['observed_core_surface'] for f in short for e in f['evidence']['slot_evidence']]
    assert 'Мутантка' in surfaces
    assert 'антимутантские' in surfaces


def test_diagnostics5_unestablished_mutant_family_form_still_reports_missing():
    glossary = {'變種人': _local('мутант', 'Раса')}
    findings = run_translation_gates('<body><p>變種人 бежала.</p></body>', '<body><p>Мутантка бежала.</p></body>', _context(glossary), ['chapter.xhtml'])
    assert len([finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']) == 1


def test_diagnostics5_adjacent_established_fear_points_allows_head_anaphora():
    glossary = {'恐懼值': _local('очки страха', 'Система')}
    source = '<body><p>恐懼值 выросли.</p><p>恐懼值 потрачены.</p></body>'
    target = '<body><p>Его очки страха выросли.</p><p>Накопленные очки он тут же потратил.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']
    short = [finding for finding in findings if finding['code'] == 'TERM_CANONICAL_SHORT_FORM']
    assert short[0]['evidence']['slot_evidence'][0]['observed_core_surface'] == 'очки'


def test_diagnostics5_adjacent_location_allows_tam_coreference_only_after_canonical():
    glossary = {'洛杉磯': _local('Лос-Анджелес', 'Локация; Муж.род (Нескл.)')}
    source = '<body><p>洛杉磯.</p><p>洛杉磯 будет целью.</p></body>'
    target = '<body><p>Это Лос-Анджелес.</p><p>В следующий раз он устроит нечто грандиозное именно там.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']
    short = [finding for finding in findings if finding['code'] == 'TERM_CANONICAL_SHORT_FORM']
    assert short[0]['evidence']['slot_evidence'][0]['observed_core_surface'] == 'там'


def test_diagnostics5_location_coreference_without_adjacent_canonical_stays_missing():
    glossary = {'洛杉磯': _local('Лос-Анджелес', 'Локация; Муж.род (Нескл.)')}
    source = '<body><p>洛杉磯 будет целью.</p></body>'
    target = '<body><p>В следующий раз он устроит нечто грандиозное именно там.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    assert len([finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']) == 1


def _semantic_promoted(target: str, note: str, *, evidence_count: int = 1, kind: str = 'other') -> dict:
    return {
        'rus': target,
        'note': note,
        'scope': 'project',
        'authority': 'required',
        'provenance': {
            'source': 'semantic_preflight_glossary_promotion',
            'promoted_from': 'session_canonical',
            'evidence_count': evidence_count,
            'confidence': 0.75,
            'semantic_kind': kind,
        },
    }


def test_real_run_material_adjective_counts_as_same_lexical_family():
    glossary = {'振金': _semantic_promoted('вибраниум', 'металл из Ваканды')}
    findings = run_translation_gates(
        '<body><p>振金矿石非常珍贵。</p></body>',
        '<body><p>Ваканда владела запасами вибраниумовой руды.</p></body>',
        _context(glossary), ['chapter.xhtml'],
    )
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']


def test_real_run_technique_noun_to_adjective_counts_as_same_lexical_family():
    glossary = {'隱身': _semantic_promoted('невидимость', 'type=technique; способность мутанта', kind='technique')}
    findings = run_translation_gates(
        '<body><p>隱身的變種人发动袭击。</p></body>',
        '<body><p>Невидимый мутант внезапно атаковал.</p></body>',
        _context(glossary), ['chapter.xhtml'],
    )
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']


def test_one_evidence_generic_semantic_term_is_flexible_and_does_not_force_literal_synonym():
    glossary = {'吸血鬼': _semantic_promoted('вампир', 'основная угроза в главе')}
    findings = run_translation_gates(
        '<body><p>吸血鬼扑了过来。</p></body>',
        '<body><p>Кровосос бросился вперёд.</p></body>',
        _context(glossary), ['chapter.xhtml'],
    )
    assert not [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']


def test_named_group_missing_is_blocking_and_localizable_for_deterministic_repair():
    glossary = {'哈鬼族': _semantic_promoted('хагуйцзу', 'люди-слуги вампиров')}
    source = '<body><p>哈鬼族挡住了去路。</p></body>'
    target = '<body><p>Прислужник преградил путь.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    missing = [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']
    assert len(missing) == 1
    assert missing[0]['blocking'] is True
    assert missing[0]['evidence']['enforcement'] == 'strict'
    localized = localize_blocking_gate_findings(source, target, findings)
    assert localized[0]['evidence']['target_slot_id'] == 'TGT_000000'


def test_material_omission_is_blocking_but_adjective_form_is_not():
    glossary = {'振金': _semantic_promoted('вибраниум', 'металл из Ваканды')}
    source = '<body><p>振金是关键材料。</p></body>'
    target = '<body><p>Без такой защиты ему пришлось бы искать другой выход.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    missing = [finding for finding in findings if finding['code'] == 'TERM_REQUIRED_MISSING']
    assert len(missing) == 1
    assert missing[0]['blocking'] is True
    assert missing[0]['evidence']['enforcement'] == 'lexical_family'


def test_semantic_person_note_alias_drift_is_blocking_but_pronoun_coreference_is_not():
    glossary = {
        '紅魔鬼': _semantic_promoted('Азазель', 'type=person; Красный Дьявол', kind='person'),
    }
    source = '<body><p>紅魔鬼站在门口。</p><p>紅魔鬼没有回答。</p></body>'
    target = '<body><p>Красный Дьявол стоял у двери.</p><p>Он не ответил.</p></body>'
    findings = run_translation_gates(source, target, _context(glossary), ['chapter.xhtml'])
    drift = [finding for finding in findings if finding['code'] == 'TERM_ENTITY_ALIAS_DRIFT']
    assert len(drift) == 1
    assert drift[0]['blocking'] is True
    assert drift[0]['evidence']['target_slot_ids'] == ['TGT_000000']
    unverified = [finding for finding in findings if finding['code'] == 'TERM_ENTITY_UNVERIFIED']
    assert unverified and unverified[0]['blocking'] is False
    localized = localize_blocking_gate_findings(source, target, findings)
    assert localized[0]['code'] == 'TERM_ENTITY_ALIAS_DRIFT'
    assert localized[0]['evidence']['target_slot_id'] == 'TGT_000000'
