# -*- coding: utf-8 -*-
# ---------------------------------------------------------------------------
# Инструменты для работы с EPUB
# ---------------------------------------------------------------------------
# Этот файл содержит классы и функции для создания и анализа EPUB-файлов.
# - EpubCreator: класс для сборки EPUB-файла из HTML-глав.
# - extract_number_from_path: функция для извлечения номера главы из имени файла.
# ---------------------------------------------------------------------------
import os
import posixpath
import re
import uuid
import mimetypes
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from contextlib import contextmanager
from ..api import config as api_config
try:
    from PyQt6.QtCore import Qt
except ImportError:
    Qt = None
from bs4 import BeautifulSoup
def _normalize_epub_internal_path(path: str) -> str:
    # Нормализует внутренний EPUB-путь в независимый от ОС POSIX-формат.
    normalized = posixpath.normpath(str(path).replace('\\', '/')).lstrip('/')
    return '' if normalized == '.' else normalized
def _validate_epub_relative_path(path: str) -> str:
    # Запрещает выход за package root при добавлении новых EPUB-ресурсов.
    normalized = _normalize_epub_internal_path(path)
    if not normalized or normalized == '..' or normalized.startswith('../'):
        raise ValueError(f'Некорректный внутренний EPUB-путь: {path}')
    return normalized
def _get_package_document_path(epub_zip_file) -> str:
    # Находит OPF package document через container.xml с fallback на единственный OPF.
    try:
        container_content = epub_zip_file.read('META-INF/container.xml')
        root = ET.fromstring(container_content)
        ns = {'cn': 'urn:oasis:names:tc:opendocument:xmlns:container'}
        rootfile = root.find('.//cn:rootfile', ns)
        if rootfile is not None and rootfile.attrib.get('full-path'):
            return _normalize_epub_internal_path(rootfile.attrib['full-path'])
    except (KeyError, ET.ParseError):
        pass
    opf_files = [_normalize_epub_internal_path(name) for name in epub_zip_file.namelist() if name.lower().endswith('.opf')]
    if len(opf_files) == 1:
        return opf_files[0]
    raise FileNotFoundError('OPF файл не найден однозначно.')
def _resolve_epub_reference(document_path: str, reference: str) -> str | None:
    # Разрешает относительную ссылку EPUB относительно файла, в котором она находится.
    if not reference:
        return None
    clean_reference = reference.split('#', 1)[0].split('?', 1)[0]
    if not clean_reference or '://' in clean_reference or clean_reference.startswith(('data:', 'mailto:')):
        return None
    document_dir = posixpath.dirname(_normalize_epub_internal_path(document_path))
    return _normalize_epub_internal_path(posixpath.join(document_dir, clean_reference))
def _xml_text(value) -> str:
    # Экранирует текстовое значение для XML metadata и NCX.
    return escape(str(value))
def _xml_attr(value) -> str:
    # Экранирует XML-значение для атрибута в двойных кавычках.
    return escape(str(value), {'"': '&quot;', "'": '&apos;'})
def _guess_epub_media_type(filename: str) -> str:
    # Определяет media-type ресурса EPUB с fallback для шрифтов и бинарных файлов.
    extension = posixpath.splitext(filename.lower())[1]
    explicit_types = {
        '.woff': 'font/woff', '.woff2': 'font/woff2', '.ttf': 'font/ttf', '.otf': 'font/otf',
        '.svg': 'image/svg+xml', '.js': 'application/javascript',
    }
    if extension in explicit_types:
        return explicit_types[extension]
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or 'application/octet-stream'
@contextmanager
def _open_owned_zip(path, mode='r', compression=zipfile.ZIP_STORED):
    # Владеет underlying file object явно, чтобы ZipFile не оставлял дескриптор открытым.
    if mode not in {'r', 'w'}:
        raise ValueError(f'Неподдерживаемый ZIP mode: {mode}')
    file_mode = 'rb' if mode == 'r' else 'wb'
    with open(path, file_mode) as file_obj:
        with zipfile.ZipFile(file_obj, mode, compression=compression) as archive:
            yield archive
