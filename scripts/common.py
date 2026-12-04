"""Shared configuration, path resolution, JSON I/O, and localization helpers.

Directory layout (multi-language I18n EveryWhere style):
  Localization/
    en-US/
      Asset/
        084644_SubwayFreedomAssetPack.json
        112128_Street-Lights.json
    zh-HANS/
      Asset/
        084644_SubwayFreedomAssetPack.json
        112128_Street-Lights.json
    zh-HANT/
      Asset/
        ...
  work/
    snapshots/
      zh-HANS/
        112128_Street-Lights.json
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"

# Regexes for placeholders and rich-text tags that must remain intact during translation
PLACEHOLDER_RE = re.compile(r"\{[^{}]+\}|%[sdif]|%\([a-zA-Z0-9_]+\)[sdif]")
TAG_RE = re.compile(
    r"</?(?:br|b|i|u|s|p|span|color|size|sprite|align|a|mark|sup|sub|nobr|alpha|style)(?:=[^<>]*|\s*/?)>",
    re.IGNORECASE,
)
MOD_FOLDER_RE = re.compile(r"^(\d+)_(\d+)$")
INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
TRAILING_HEX_HASH_RE = re.compile(r"_[0-9a-fA-F]{12,}$")

CATEGORY_LABELS: Dict[str, str] = {
    "Asset": "资产包",
    "Mod": "功能模组",
}


def setup_console_utf8() -> None:
    """Prevent GBK/CP936 UnicodeEncodeError on Windows PowerShell/CMD."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def expand_path(raw: str, base_dir: Path = PROJECT_ROOT) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(raw))
    path = Path(expanded)
    if not path.is_absolute():
        path = (base_dir / path).resolve()
    return path


def load_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    path = config_path or DEFAULT_CONFIG_PATH
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}")
    data = read_json(path)
    base_dir = path.parent

    cs2_appdata = expand_path(
        data.get(
            "cs2_appdata_dir",
            r"%USERPROFILE%\AppData\LocalLow\Colossal Order\Cities Skylines II",
        ),
        base_dir,
    )
    mods_sub_raw = data.get("mods_subscribed_dir") or ""
    if mods_sub_raw:
        mods_subscribed = expand_path(mods_sub_raw, base_dir)
    else:
        pdx_mods_dir = cs2_appdata / ".cache" / "Mods" / "pdx_mods"
        legacy_mods_dir = cs2_appdata / ".cache" / "Mods" / "mods_subscribed"
        mods_subscribed = pdx_mods_dir if pdx_mods_dir.exists() else legacy_mods_dir

    local_mod_raw = data.get("local_mod_output_dir") or ""
    local_mod_output = expand_path(local_mod_raw, base_dir) if local_mod_raw else None

    localization_dir = expand_path(data.get("localization_dir", "Localization"), base_dir)
    category_dir = str(data.get("category_dir", "Asset"))
    raw_categories = data.get("categories")
    if isinstance(raw_categories, list) and raw_categories:
        categories = [str(c).strip() for c in raw_categories if str(c).strip()]
    else:
        categories = [category_dir]
    if category_dir not in categories:
        categories.insert(0, category_dir)
    snapshots_dir = expand_path(data.get("snapshots_dir", "work/snapshots"), base_dir)

    data["_paths"] = {
        "project_root": base_dir,
        "cs2_appdata_dir": cs2_appdata,
        "mods_subscribed_dir": mods_subscribed,
        "local_mod_output_dir": local_mod_output,
        "localization_dir": localization_dir,
        "category_dir": category_dir,
        "categories": categories,
        "snapshots_dir": snapshots_dir,
        "manifest_path": expand_path(data.get("manifest_path", "manifest.json"), base_dir),
        "glossary_path": expand_path(data.get("glossary_path", "glossary.json"), base_dir),
        "todo_path": expand_path(data.get("todo_path", "work/todo_translate.json"), base_dir),
        "baseline_en_path": expand_path(
            data.get("baseline_en_path", "work/vanilla_en.json"), base_dir
        ),
        "dump_en_path": expand_path(data.get("dump_en_path", "work/all_en.json"), base_dir),
        "release_notes_path": expand_path(
            data.get("release_notes_path", "work/RELEASE_NOTES.md"), base_dir
        ),
    }
    return data


def read_json(path: Path) -> Any:
    raw_bytes = path.read_bytes()
    text = raw_bytes.decode("utf-8-sig")
    return json.loads(text)


