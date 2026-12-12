"""Translated local test chapters only; no provider credentials or real requests."""


def seed_quality(store, source_ids):
    # Identical bodies across sources must not become cross-source duplicates.
    text = "Короткий перевод с остатком 甲."
    primary, secondary = source_ids
    assert store.save_chapter_translations(project_source_id=primary, translations=[
        {"chapter_index": 2, "translated_text": text, "translated_html": f"<p>{text}</p>"},
        {"chapter_index": 4, "translated_text": text, "translated_html": f"<p>{text}</p>"},
        {"chapter_index": 5, "translated_text": "   ", "translated_html": "<p> </p>"},
    ]) == 3
    assert store.save_chapter_translations(project_source_id=secondary, translations=[
        {"chapter_index": 7, "translated_text": text, "translated_html": f"<p>{text}</p>"},
    ]) == 1
    foreign = store.get_project_by_rulate_id(900004)
    pid = int(foreign["id"])
    source = store.add_or_update_source(
        project_id=pid, source_book_id=9000041, source_url="file:///reference/foreign-qc.txt",
        domain="file", external_book_id=f"prepared-translations-project-{pid}-foreign-qc",
        toc_count=1,
    )
    store.save_source_chapters(project_source_id=source, chapters=[
        {"chapter_index": 1, "chapter_title": "章节 1", "chapter_url": "file:///reference/foreign-qc-1.txt",
         "source_text": "甲", "parse_status": "saved"}
    ])
    assert store.save_chapter_translations(project_source_id=source, translations=[
        {"chapter_index": 1, "translated_text": "FOREIGN_QC_SENTINEL", "translated_html": "<p>FOREIGN_QC_SENTINEL</p>"}
    ]) == 1
