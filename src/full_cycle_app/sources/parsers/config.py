# -*- coding: utf-8 -*-
from __future__ import annotations

from full_cycle_app.sources.parsers.constants import CONFIG_PATH
from typing import List
from dataclasses import asdict
from dataclasses import dataclass
from full_cycle_app.common.utils import ensure_dir
import json
import os
import requests
import shutil

SELECTORS_REMOTE_URL = (
    "https://raw.githubusercontent.com/HeisLuka/trans/refs/heads/main/config_lxml_parser.json"
)

@dataclass
class SiteSelectors:
    title_css: List[str]
    content_css: List[str]
    next_css: List[str]
    remove_css: List[str]
    min_text_len: int = 300
    max_pages: int = 20  # N страниц: стартовая (1) + ещё N-1 по Next

DEFAULT_SELECTORS = SiteSelectors(
    title_css=["h1.hide720", "h1", ".chapter-title", ".title"],
    content_css=[".txtnav", "#txtcontent", ".content", ".page-content", ".con"],
    next_css=["a#next", "a.next", ".page_chapter a.next"],
    remove_css=["script", "style", "noscript", ".ads", ".ad", ".advert", "#ad", ".banner",     # 👇 реклама/adsense
    "ins.adsbygoogle",
    ".adsbygoogle",
    "[id*='ads']", "[class*='ads']",
    "[id*='google_ads']", "[class*='google_ads']",
    "[id*='ad_']", "[class*='ad_']",], 
    min_text_len=200,
    max_pages=20,
)

def _download_remote_config(url: str, timeout: int = 7) -> dict:
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    return data if isinstance(data, dict) else {}

def _normalize_selectors_cfg(raw: object) -> dict:
    """
    Мягкая миграция:
      - новый формат: { "host": {...}, ... } -> возвращаем как есть
      - старый формат: { ..., "selectors": { "host": {...} } } -> возвращаем cfg["selectors"]
      - иначе -> {}
    """
    if not isinstance(raw, dict):
        return {}

    # OLD: meta + selectors
    if isinstance(raw.get("selectors"), dict) and raw["selectors"]:
        return raw["selectors"]

    # NEW: flat selectors by host
    # (грубая проверка: ключ похож на домен, значение dict)
    if raw:
        k = next(iter(raw.keys()))
        if isinstance(k, str) and "." in k and isinstance(raw.get(k), dict):
            return raw

    return {}

def load_config() -> dict:
    """
    Возвращает ТОЛЬКО плоский dict селекторов: host -> selectors.
    Если на диске старый формат (с ключом 'selectors'), делаем мягкую миграцию:
      - извлекаем raw['selectors']
      - сохраняем назад уже в новом формате (CONFIG_PATH перезаписывается)
    """
    # 1) локальный config
    if os.path.isfile(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)

            cfg = _normalize_selectors_cfg(raw)

            # если это был старый формат — мигрируем на диск
            if isinstance(raw, dict) and isinstance(raw.get("selectors"), dict):
                try:
                    save_config(cfg)
                except Exception:
                    pass

            return cfg

        except Exception as e:
            # fallback на .bak
            bak = CONFIG_PATH + ".bak"
            if os.path.isfile(bak):
                try:
                    with open(bak, "r", encoding="utf-8") as f:
                        raw = json.load(f)

                    cfg = _normalize_selectors_cfg(raw)

                    # миграция и из .bak тоже допустима
                    if isinstance(raw, dict) and isinstance(raw.get("selectors"), dict):
                        try:
                            save_config(cfg)
                        except Exception:
                            pass

                    return cfg
                except Exception:
                    pass

            print(f"[WARN] Failed to read config: {e}")
            return {}

    # 2) локального файла нет → пробуем скачать remote
    try:
        remote_raw = _download_remote_config(SELECTORS_REMOTE_URL)
        cfg = _normalize_selectors_cfg(remote_raw)
        if cfg:
            try:
                ensure_dir(os.path.dirname(CONFIG_PATH))
            except Exception:
                pass
            try:
                save_config(cfg)
            except Exception:
                pass
            return cfg
    except Exception as e:
        print(f"[WARN] Failed to download remote selectors: {e}")

    # 3) совсем ничего нет
    return {}

def save_config(cfg: dict):
    # cfg уже является словарём доменов -> селекторы
    tmp = CONFIG_PATH + ".tmp"
    bak = CONFIG_PATH + ".bak"

    try:
        if os.path.isfile(CONFIG_PATH):
            try:
                shutil.copy2(CONFIG_PATH, bak)
            except Exception as e:
                print(f"[WARN] Failed to create config backup: {e}")

        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)

        os.replace(tmp, CONFIG_PATH)
    finally:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception:
            pass

def selectors_from_config(cfg: dict, host: str) -> SiteSelectors:
    sel = (cfg or {}).get(host)  # <-- плоско
    if not sel:
        return DEFAULT_SELECTORS
    base = asdict(DEFAULT_SELECTORS)
    base.update(sel)
    return SiteSelectors(**base)

def selectors_to_config(cfg: dict, host: str, sel: SiteSelectors):
    cfg[host] = asdict(sel)  # <-- плоско
