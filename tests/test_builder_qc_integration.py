from full_cycle_app.quality import QcService


def test_builder_qc_detects_critical_chinese_and_llm_meta_leaks() -> None:
    # Проверяет, что новый редактор использует реальные critical detectors из builder QcService.
    service = QcService()
    chinese = service.run_chapter_checks({
        "id": 1,
        "chapter_no": 1,
        "title": "Глава 1",
        "body": ("Обычный русский текст. " * 20) + "这里还有中文残留。",
    })
    assert chinese["severity"] == "error", chinese
    assert "cn" in chinese["flags"], chinese

    llm = service.run_chapter_checks({
        "id": 2,
        "chapter_no": 2,
        "title": "Глава 2",
        "body": ("Обычный русский текст. " * 10) + "Как искусственный интеллект я не могу помочь выполнить этот запрос.",
    })
    assert llm["severity"] == "error", llm
    assert "llm_meta_leak" in llm["flags"], llm


def test_builder_qc_project_checks_detect_structure_and_duplicates() -> None:
    # Проверяет межглавные builder-проверки нумерации, одинакового заголовка и одинакового текста.
    service = QcService()
    body = "Достаточно длинный нормальный русский текст. " * 20
    chapters = [
        {"id": 1, "chapter_no": 1, "title": "Глава 1", "body": body, "qc_fast": {}},
        {"id": 2, "chapter_no": 3, "title": "Одинаковый заголовок", "body": body + " два", "qc_fast": {}},
        {"id": 3, "chapter_no": 4, "title": "Одинаковый заголовок", "body": body + " три", "qc_fast": {}},
        {"id": 4, "chapter_no": 5, "title": "Глава 5", "body": body + " четыре", "qc_fast": {}},
        {"id": 5, "chapter_no": 6, "title": "Глава 6", "body": body + " пять", "qc_fast": {}},
        {"id": 6, "chapter_no": 7, "title": "Глава 7", "body": body, "qc_fast": {}},
    ]
    result = service.run_for_project(chapters)
    assert "gap" in result[2]["flags"], result[2]
    assert "duplicate_title" in result[2]["flags"], result[2]
    assert "duplicate_title" in result[3]["flags"], result[3]
    assert "duplicate_body" in result[1]["flags"], result[1]
    assert "duplicate_body" in result[6]["flags"], result[6]
