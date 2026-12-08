import json
from types import SimpleNamespace

from full_cycle_app.translation.gemini.utils.run_diagnostics import RunDiagnostics


def _alignment_prompt():
    repeated = 'Левый соседний контекст ' * 8
    jobs = [
        {
            'debt_id': 'd1', 'kind': 'alignment', 'atom_ids': ['000001'],
            'source_texts': ['魔法世界'], 'current_translation': 'Магический мир',
            'left_source_context': '前文' * 20, 'left_target_context': repeated,
            'right_source_context': '后文' * 20, 'right_target_context': 'Правый контекст ' * 5,
        },
        {
            'debt_id': 'd2', 'kind': 'alignment', 'atom_ids': ['000002'],
            'source_texts': ['第二段'], 'current_translation': 'Второй абзац',
            'left_source_context': '前文' * 20, 'left_target_context': repeated,
            'right_source_context': '另一段' * 15, 'right_target_context': 'Другой правый контекст ' * 4,
        },
    ]
    return (
        'You are a Russian literary translation recovery engine.\n'
        'ALIGNMENT contract.\n\n'
        'STYLE_GUIDANCE:\nЛитературный русский без потерь.\n\n'
        'GLOSSARY_CONTEXT:\nREQUIRED: 魔法 -> магия\n\n'
        'REPAIR_JOBS_JSON:\n' + json.dumps(jobs, ensure_ascii=False, separators=(',', ':'))
    )


def test_alignment_profiler_breaks_prompt_into_sections_jobs_and_reuse():
    profile = RunDiagnostics._profile_alignment_prompt(_alignment_prompt())
    assert profile['parse_status'] == 'ok'
    assert profile['jobs']['count'] == 2
    assert profile['prompt']['provider_json_string_bytes'] > profile['prompt']['utf8_bytes']
    assert profile['sections']['repair_jobs_json']['provider_json_string_bytes'] > 0
    fields = profile['jobs']['field_totals_provider_json_bytes']
    assert fields['source_values'] > 0
    assert fields['current_target'] > 0
    assert fields['left_target_context'] > 0
    assert profile['reuse']['contexts']['exact_duplicate_value_bytes'] > 0
    assert profile['reuse']['contexts']['exact_duplicate_ratio'] > 0
    assert profile['reuse']['contexts']['sampled_overlap_ratio'] > 0
    assert len(profile['jobs']['per_job']) == 2
    assert all('provider_json_string_bytes' in row for row in profile['jobs']['per_job'])


def test_alignment_profiler_persists_profile_and_only_one_prompt_sample(tmp_path):
    diagnostics = RunDiagnostics('session-align', {'diagnostics_folder': str(tmp_path), 'diagnostics_level': 'normal'})
    worker = SimpleNamespace(
        api_provider_name='Gemini', model_id='model', worker_id='worker', api_key='secret-key',
        prompt_builder=SimpleNamespace(system_instruction=None, last_compiled_translation_context=None),
    )
    prompt = _alignment_prompt()
    first = diagnostics.start_api_call(
        worker, prompt, '[DEBT-PACK] alignment jobs=2', allow_incomplete=False, use_stream=False,
        debug=False, max_output_tokens=8192, request_role='alignment_repair',
    )
    second = diagnostics.start_api_call(
        worker, prompt, '[DEBT-PACK] alignment jobs=2', allow_incomplete=False, use_stream=False,
        debug=False, max_output_tokens=8192, request_role='alignment_repair',
    )
    first_dir = diagnostics.attempts_dir / f'{first:06d}'
    second_dir = diagnostics.attempts_dir / f'{second:06d}'
    assert (first_dir / 'alignment_payload_profile.json').exists()
    assert (second_dir / 'alignment_payload_profile.json').exists()
    assert (first_dir / 'alignment_prompt_sample.txt').exists()
    assert not (second_dir / 'alignment_prompt_sample.txt').exists()
    payload = json.loads((first_dir / 'alignment_payload_profile.json').read_text(encoding='utf-8'))
    assert payload['jobs']['count'] == 2
    meta = json.loads((first_dir / 'meta.json').read_text(encoding='utf-8'))
    assert meta['alignment_payload_profile']['parse_status'] == 'ok'


def test_alignment_payload_telemetry_aggregates_profiled_calls(tmp_path):
    diagnostics = RunDiagnostics('session-align-summary', {'diagnostics_folder': str(tmp_path), 'diagnostics_level': 'normal'})
    worker = SimpleNamespace(
        api_provider_name='Gemini', model_id='model', worker_id='worker', api_key='secret-key',
        prompt_builder=SimpleNamespace(system_instruction=None, last_compiled_translation_context=None),
    )
    prompt = _alignment_prompt()
    for _ in range(2):
        diagnostics.start_api_call(
            worker, prompt, '[DEBT-PACK] alignment jobs=2', allow_incomplete=False, use_stream=False,
            debug=False, max_output_tokens=8192, request_role='alignment_repair',
        )
    telemetry = diagnostics._alignment_payload_telemetry_unlocked()
    assert telemetry['profiled_calls'] == 2
    assert telemetry['jobs'] == 4
    assert telemetry['prompt_provider_json_string_bytes'] > 0
    assert telemetry['sections_provider_json_bytes']['repair_jobs_json'] > 0
    assert telemetry['job_fields_provider_json_bytes']['current_target'] > 0
    assert telemetry['context_exact_duplicate_ratio'] > 0
    diagnostics._write_summary_unlocked()
    summary = json.loads((diagnostics.session_dir / 'summary.json').read_text(encoding='utf-8'))
    assert summary['alignment_payload_telemetry']['profiled_calls'] == 2
