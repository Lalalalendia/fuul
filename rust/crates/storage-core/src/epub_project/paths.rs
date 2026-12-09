//! Safe project-relative path resolution and original translation_map format.
use crate::{settings_io, Result};
use serde_json::{json, Value};
use std::{
    fs,
    path::{Component, Path, PathBuf},
};

pub(super) struct Target {
    pub root: PathBuf,
    pub map: PathBuf,
    pub output: PathBuf,
    pub relative: String,
}

fn regular_or_missing(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => Ok(()),
        Ok(_) => Err("expected regular project file".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
    }
}

fn clean_component(value: &str) -> bool {
    !value.is_empty()
        && !matches!(value, "." | "..")
        && !value.contains(['/', '\\', ':', '\0'])
        && !value.ends_with(['.', ' '])
}

fn append_directories(root: &Path, parts: &Path) -> Result<PathBuf> {
    let mut out = root.to_path_buf();
    for component in parts.components() {
        let Component::Normal(name) = component else {
            return Err("output directory must be project-relative".into());
        };
        if !name.to_str().is_some_and(clean_component) {
            return Err("invalid output directory component".into());
        }
        out.push(name);
        match fs::symlink_metadata(&out) {
            Ok(meta) if meta.is_dir() && !meta.file_type().is_symlink() => {}
            Ok(_) => return Err("output directory must not be a symlink".into()),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => fs::create_dir(&out)?,
            Err(error) => return Err(error.into()),
        }
    }
    Ok(out)
}

fn protect_output(root: &Path, map: &Path, output: &Path, epub: &str) -> Result<()> {
    if output == map
        || output == root.join("translation_quality.sqlite")
        || output == root.join("translation_map.json.lock")
        || output == root.join("translation_quality.sqlite-wal")
        || output == root.join("translation_quality.sqlite-shm")
    {
        return Err("translation target conflicts with project metadata".into());
    }
    regular_or_missing(output)?;
    if output.canonicalize().ok() == Some(Path::new(epub).canonicalize()?) {
        return Err("translation cannot overwrite source EPUB".into());
    }
    Ok(())
}

impl Target {
    pub(super) fn new(
        project: &Path,
        output_directory: &Path,
        epub: &str,
        chapter: &str,
        suffix: &str,
    ) -> Result<Self> {
        if !clean_component(suffix) {
            return Err("unsafe translation suffix".into());
        }
        let chapter = chapter.replace('\\', "/");
        if !chapter.split('/').all(clean_component) {
            return Err("unsafe EPUB chapter path".into());
        }
        let chapter = Path::new(&chapter);
        let stem = chapter
            .file_stem()
            .and_then(|name| name.to_str())
            .ok_or("missing chapter stem")?;
        let filename = format!("{stem}{suffix}");
        if !clean_component(&filename) {
            return Err("invalid translated filename".into());
        }
        fs::create_dir_all(project)?;
        let root = project.canonicalize()?;
        let map = root.join("translation_map.json");
        regular_or_missing(&map)?;
        regular_or_missing(&root.join("translation_quality.sqlite"))?;
        let output_root = append_directories(&root, output_directory)?;
        let directory =
            append_directories(&output_root, chapter.parent().unwrap_or(Path::new("")))?;
        let output = directory.join(filename);
        protect_output(&root, &map, &output, epub)?;
        let relative = output
            .strip_prefix(&root)?
            .to_str()
            .ok_or("non-Unicode output path")?
            .replace('\\', "/");
        Ok(Self {
            root,
            map,
            output,
            relative,
        })
    }
}

pub(super) fn read_map(path: &Path) -> Result<Value> {
    match settings_io::read(path) {
        Ok(map)
            if map.as_object().is_some_and(|entries| {
                entries.values().all(|value| {
                    value
                        .as_object()
                        .is_some_and(|versions| versions.values().all(Value::is_string))
                })
            }) =>
        {
            Ok(map)
        }
        Ok(_) => Err("invalid translation map entries".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(json!({})),
        Err(error) => Err(error.into()),
    }
}

pub(super) fn register(map: &mut Value, chapter: &str, suffix: &str, relative: &str) -> Result<()> {
    let entries = map.as_object_mut().ok_or("invalid translation map")?;
    let versions = entries
        .entry(chapter.replace('\\', "/"))
        .or_insert_with(|| json!({}));
    versions
        .as_object_mut()
        .ok_or("invalid chapter versions")?
        .insert(suffix.to_owned(), json!(relative));
    Ok(())
}

pub(super) fn same_output(path: &Path, html: &str) -> Result<bool> {
    regular_or_missing(path)?;
    match fs::read(path) {
        Ok(bytes) => Ok(bytes == html.as_bytes()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

pub(super) fn check_output(path: &Path, html: &str, overwrite: bool) -> Result<()> {
    if !overwrite && path.exists() && !same_output(path, html)? {
        return Err("different existing translation requires explicit overwrite".into());
    }
    Ok(())
}