def write_json(path: Path, data: Any, sort_keys: bool = True) -> None:
    """Write deterministic UTF-8 (without BOM) JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=sort_keys) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def has_utf8_bom(path: Path) -> bool:
    with path.open("rb") as f:
        return f.read(3) == b"\xef\xbb\xbf"


def filter_asset_entries(
    entries: Dict[str, str], prefixes: Iterable[str], include_all: bool = False
) -> Dict[str, str]:
    result: Dict[str, str] = {}
    prefix_tuple = tuple(prefixes)
    for k, v in entries.items():
        if not isinstance(k, str) or not isinstance(v, str):
            continue
        if include_all or k.startswith(prefix_tuple):
            result[k] = v
    return result


def extract_placeholders(text: str) -> List[str]:
    return sorted(PLACEHOLDER_RE.findall(text))


def extract_tags(text: str) -> List[str]:
    return sorted(TAG_RE.findall(text))


def sanitize_slug(name: str, max_len: int = 44) -> str:
    cleaned = INVALID_FILENAME_CHARS_RE.sub("_", name).strip(" ._-")
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned)
    cleaned = TRAILING_HEX_HASH_RE.sub("", cleaned)
    if not cleaned:
        return "unnamed"
    return cleaned[:max_len].rstrip("_")


def format_pack_filename(mod_id: str, display_name: str) -> str:
    """Format zero-padded mod_id + clean slug so files sort strictly by numeric Mod ID."""
    prefix = f"{int(mod_id):06d}" if str(mod_id).isdigit() else sanitize_slug(str(mod_id), 16)
    slug = sanitize_slug(display_name)
    return f"{prefix}_{slug}.json"


def parse_mod_folder_name(folder_name: str) -> Optional[Tuple[str, str]]:
    match = MOD_FOLDER_RE.match(folder_name)
    if not match:
        return None
    return match.group(1), match.group(2)


def load_manifest(manifest_path: Path) -> Dict[str, Any]:
    if not manifest_path.exists():
        return {"updated_at": now_iso(), "mods": {}}
    data = read_json(manifest_path)
    if not isinstance(data, dict) or "mods" not in data:
        return {"updated_at": now_iso(), "mods": {}}
    return data


def save_manifest(manifest_path: Path, manifest: Dict[str, Any]) -> None:
    manifest["updated_at"] = now_iso()
    write_json(manifest_path, manifest, sort_keys=True)


def get_categories(cfg: Dict[str, Any]) -> List[str]:
    return list(cfg["_paths"].get("categories") or [cfg["_paths"]["category_dir"]])


def get_locale_category_dir(cfg: Dict[str, Any], locale: str, category: str) -> Path:
    return cfg["_paths"]["localization_dir"] / locale / category


def get_locale_asset_dir(cfg: Dict[str, Any], locale: str) -> Path:
    paths = cfg["_paths"]
    return paths["localization_dir"] / locale / paths["category_dir"]


def get_snapshot_path(
    cfg: Dict[str, Any], locale: str, filename: str, category: str = "Asset"
) -> Path:
    base = cfg["_paths"]["snapshots_dir"] / locale
    if category == cfg["_paths"]["category_dir"]:
        return base / filename
    return base / category / filename


def list_source_entries(
    cfg: Dict[str, Any],
    source_locale: str = "en-US",
    categories: Optional[Iterable[str]] = None,
) -> List[Tuple[str, Path]]:
    cats = list(categories) if categories is not None else get_categories(cfg)
    entries: List[Tuple[str, Path]] = []
    for cat in cats:
        src_dir = get_locale_category_dir(cfg, source_locale, cat)
        if not src_dir.exists():
            continue
        for p in sorted(src_dir.iterdir()):
            if p.is_file() and p.suffix.lower() == ".json":
                entries.append((cat, p))
    return entries


def list_source_files(cfg: Dict[str, Any], source_locale: str = "en-US") -> List[Path]:
    return [p for _cat, p in list_source_entries(cfg, source_locale=source_locale)]


def list_target_locales(cfg: Dict[str, Any], source_locale: str = "en-US") -> List[str]:
    loc_dir: Path = cfg["_paths"]["localization_dir"]
    cats = get_categories(cfg)
    if not loc_dir.exists():
        return []
    locales = []
    for entry in sorted(loc_dir.iterdir()):
        if entry.is_dir() and entry.name != source_locale:
            if any((entry / c).is_dir() for c in cats):
                locales.append(entry.name)
    return locales
