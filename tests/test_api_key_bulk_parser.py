from __future__ import annotations

from full_cycle_app.translation.api_keys import (
    filter_valid_api_keys,
    is_valid_gemini_api_key,
    parse_gemini_api_key_text,
    gemini_api_key_kind,
)


KEY_A = "AIza" + "A" * 35
KEY_B = "AIza" + "b" * 35
AUTH_A = "AQ." + "C" * 48
AUTH_B = "AQ." + "d" * 52


def test_gemini_key_validator_rejects_arbitrary_text_and_wrong_length() -> None:
    assert is_valid_gemini_api_key(KEY_A)
    assert not is_valid_gemini_api_key("Alza...")
    assert not is_valid_gemini_api_key("random text")
    assert not is_valid_gemini_api_key("AIza" + "A" * 34)
    assert not is_valid_gemini_api_key("AIza" + "A" * 36)


def test_bulk_parser_extracts_only_valid_keys_from_arbitrary_paste() -> None:
    report = parse_gemini_api_key_text(
        f"мусор до ключа\nGEMINI_API_KEY={KEY_A}\nне ключ вообще\n{KEY_B}; AIzaShort\n"
    )
    assert list(report.keys) == [KEY_A, KEY_B]
    assert report.invalid_candidate_count >= 1
    assert report.ignored_text is True


def test_bulk_parser_supports_whitespace_commas_env_and_deduplicates() -> None:
    report = parse_gemini_api_key_text(
        f"{KEY_A}, {KEY_B}; GOOGLE_API_KEY='{KEY_A}'"
    )
    assert list(report.keys) == [KEY_A, KEY_B]
    assert report.duplicate_count == 1


def test_provider_filter_rejects_malformed_gemini_keys_at_storage_boundary() -> None:
    assert filter_valid_api_keys(["garbage", KEY_A, "AIzaShort", KEY_A], "gemini") == [KEY_A]


def test_non_gemini_provider_filter_preserves_nonempty_tokens() -> None:
    assert filter_valid_api_keys(["token-a", "", " token-b ", "token-a"], "other") == ["token-a", "token-b"]


def test_bulk_parser_finds_keys_glued_inside_arbitrary_junk_without_boundaries() -> None:
    report = parse_gemini_api_key_text(
        f"prefixTEXT{KEY_A}suffixTEXT\n"
        f"https://example.invalid/?payload=xxx{KEY_B}yyy\n"
        f'{{"nested":"garbage{KEY_A}more-garbage"}}'
    )
    assert list(report.keys) == [KEY_A, KEY_B]
    assert report.duplicate_count == 1
    assert report.ignored_text is True


def test_bulk_parser_extracts_fixed_39_char_window_even_when_suffix_is_urlsafe() -> None:
    report = parse_gemini_api_key_text(f"xxx{KEY_A}EXTRA_URLSAFE_TEXT")
    assert list(report.keys) == [KEY_A]


def test_bulk_parser_still_reports_short_aiza_fragments_as_invalid() -> None:
    report = parse_gemini_api_key_text("junkAIzaShortmore junk")
    assert report.keys == ()
    assert report.invalid_candidate_count == 1


def test_authorization_key_format_is_supported_without_assuming_legacy_length() -> None:
    assert is_valid_gemini_api_key(AUTH_A)
    assert is_valid_gemini_api_key(AUTH_B)
    assert gemini_api_key_kind(AUTH_A) == "authorization"
    assert gemini_api_key_kind(KEY_A) == "standard"
    assert not is_valid_gemini_api_key("AQ.short")


def test_bulk_parser_extracts_aq_authorization_keys_from_json_env_and_logs() -> None:
    report = parse_gemini_api_key_text(
        f'log prefix {{"apiKey":"{AUTH_A}"}}\n'
        f'GOOGLE_API_KEY={AUTH_B}\n'
        f'noise {KEY_A} trailer'
    )
    assert list(report.keys) == [AUTH_A, AUTH_B, KEY_A]
    assert report.ignored_text is True


def test_bulk_parser_reports_short_aq_candidate_as_invalid() -> None:
    report = parse_gemini_api_key_text("random AQ.too_short random")
    assert report.keys == ()
    assert report.invalid_candidate_count == 1