class EpubUpdater:
    """
    Умный обновлятор EPUB. Заменяет файлы глав и интеллектуально обновляет
    все ссылки на них в OPF, NCX, NAV и других HTML/XHTML файлах,
    корректно обрабатывая относительные пути.
    Также умеет обновлять заголовки глав в TOC на основе содержимого <h1>.
    """
    def __init__(self, original_epub_path):
        # Инициализирует обновлятор для существующего EPUB-файла.
        if not os.path.exists(original_epub_path):
            raise FileNotFoundError(f"Исходный EPUB файл не найден: {original_epub_path}")
        self.original_epub_path = original_epub_path
        self.replacements = {}
    def add_replacement(self, internal_path, new_file_disk_path):
        # Регистрирует замену главы в каноническом POSIX internal-path формате.
        internal_path_zip_format = _validate_epub_relative_path(internal_path)
        self.replacements[internal_path_zip_format] = new_file_disk_path
    def update_and_save(self, output_path):
        # Обновляет EPUB, сохраняя POSIX internal paths, структуру ссылок и исходные ресурсы.
        replacement_paths = {}
        new_files_to_add = {}
        titles_update_map = {}
        for original_internal_path, new_file_disk_path in self.replacements.items():
            new_filename = os.path.basename(new_file_disk_path)
            new_internal_path = _validate_epub_relative_path(posixpath.join(posixpath.dirname(original_internal_path), new_filename))
            replacement_paths[original_internal_path] = new_internal_path
            new_files_to_add[new_internal_path] = new_file_disk_path
            try:
                with open(new_file_disk_path, 'r', encoding='utf-8') as f:
                    soup = BeautifulSoup(f.read(), 'html.parser')
                header = soup.find('h1') or soup.find('h2')
                if header and header.get_text().strip():
                    titles_update_map[new_internal_path] = header.get_text().strip()
            except (OSError, UnicodeError) as e:
                print(f"Warning: could not extract title from {new_filename}: {e}")
        modified_files = {}
        with _open_owned_zip(self.original_epub_path, 'r') as original_zip:
            for item in original_zip.infolist():
                if item.is_dir():
                    continue
                item_path = _normalize_epub_internal_path(item.filename)
                content_bytes = original_zip.read(item.filename)
                try:
                    content_str = content_bytes.decode('utf-8')
                except (UnicodeDecodeError, TypeError):
                    continue
                is_modified = False
                item_dir = posixpath.dirname(item_path)
                reference_pairs = []
                for old_internal_path, new_internal_path in replacement_paths.items():
                    old_reference = posixpath.relpath(old_internal_path, item_dir or '.')
                    new_reference = posixpath.relpath(new_internal_path, item_dir or '.')
                    reference_pairs.append((old_reference, new_reference))
                for old_reference, new_reference in sorted(reference_pairs, key=lambda pair: len(pair[0]), reverse=True):
                    if old_reference in content_str:
                        content_str = content_str.replace(old_reference, new_reference)
                        is_modified = True
                basename_lower = posixpath.basename(item_path).lower()
                if titles_update_map and basename_lower.endswith('.ncx'):
                    soup = BeautifulSoup(content_str, 'xml')
                    changed_ncx = False
                    for content_tag in soup.find_all('content'):
                        target_path = _resolve_epub_reference(item_path, content_tag.get('src'))
                        if target_path in titles_update_map:
                            nav_point = content_tag.find_parent('navPoint')
                            text_tag = nav_point.find('text') if nav_point else None
                            if text_tag:
                                text_tag.string = titles_update_map[target_path]
                                changed_ncx = True
                    if changed_ncx:
                        content_str = str(soup)
                        is_modified = True
                elif titles_update_map and ('nav' in basename_lower or 'toc' in basename_lower) and '<nav' in content_str:
                    soup = BeautifulSoup(content_str, 'html.parser')
                    changed_nav = False
                    for a_tag in soup.find_all('a', href=True):
                        target_path = _resolve_epub_reference(item_path, a_tag.get('href'))
                        if target_path in titles_update_map:
                            a_tag.string = titles_update_map[target_path]
                            changed_nav = True
                    if changed_nav:
                        content_str = str(soup)
                        is_modified = True
                if is_modified:
                    modified_files[item.filename] = content_str.encode('utf-8')
        final_new_files = {}
        for internal_path, disk_path in new_files_to_add.items():
            with open(disk_path, 'r', encoding='utf-8') as f:
                content = f.read()
            new_title = titles_update_map.get(internal_path)
            if new_title:
                soup = BeautifulSoup(content, 'html.parser')
                if soup.title:
                    soup.title.string = new_title
                elif soup.head:
                    new_tag = soup.new_tag('title')
                    new_tag.string = new_title
                    soup.head.append(new_tag)
                content = str(soup)
            final_new_files[internal_path] = content.encode('utf-8')
        in_place = os.path.normcase(os.path.abspath(output_path)) == os.path.normcase(os.path.abspath(self.original_epub_path))
        archive_output_path = f"{output_path}.{uuid.uuid4().hex}.tmp" if in_place else output_path
        try:
            with _open_owned_zip(self.original_epub_path, 'r') as original_zip:
                with _open_owned_zip(archive_output_path, 'w', zipfile.ZIP_DEFLATED) as new_zip:
                    for item in original_zip.infolist():
                        item_path = _normalize_epub_internal_path(item.filename)
                        if item_path in replacement_paths:
                            continue
                        if item.filename in modified_files:
                            new_zip.writestr(item, modified_files[item.filename])
                        else:
                            new_zip.writestr(item, original_zip.read(item.filename))
                    for internal_path, content_bytes in final_new_files.items():
                        new_zip.writestr(internal_path, content_bytes)
            if in_place:
                os.replace(archive_output_path, output_path)
        finally:
            if in_place and os.path.exists(archive_output_path):
                try:
                    os.remove(archive_output_path)
                except OSError:
                    pass
        print(f"Обновленный EPUB сохранен в: {output_path}")
