from full_cycle_app.rulate.project_resolver import (
    canonical_rulate_book_url,
    extract_rulate_book_id,
    parse_rulate_project_html,
)


def test_extract_rulate_book_id_accepts_url_and_numeric_id() -> None:
    # Проверяет оба допустимых способа регистрации Rulate проекта.
    assert extract_rulate_book_id("https://tl.rulate.ru/book/150269") == 150269
    assert extract_rulate_book_id("150269") == 150269
    assert canonical_rulate_book_url("150269") == "https://tl.rulate.ru/book/150269"


def test_parse_rulate_project_html_reads_title_and_unique_chapters() -> None:
    # Проверяет извлечение русского заголовка и дедупликацию chapter href одного проекта.
    html = """
    <html><head><title>Fallback | Rulate</title></head><body>
      <h1>Бэтмен разрушил мой план разбогатеть</h1>
      <table>
        <tr><td><a href="/book/150269/8624966/ready_new">Глава 1</a></td><td><a href="/book/150269/8624966/ready_new">читать</a></td></tr>
        <tr><td><a href="https://tl.rulate.ru/book/150269/8624967/ready_new">Глава 2</a></td></tr>
        <tr><td><a href="/book/999/1/ready_new">Чужая книга</a></td></tr>
      </table>
    </body></html>
    """
    info = parse_rulate_project_html(raw_url="https://tl.rulate.ru/book/150269", html_text=html)
    assert info.book_id == 150269
    assert info.title_ru == "Бэтмен разрушил мой план разбогатеть"
    assert info.chapter_count == 2
