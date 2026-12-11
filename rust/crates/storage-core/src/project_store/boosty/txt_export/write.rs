//! UTF-8 BOM, exact body bytes and separate copy-friendly metadata.
use super::super::txt_model::TxtExportOptions;
use super::part::Part;
use crate::{project_store::boosty::csv, Result};
use std::{
    fs::{File, OpenOptions},
    io::{BufWriter, Write},
    path::Path,
};

const HEADER: [&str; 9] = [
    "Часть",
    "Файл TXT",
    "Заголовок для Boosty",
    "Главы",
    "Символов",
    "Статус в программе",
    "Плановая дата",
    "Доступ",
    "Уровень подписки",
];

fn file(root: &Path, name: &str) -> Result<BufWriter<File>> {
    let mut out = BufWriter::new(
        OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(root.join(name))?,
    );
    out.write_all(b"\xef\xbb\xbf")?;
    Ok(out)
}

fn finish(mut out: BufWriter<File>) -> Result<()> {
    out.flush()?;
    out.get_ref().sync_all()?;
    Ok(())
}

fn heading(out: &mut impl Write, options: &TxtExportOptions<'_>, count: usize) -> Result<()> {
    let rulate = if options.rulate_book_id > 0 {
        options.rulate_book_id.to_string()
    } else {
        "не задан".into()
    };
    let creator = if options.creator_slug.is_empty() {
        "не задан"
    } else {
        options.creator_slug
    };
    write!(
        out,
        "Книга: {}\nRulate ID: {rulate}\nBoosty: {creator}\nКоличество частей: {count}\n\n",
        options.book_title
    )?;
    out.write_all(
        concat!(
        "В файлах частей находится ТОЛЬКО текст поста с заголовками глав, без заголовка Boosty.\n",
        "Заголовок поста и плановые дата/доступ указаны ниже отдельно.\n",
        "Экспорт TXT не публикует посты и не изменяет их статусы в программе.\n",
        "Статус 'uncertain' означает: сначала проверьте Boosty, чтобы не создать дубль.\n\n"
    )
        .as_bytes(),
    )?;
    Ok(())
}

fn index_part(out: &mut impl Write, part: &Part<'_>, name: &str) -> Result<()> {
    let level = if part.level.is_empty() {
        String::new()
    } else {
        format!(" / {}", part.level)
    };
    write!(out, "Часть {} — главы {}\nЗаголовок Boosty: {}\nФайл TXT: {name}\nСтатус в программе: {}\nПлановая дата: {}\nДоступ: {}{level}\n",
        part.number, part.range(), part.title, part.status, part.date, part.access)?;
    Ok(())
}

fn write_part(
    root: &Path,
    part: &Part<'_>,
    index: &mut impl Write,
    plan: &mut impl Write,
) -> Result<usize> {
    let name = part.filename();
    let count = part.body.chars().count();
    let mut body = file(root, &name)?;
    body.write_all(part.body.as_bytes())?;
    finish(body)?;
    index_part(index, part, &name)?;
    csv::row(
        plan,
        [
            part.number.to_string().as_str(),
            name.as_str(),
            part.title,
            part.range().as_str(),
            count.to_string().as_str(),
            part.status,
            part.date.as_str(),
            part.access,
            part.level.as_str(),
        ],
    )?;
    Ok(count)
}

pub(super) fn batch(
    root: &Path,
    parts: &[Part<'_>],
    options: &TxtExportOptions<'_>,
    mut progress: impl FnMut(usize, usize) -> Result<()>,
) -> Result<usize> {
    let mut index = file(root, "00_ЗАГОЛОВКИ_И_ДАТЫ.txt")?;
    let mut plan = file(root, "00_ПЛАН_ЧАСТЕЙ.csv")?;
    heading(&mut index, options, parts.len())?;
    csv::row(&mut plan, HEADER)?;
    let mut total = 0usize;
    for (offset, part) in parts.iter().enumerate() {
        if offset != 0 {
            index.write_all(b"\n")?;
        }
        total = total
            .checked_add(write_part(root, part, &mut index, &mut plan)?)
            .ok_or("Boosty TXT character count overflow")?;
        progress(offset + 1, parts.len())?;
    }
    finish(plan)?;
    finish(index)?;
    Ok(total)
}
