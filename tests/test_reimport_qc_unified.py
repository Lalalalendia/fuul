from full_cycle_app.quality import QcService


def test_fast_qc_includes_reimport_site_garbage_and_recap_detectors() -> None:
    # Защищает практические reimport-проверки поверх builder QC одной переведённой главы.
    service = QcService()
    body = (
        "Обычный русский сюжет развивается достаточно подробно. " * 12
        + "\n\nВ главе 57 хотите узнать краткое содержание? "
        + "Это рекламный анонс продолжения, который не относится к тексту произведения. " * 5
        + "\n\nПодписаться на Telegram"
    )
    qc = service.run_chapter_checks({"id": 1, "chapter_no": 1, "title": "第1章", "body": body})
    assert "recap_insert" in qc["flags"], qc
    assert "site_garbage" in qc["flags"], qc
    assert "bad_title" not in qc["flags"], "Chinese source title must not be treated as a broken Russian title"


def test_fast_qc_includes_reimport_broken_structure_detector() -> None:
    # Защищает reimport detector множества коротких строк без зависимости от полного project QC.
    service = QcService()
    body = "\n".join(f"строка {index}" for index in range(20))
    qc = service.run_chapter_checks({"id": 2, "chapter_no": 2, "title": "第2章", "body": body})
    assert "too_many_short_lines" in qc["flags"], qc
