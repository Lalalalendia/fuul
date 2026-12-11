"""Synthetic project card data shared by the Python GUI oracle and Rust parity probe."""


def seed_card(store, project, book):
    source_ids = []
    for suffix, indexes in (("primary", (2, 4, 5)), ("secondary", (7,))):
        source = store.add_or_update_source(
            project_id=project, source_book_id=book * 10 + len(source_ids) + 1,
            source_url=f"file:///reference/{book}-{suffix}.txt", domain="file",
            external_book_id=f"prepared-translations-project-{project}-{suffix}",
            toc_count=len(indexes),
        )
        store.save_source_chapters(project_source_id=source, chapters=[
            {"chapter_index": index, "chapter_title": f"章节 {index}",
             "chapter_url": f"file:///reference/{book}-{suffix}-{index}.txt",
             "source_text": "synthetic-source-body 甲乙丙", "parse_status": "saved"}
            for index in indexes
        ])
        source_ids.append(source)
    chapters = [
        {"rulate_chapter_id": book * 10 + 1, "chapter_number": 2,
         "chapter_title": "Глава 2", "chapter_url": f"https://tl.rulate.ru/book/{book}/1",
         "is_paid": False},
        {"rulate_chapter_id": book * 10 + 2, "chapter_number": 4,
         "chapter_title": "Глава 4", "chapter_url": f"https://tl.rulate.ru/book/{book}/2",
         "is_paid": True, "is_delayed": True, "scheduled_at": "2031-02-01T10:00:00"},
    ]
    store.replace_rulate_chapter_snapshot(project, chapters)
    store.save_rulate_chapter_text(project, book * 10 + 1, "<p>synthetic-rulate-body</p>")
    store.add_source_rulate_links(project, source_ids[0], [2, 4], [book * 10 + 1])
    store.replace_project_glossary(project, [{"original": "甲", "rus": "Первый", "note": "Эталон"}])
    return source_ids