class EpubCreator:
    """Создает EPUB файл версии 2 из HTML глав."""
    def __init__(self, title, author="Unknown", language="ru"):
        # Инициализирует метаданные, главы и дополнительные package-ресурсы нового EPUB.
        self.title = title
        self.author = author
        self.language = language
        self.chapters = []
        self.resources = {}
        self.uuid = str(uuid.uuid4())
        self.cover_image_path = None
        self.cover_mime = None
    def set_cover(self, file_path):
        # Устанавливает обложку и определяет ее MIME type.
        """Устанавливает изображение обложки."""
        if os.path.exists(file_path):
            self.cover_image_path = file_path
            mime, _ = mimetypes.guess_type(file_path)
            self.cover_mime = mime or 'image/jpeg'
    def add_resource(self, filename: str, content: bytes, media_type: str | None = None) -> None:
        # Добавляет бинарный или текстовый ресурс относительно package root нового EPUB.
        normalized = _validate_epub_relative_path(filename)
        self.resources[normalized] = {'content': content, 'media_type': media_type or _guess_epub_media_type(normalized)}
    def import_resources_from_epub(self, original_epub_path: str) -> str:
        # Копирует non-document ресурсы исходного EPUB и возвращает его package root.
        with _open_owned_zip(original_epub_path, 'r') as source_zip:
            package_document = _get_package_document_path(source_zip)
            package_root = posixpath.dirname(package_document)
            for item in source_zip.infolist():
                if item.is_dir():
                    continue
                internal_path = _normalize_epub_internal_path(item.filename)
                if internal_path in ('mimetype', package_document) or internal_path.startswith('META-INF/'):
                    continue
                if package_root and not internal_path.startswith(package_root + '/'):
                    continue
                relative_path = posixpath.relpath(internal_path, package_root or '.')
                lower_path = relative_path.lower()
                if lower_path.endswith(('.html', '.xhtml', '.htm', '.opf', '.ncx')):
                    continue
                self.add_resource(relative_path, source_zip.read(item.filename))
        return package_root
    def add_chapter(self, filename, content, title):
        # Добавляет главу с POSIX package-relative путем и стабильным manifest id.
        normalized = _validate_epub_relative_path(filename)
        self.chapters.append({'filename': normalized, 'content': content, 'title': title, 'id': f'chapter{len(self.chapters) + 1}'})
    def create_epub(self, output_path):
        # Создает валидный EPUB с первым несжатым mimetype, manifest-ресурсами и главами.
        cover_filename = f"cover{os.path.splitext(self.cover_image_path)[1]}" if self.cover_image_path else None
        with _open_owned_zip(output_path, 'w', zipfile.ZIP_DEFLATED) as epub:
            epub.writestr('mimetype', 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
            epub.writestr('META-INF/container.xml', self._create_container())
            epub.writestr('OEBPS/content.opf', self._create_opf())
            epub.writestr('OEBPS/toc.ncx', self._create_ncx())
            if 'styles.css' not in self.resources:
                epub.writestr('OEBPS/styles.css', self._create_styles())
            for filename, resource in self.resources.items():
                if cover_filename and filename == cover_filename:
                    continue
                epub.writestr(f'OEBPS/{filename}', resource['content'])
            for chapter in self.chapters:
                epub.writestr(f'OEBPS/{chapter["filename"]}', chapter['content'])
            if self.cover_image_path:
                with open(self.cover_image_path, 'rb') as f:
                    epub.writestr(f'OEBPS/{cover_filename}', f.read())
    def _create_container(self):
        # Формирует META-INF/container.xml для package document нового EPUB.
        return '''<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
    <rootfiles>
        <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
    </rootfiles>
</container>'''
    def _create_opf(self):
        # Формирует XML package document с экранированными metadata и полным manifest.
        opf = f'''<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="BookID" version="2.0">
    <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
        <dc:title>{_xml_text(self.title)}</dc:title>
        <dc:creator>{_xml_text(self.author)}</dc:creator>
        <dc:language>{_xml_text(self.language)}</dc:language>
        <dc:identifier id="BookID">urn:uuid:{_xml_text(self.uuid)}</dc:identifier>'''
        if self.cover_image_path:
            opf += '\n        <meta name="cover" content="cover-image"/>'
        opf += '''
    </metadata>
    <manifest>
        <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'''
        if 'styles.css' not in self.resources:
            opf += '\n        <item id="styles" href="styles.css" media-type="text/css"/>'
        cover_filename = f"cover{os.path.splitext(self.cover_image_path)[1]}" if self.cover_image_path else None
        if self.cover_image_path:
            opf += f'\n        <item id="cover-image" href="{_xml_attr(cover_filename)}" media-type="{_xml_attr(self.cover_mime)}"/>'
        resource_index = 1
        for filename, resource in self.resources.items():
            if cover_filename and filename == cover_filename:
                continue
            resource_id = 'styles' if filename == 'styles.css' else f'resource{resource_index}'
            if filename != 'styles.css':
                resource_index += 1
            opf += f'\n        <item id="{_xml_attr(resource_id)}" href="{_xml_attr(filename)}" media-type="{_xml_attr(resource["media_type"])}"/>'
        for chapter in self.chapters:
            opf += f'\n        <item id="{_xml_attr(chapter["id"])}" href="{_xml_attr(chapter["filename"])}" media-type="application/xhtml+xml"/>'
        opf += '\n    </manifest>\n    <spine toc="ncx">'
        for chapter in self.chapters:
            opf += f'\n        <itemref idref="{_xml_attr(chapter["id"])}"/>'
        opf += '\n    </spine>\n</package>'
        return opf
    def _create_ncx(self):
        # Формирует NCX с экранированными заголовками и package-relative путями глав.
        ncx = f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
    <head>
        <meta name="dtb:uid" content="urn:uuid:{_xml_attr(self.uuid)}"/>
        <meta name="dtb:depth" content="1"/>
        <meta name="dtb:totalPageCount" content="0"/>
        <meta name="dtb:maxPageNumber" content="0"/>
    </head>
    <docTitle><text>{_xml_text(self.title)}</text></docTitle>
    <navMap>'''
        for i, chapter in enumerate(self.chapters):
            ncx += f'''
        <navPoint id="navPoint-{i+1}" playOrder="{i+1}">
            <navLabel><text>{_xml_text(chapter["title"])}</text></navLabel>
            <content src="{_xml_attr(chapter["filename"])}"/>
        </navPoint>'''
        ncx += '\n    </navMap>\n</ncx>'
        return ncx
    def _create_styles(self):
        # Возвращает fallback stylesheet, когда исходный EPUB не дал собственный styles.css.
        return '''body { font-family: Georgia, serif; } p { text-indent: 1.5em; margin: 0; }'''
def _get_path_from_item(item):
    """Вспомогательная функция для извлечения пути из разных типов объектов."""
    if isinstance(item, str):
        return item
    if hasattr(item, 'internal_path'): # Для SortableChapterItem
        return item.internal_path
    if hasattr(item, 'data'): # Для QListWidgetItem
        user_data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(user_data, str):
            return user_data
    return ""
def extract_number_from_path(item):
    """
    Извлекает ПЕРВОЕ число из имени файла для естественной числовой сортировки.
    Универсальная версия: работает со строками и объектами Qt.
    """
    path = _get_path_from_item(item)
    filename = os.path.basename(path)
    match = re.search(r"(\d+)", filename)
    if match:
        try:
            return int(match.group(1))
        except (ValueError, IndexError):
            return float("inf")
    return float("inf")
def extract_number_from_path_reversed(item):
    """
    Извлекает ПОСЛЕДНЕЕ число из имени файла для обратной сортировки.
    Универсальная версия: работает со строками и объектами Qt.
    """
    path = _get_path_from_item(item)
    filename = os.path.basename(path)
    matches = re.findall(r"(\d+)", filename)
    if matches:
        try:
            return int(matches[-1])
        except (ValueError, IndexError):
            return float("inf")
    return float("inf")
def _chapter_sort_key(item):
    # Добавляет стабильный POSIX-path tie-breaker к естественной сортировке по номеру главы.
    path = _get_path_from_item(item).replace('\\', '/')
    return extract_number_from_path(item), path.casefold(), path
def get_epub_chapter_order(epub_path, return_method=False):
    # Возвращает порядок переводимых EPUB-глав, владея archive handle внутри функции.
    """
    Анализирует EPUB и возвращает канонический порядок глав и метод сортировки.
    Версия 2.0: Игнорирует служебные навигационные файлы (nav.xhtml).
    """
    try:
        with _open_owned_zip(epub_path, 'r') as epub_zip:
            all_html_files = set()
            for name in epub_zip.namelist():
                lower_name = name.lower()
                if lower_name.endswith(('.html', '.xhtml', '.htm')) and not name.startswith('__MACOSX'):
                    # --- НАЧАЛО НОВОЙ ЛОГИКИ ФИЛЬТРАЦИИ ---
                    # 1. Простая проверка по имени
                    basename = os.path.basename(lower_name)
                    if basename in ('nav.xhtml', 'toc.html', 'cover.xhtml'):
                        continue
                    # 2. Проверка по содержимому (более надежная)
                    try:
                        # Читаем только небольшой фрагмент файла для скорости
                        content_sample = epub_zip.read(name)[:1024].decode('utf-8', errors='ignore')
                        if '<nav' in content_sample and 'epub:type="toc"' in content_sample:
                            continue
                    except (KeyError, OSError, RuntimeError, zipfile.BadZipFile):
                        # Если member не читается, оставляем его кандидатом и позволяем дальнейшей обработке решить судьбу файла.
                        pass
                    # Если все проверки пройдены, добавляем файл
                    all_html_files.add(name)
                    # --- КОНЕЦ НОВОЙ ЛОГИКИ ФИЛЬТРАЦИИ ---
            spine_order = _get_spine_order_from_zip(epub_zip)
            if spine_order:
                # Фильтруем spine_order, чтобы убедиться, что в него не попали служебные файлы, которые мы отсеяли
                filtered_spine = [p for p in spine_order if p in all_html_files]
                ordered_chapters = filtered_spine
                unspined_chapters = all_html_files - set(ordered_chapters)
                if unspined_chapters:
                    ordered_chapters.extend(sorted(unspined_chapters, key=_chapter_sort_key))
                return (ordered_chapters, 'spine') if return_method else ordered_chapters
            else:
                sorted_by_name = sorted(all_html_files, key=_chapter_sort_key)
                return (sorted_by_name, 'filename') if return_method else sorted_by_name
    except (OSError, RuntimeError, zipfile.BadZipFile) as e:
        print(f"[ERROR] Критическая ошибка при чтении порядка глав из {epub_path}: {e}")
        return ([], 'error') if return_method else []
def _get_spine_order_from_zip(epub_zip_file):
    # Читает spine через POSIX package paths независимо от платформы запуска.
    try:
        opf_path = _get_package_document_path(epub_zip_file)
        opf_dir = posixpath.dirname(opf_path)
        opf_content = epub_zip_file.read(opf_path)
        opf_root = ET.fromstring(opf_content)
        opf_ns = {'opf': 'http://www.idpf.org/2007/opf'}
        manifest_items = {}
        for item in opf_root.findall('.//opf:manifest/opf:item', opf_ns):
            item_id = item.attrib.get('id')
            href = item.attrib.get('href')
            if item_id and href:
                full_href = _normalize_epub_internal_path(posixpath.join(opf_dir, href.split('#', 1)[0]))
                manifest_items[item_id] = full_href
        spine_order = []
        for itemref in opf_root.findall('.//opf:spine/opf:itemref', opf_ns):
            idref = itemref.attrib.get('idref')
            if idref in manifest_items:
                spine_order.append(manifest_items[idref])
        return spine_order
    except (KeyError, ET.ParseError, FileNotFoundError, AttributeError) as e:
        print(f"[WARN] Не удалось прочитать spine из EPUB: {e}.")
        return None
def calculate_potential_output_size(html_content, is_cjk):
    """
    Вычисляет потенциальный размер ответа модели на основе содержимого HTML.
    Возвращает кортеж: (общий_потенциальный_размер, размер_тегов).
    """
    try:
        soup = BeautifulSoup(html_content, 'html.parser')
        visible_text = soup.get_text()
        len_html = len(html_content)
        len_text = len(visible_text)
        len_tags = len_html - len_text
        # --- ИЗМЕНЕНИЕ: Используем новые, "чистые" лингвистические константы ---
        multiplier = (
            api_config.CJK_EXPANSION_FACTOR 
            if is_cjk else 
            api_config.ALPHABETIC_EXPANSION_FACTOR
        )
        potential_text_size = len_text * multiplier
        total_potential_size = len_tags + potential_text_size
        return total_potential_size, len_tags
    except Exception:
        # В случае ошибки возвращаем простой размер и предполагаем, что тегов нет
        return len(html_content) * 2, 0
def get_epub_chapter_sizes_with_cache(project_manager, epub_path, return_cache_status=False):
    # Читает размеры EPUB-глав без внешних file handles и переиспользует валидный project cache.
    """
    Получает ОБЩИЙ размер глав в символах, используя "ДНК" файла для кэширования.
    Возвращает словарь {internal_path: total_chars}.
    Улучшения:
    1. Sanity Check: проверяет реальное количество символов в 3 точках (начало, середина, конец),
       чтобы убедиться, что кэш не врет.
    """
    if not project_manager or not epub_path or not os.path.exists(epub_path):
        return ({}, False) if return_cache_status else {}
    try:
        epub_stat = os.stat(epub_path)
        current_epub_name = os.path.basename(epub_path)
        current_epub_size = epub_stat.st_size
        # Получаем список файлов внутри
        with _open_owned_zip(epub_path, 'r') as zf:
            # Собираем список файлов и их сжатых размеров для контрольной суммы
            chapter_info_list = [
                (info.filename, info.file_size)
                for info in zf.infolist() 
                if info.filename.lower().endswith(('.html', '.xhtml', '.htm'))
            ]
        # Считаем чексумму по размерам файлов внутри архива
        current_content_checksum = sum(size for _, size in chapter_info_list)
    except (zipfile.BadZipFile, FileNotFoundError) as e:
        print(f"[ERROR] Не удалось прочитать EPUB для создания отпечатка: {e}")
        return ({}, False) if return_cache_status else {}
    cache_data = project_manager.load_size_cache()
    is_cache_valid = False
    final_sizes = {}
    # --- ЭТАП 1: Проверка метаданных ---
    if cache_data and isinstance(cache_data, dict):
        metadata = cache_data.get('metadata', {})
        if (metadata.get('epub_name') == current_epub_name and
            metadata.get('epub_size') == current_epub_size and
            metadata.get('content_checksum') == current_content_checksum):
            cached_sizes = cache_data.get('sizes', {})
            # --- ЭТАП 2: SANITY CHECK (Выборочная проверка контента) ---
            # Даже если метаданные совпали, проверим 3 случайных файла (начало, середина, конец),
            # чтобы убедиться, что символы считаются так же.
            try:
                sorted_keys = sorted(cached_sizes.keys())
                if sorted_keys:
                    # Выбираем индексы для проверки: 0, середина, последний
                    indices_to_check = {0, len(sorted_keys) // 2, len(sorted_keys) - 1}
                    with _open_owned_zip(epub_path, 'r') as zf:
                        all_samples_match = True
                        for idx in indices_to_check:
                            if idx < 0 or idx >= len(sorted_keys): continue
                            check_path = sorted_keys[idx]
                            cached_val = cached_sizes[check_path]
                            # Читаем реально
                            real_content = zf.read(check_path).decode('utf-8', errors='ignore')
                            real_len = len(real_content)
                            if abs(real_len - cached_val) > 5: # Допускаем крошечную погрешность, но лучше точное совпадение
                                print(f"[CACHE] Несовпадение в '{check_path}': кэш={cached_val}, реально={real_len}. Сброс.")
                                all_samples_match = False
                                break
                        if all_samples_match:
                            is_cache_valid = True
                            final_sizes = cached_sizes
            except Exception as e:
                print(f"[CACHE] Ошибка при Sanity Check: {e}. Сброс кэша.")
                is_cache_valid = False
    if is_cache_valid:
        return (final_sizes, True) if return_cache_status else final_sizes
    print("[CACHE] Кэш размеров невалиден или отсутствует, выполняется полный пересчет...")
    final_sizes = {}
    try:
        with _open_owned_zip(epub_path, 'r') as zf:
            # Перебираем сохраненный ранее список файлов
            for fname, _ in chapter_info_list:
                content_str = zf.read(fname).decode('utf-8', errors='ignore')
                final_sizes[fname] = len(content_str)
    except Exception as e:
        print(f"[ERROR] Не удалось пересчитать размеры глав: {e}")
        return ({}, False) if return_cache_status else {}
    new_cache_data = {
        'metadata': {
            'epub_name': current_epub_name,
            'epub_size': current_epub_size,
            'content_checksum': current_content_checksum
        },
        'sizes': final_sizes
    }
    project_manager.save_size_cache(new_cache_data)
    return (final_sizes, False) if return_cache_status else final_sizes
# Добавить в full_cycle_app.translation.gemini/utils/epub_tools.py
def get_chapter_fingerprint(epub_zip, internal_path):
    """
    Извлекает 'отпечаток' главы: заголовок, title и примерную длину текста.
    """
    try:
        from bs4 import BeautifulSoup
        raw_content = epub_zip.read(internal_path).decode('utf-8', errors='ignore')
        soup = BeautifulSoup(raw_content, 'html.parser')
        # 1. Заголовок из тега <title>
        title_tag = soup.find('title')
        title_text = title_tag.get_text().strip() if title_tag else ""
        # 2. Текст из первого попавшегося H-тега
        h_tag = soup.find(['h1', 'h2', 'h3'])
        h_text = h_tag.get_text().strip() if h_tag else ""
        # 3. Чистая длина текста (без тегов)
        clean_text = soup.get_text()
        # Убираем лишние пробелы для более точного сравнения длины
        clean_text = " ".join(clean_text.split())
        return {
            'title': title_text,
            'h1': h_text,
            'length': len(clean_text)
        }
    except Exception:
        return None
def compare_epubs_for_swap(old_epub_path, new_epub_path):
    # Сравнивает EPUB через явно owned archive handles и возвращает path-level swap status.
    """
    Сравнивает два EPUB файла. 
    Возвращает словарь { internal_path: status }, где status:
    - 'match': Текст совпадает (можно оставить перевод)
    - 'mismatch': Текст изменился (нужно удалить перевод)
    - 'new': Появилась новая глава
    """
    results = {}
    try:
        with _open_owned_zip(old_epub_path, 'r') as old_zf, \
             _open_owned_zip(new_epub_path, 'r') as new_zf:
            old_chapters = get_epub_chapter_order(old_epub_path)
            new_chapters = get_epub_chapter_order(new_epub_path)
            new_chapters_set = set(new_chapters)
            for path in new_chapters:
                if path not in old_chapters:
                    results[path] = 'new'
                    continue
                # Если путь совпал, сравниваем содержимое
                old_fp = get_chapter_fingerprint(old_zf, path)
                new_fp = get_chapter_fingerprint(new_zf, path)
                if not old_fp or not new_fp:
                    results[path] = 'mismatch'
                    continue
                # Критерии сходства:
                # 1. Либо совпадают заголовки (h1 или title)
                # 2. И при этом разница в длине текста не более 50 символов
                titles_match = (old_fp['title'] == new_fp['title'] and old_fp['title'] != "") or \
                               (old_fp['h1'] == new_fp['h1'] and old_fp['h1'] != "")
                len_diff = abs(old_fp['length'] - new_fp['length'])
                if titles_match and len_diff <= 50:
                    results[path] = 'match'
                else:
                    results[path] = 'mismatch'
    except Exception as e:
        print(f"[COMPARE ERROR] {e}")
        return None
    return results