"""Shared configuration, path resolution, JSON I/O, and localization helpers."""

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

    data["_paths"] = {
        "project_root": base_dir,
        "cs2_appdata_dir": cs2_appdata,
        "mods_subscribed_dir": mods_subscribed,
        "local_mod_output_dir": local_mod_output,
        "packs_dir": expand_path(data.get("packs_dir", "packs"), base_dir),
        "manifest_path": expand_path(data.get("manifest_path", "manifest.json"), base_dir),
        "glossary_path": expand_path(data.get("glossary_path", "glossary.json"), base_dir),
        "todo_path": expand_path(data.get("todo_path", "work/todo_translate.json"), base_dir),
        "baseline_en_path": expand_path(
            data.get("baseline_en_path", "work/vanilla_en.json"), base_dir
        ),
        "dump_en_path": expand_path(data.get("dump_en_path", "work/all_en.json"), base_dir),
        "dist_dir": expand_path(data.get("dist_dir", "dist"), base_dir),
    }
    return data


def read_json(path: Path) -> Any:
    raw_bytes = path.read_bytes()
    # Accept UTF-8 with or without BOM when reading third-party mod files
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


def is_asset_key(key: str, prefixes: Iterable[str]) -> bool:
    return any(key.startswith(prefix) for prefix in prefixes)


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


def sanitize_slug(name: str, max_len: int = 48) -> str:
    cleaned = INVALID_FILENAME_CHARS_RE.sub("_", name).strip(" ._-")
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned)
    if not cleaned:
        return "unnamed"
    return cleaned[:max_len].rstrip("_")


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


def list_pack_dirs(packs_dir: Path) -> List[Path]:
    if not packs_dir.exists():
        return []
    return sorted(
        p for p in packs_dir.iterdir() if p.is_dir() and (p / "en-US.json").exists()
    )
