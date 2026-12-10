use serde_json::Value;

pub fn flag(v: &Value) -> bool {
    v.as_bool()
        .unwrap_or_else(|| v.as_i64().is_some_and(|n| n != 0))
}

pub fn title(project: &Value) -> &str {
    project["ad_title"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| project["title_ru"].as_str().unwrap_or("").trim())
}

pub fn pool_reason(
    project: &Value,
    mode: &str,
    min_book: i64,
    require_cover: bool,
) -> &'static str {
    let book = project["rulate_book_id"].as_i64().unwrap_or(0);
    if book <= 0 || project["title_ru"].as_str().unwrap_or("").trim().is_empty() {
        return "Нет ID или названия";
    }
    if flag(&project["ads_excluded"]) {
        return "Исключена из всей рекламы";
    }
    if mode == "new" {
        if flag(&project["ads_new_excluded"]) {
            return "Убрана из новых книг";
        }
        if !(flag(&project["ads_is_new"]) || min_book > 0 && book >= min_book) {
            return if min_book <= 0 {
                "Нет тега «новая»"
            } else {
                "Ниже порога, без тега"
            };
        }
    } else if mode != "all" {
        return "Неизвестный режим пула";
    }
    if require_cover
        && project["cover_url"]
            .as_str()
            .unwrap_or("")
            .trim()
            .is_empty()
    {
        return "Ожидает обложку";
    }
    ""
}
