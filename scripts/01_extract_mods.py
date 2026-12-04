"""Step 1: Scan CS2 mods_subscribed and extract asset localization keys per mod.

Supports:
  - Standard JSON locales (lang/en-US.json, Localization/en-US.json, etc.)
  - CSV localization tables (l10n.csv / *.csv with Key + en-US/en columns)
  - Binary or JSON .loc files (Colossal Order LocaleAsset)
  - .Prefab files (JSON-serialized CS2 prefabs with name/localization fields)
  - .cok archives (ZIP containers bundling .loc/.json/.Prefab files)
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import struct
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.common import (
    filter_asset_entries,
    load_config,
    load_manifest,
    now_iso,
    parse_mod_folder_name,
    read_json,
    sanitize_slug,
    save_manifest,
    setup_console_utf8,
    write_json,
)

LOCALE_CODE_RE = re.compile(r"^[a-z]{2}(?:-[A-Za-z0-9]{2,8})*$")


def _read_7bit_int(stream: io.BytesIO) -> int:
    value = 0
    shift = 0
    for _ in range(5):
        raw = stream.read(1)
        if not raw:
            raise EOFError("Unexpected EOF in 7-bit int")
        b = raw[0]
        value |= (b & 0x7F) << shift
        if not (b & 0x80):
            return value
        shift += 7
    raise ValueError("Invalid 7-bit encoded int")


def _read_cs_string(stream: io.BytesIO, max_bytes: int = 2_000_000) -> str:
    length = _read_7bit_int(stream)
    if length < 0 or length > max_bytes:
        raise ValueError(f"Unreasonable string length: {length}")
    if length == 0:
        return ""
    data = stream.read(length)
    if len(data) != length:
        raise EOFError("Unexpected EOF in string payload")
    return data.decode("utf-8")


def parse_loc_bytes(raw: bytes) -> Optional[Tuple[str, Dict[str, str]]]:
    """Parse either JSON-formatted or Colossal Order binary .loc payloads."""
    stripped = raw.lstrip()
    if stripped.startswith(b"{"):
        try:
            obj = json.loads(raw.decode("utf-8-sig"))
            if isinstance(obj, dict):
                if isinstance(obj.get("entries"), dict):
                    locale_id = str(obj.get("localeId") or "en-US")
                    entries = {
                        str(k): str(v)
                        for k, v in obj["entries"].items()
                        if isinstance(k, str) and isinstance(v, str)
                    }
                    return locale_id, entries
                entries = {
                    str(k): str(v)
                    for k, v in obj.items()
                    if isinstance(k, str) and isinstance(v, str)
                }
                if entries:
                    return "en-US", entries
        except Exception:
            pass

    # Try known Colossal Order LocaleAsset binary header layouts:
    # Layout A (CS2 official .loc): uint16 version, string systemLang, string localeId, string localizedName, uint32 count, [key, value]...
    # Layout B (older 2-str header): uint16 version, string localizedName, string localeId, uint32 count, [key, value]...
    # Layout C (minimal 1-str header): uint16 version, string localeId, uint32 count, [key, value]...
    for layout in ("cs2_3str", "legacy_2str", "legacy_1str"):
        stream = io.BytesIO(raw)
        try:
            header = stream.read(2)
            if len(header) < 2:
                continue
            _version = struct.unpack("<H", header)[0]
            if _version > 100:
                continue
            if layout == "cs2_3str":
                _system_lang = _read_cs_string(stream, max_bytes=256)
                locale_id = _read_cs_string(stream, max_bytes=64)
                _localized_name = _read_cs_string(stream, max_bytes=256)
            elif layout == "legacy_2str":
                _localized_name = _read_cs_string(stream, max_bytes=256)
                locale_id = _read_cs_string(stream, max_bytes=64)
            else:
                locale_id = _read_cs_string(stream, max_bytes=64)

            if not LOCALE_CODE_RE.match(locale_id):
                continue
            count_bytes = stream.read(4)
            if len(count_bytes) < 4:
                continue
            count = struct.unpack("<I", count_bytes)[0]
            if count == 0 or count > 500_000:
                continue
            entries: Dict[str, str] = {}
            for _ in range(count):
                k = _read_cs_string(stream, max_bytes=4096)
                v = _read_cs_string(stream, max_bytes=200_000)
                if k:
                    entries[k] = v
            if entries:
                return locale_id, entries
        except Exception:
            continue
    return None


def parse_json_locale_bytes(raw: bytes) -> Dict[str, str]:
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    # Handle nested {"entries": {...}} or flat {"Key": "Value"}
    source = data["entries"] if isinstance(data.get("entries"), dict) else data
    return {
        k: v
        for k, v in source.items()
        if isinstance(k, str) and isinstance(v, str)
    }


def parse_csv_locale_bytes(
    raw: bytes, source_locales: Iterable[str], target_locale: str
) -> Tuple[Dict[str, str], bool]:
    """Parse l10n.csv returning (source_entries, has_target_locale)."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return {}, False

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return {}, False

    fields = [f.strip() for f in reader.fieldnames if f]
    lower_map = {f.lower(): f for f in fields}

    key_col = None
    for candidate in ("key", "id", "stringid", "loc_key"):
        if candidate in lower_map:
            key_col = lower_map[candidate]
            break
    if not key_col:
        return {}, False

    src_col = None
    for loc in source_locales:
        if loc.lower() in lower_map:
            src_col = lower_map[loc.lower()]
            break
    if not src_col:
        return {}, False

    target_col = lower_map.get(target_locale.lower())
    has_target = False
    entries: Dict[str, str] = {}
    for row in reader:
        key = (row.get(key_col) or "").strip()
        val = (row.get(src_col) or "").strip()
        if key and val:
            entries[key] = val
        if target_col and (row.get(target_col) or "").strip():
            has_target = True
    return entries, has_target


def parse_prefab_bytes(raw: bytes) -> Dict[str, str]:
    """Extract fallback Assets.NAME[...] keys from JSON-serialized CS2 .Prefab files."""
    if not raw.lstrip().startswith(b"{"):
        return {}
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}

    entries: Dict[str, str] = {}
    prefab_name = data.get("name")
    if isinstance(prefab_name, str) and prefab_name.strip():
        clean_name = prefab_name.strip()
        entries.setdefault(f"Assets.NAME[{clean_name}]", clean_name)

    # Check common localization/UI components embedded inside prefab JSON
    components = data.get("components")
    if isinstance(components, list):
        for comp in components:
            if not isinstance(comp, dict):
                continue
            for field in ("m_Title", "m_DisplayName"):
                val = comp.get(field)
                if isinstance(val, str) and val.strip() and prefab_name:
                    entries[f"Assets.NAME[{prefab_name}]"] = val.strip()
            for field in ("m_Description",):
                val = comp.get(field)
                if isinstance(val, str) and val.strip() and prefab_name:
                    entries[f"Assets.DESCRIPTION[{prefab_name}]"] = val.strip()
    return entries


def _is_source_locale_filename(filename: str, source_locales: Set[str]) -> bool:
    stem = Path(filename).stem.lower()
    if stem in source_locales:
        return True
    # Also match patterns like "MyMod.en-US.json" or "locale_en-US.json"
    for loc in source_locales:
        if stem.endswith(f".{loc}") or stem.endswith(f"_{loc}"):
            return True
    return False


def _is_target_locale_filename(filename: str, target_locale: str) -> bool:
    stem = Path(filename).stem.lower()
    tl = target_locale.lower()
    return stem == tl or stem.endswith(f".{tl}") or stem.endswith(f"_{tl}")


def _guess_mod_display_name(mod_dir: Path, mod_id: str) -> str:
    """Try to infer a human-readable mod name from metadata/dll/cok files."""
    for meta_name in ("ModInfo.json", "mod.json", "manifest.json", "PublishConfiguration.xml"):
        meta_path = mod_dir / meta_name
        if meta_path.exists():
            try:
                text = meta_path.read_text(encoding="utf-8-sig", errors="ignore")
                if meta_name.endswith(".json"):
                    obj = json.loads(text)
                    for k in ("displayName", "name", "Title", "title"):
                        if isinstance(obj.get(k), str) and obj[k].strip():
                            return obj[k].strip()
                else:
                    match = re.search(r"<DisplayName\s+Value=\"([^\"]+)\"", text)
                    if match:
                        return match.group(1).strip()
            except Exception:
                pass

    # Fallback: use the first .cok or .dll filename stem
    for ext in ("*.cok", "*.dll"):
        matches = sorted(mod_dir.glob(ext))
        if matches:
            return matches[0].stem

    return f"Mod_{mod_id}"


def extract_from_mod_dir(
    mod_dir: Path,
    source_locales: List[str],
    target_locale: str,
    asset_prefixes: List[str],
    include_all_keys: bool = False,
) -> Tuple[Dict[str, str], bool, List[str]]:
    """Return (extracted_entries, already_has_target_locale, sources_used)."""
    src_set = {loc.lower() for loc in source_locales}
    explicit_entries: Dict[str, str] = {}
    prefab_fallback_entries: Dict[str, str] = {}
    has_target_locale = False
    sources_used: Set[str] = set()

    def process_file_bytes(rel_name: str, raw: bytes) -> None:
        nonlocal has_target_locale
        lower_name = rel_name.lower()
        suffix = Path(lower_name).suffix

        if suffix == ".json":
            if _is_target_locale_filename(lower_name, target_locale):
                if parse_json_locale_bytes(raw):
                    has_target_locale = True
                return
            if _is_source_locale_filename(lower_name, src_set) or (
                any(seg in lower_name for seg in ("/lang/", "\\lang\\", "/localization/", "\\localization\\", "/locales/", "\\locales\\"))
                and "en" in Path(lower_name).stem
            ):
                parsed = parse_json_locale_bytes(raw)
                filtered = filter_asset_entries(parsed, asset_prefixes, include_all=include_all_keys)
                if filtered:
                    explicit_entries.update(filtered)
                    sources_used.add("json")
        elif suffix == ".csv":
            parsed, csv_has_target = parse_csv_locale_bytes(raw, source_locales, target_locale)
            if csv_has_target:
                has_target_locale = True
            filtered = filter_asset_entries(parsed, asset_prefixes, include_all=include_all_keys)
            if filtered:
                explicit_entries.update(filtered)
                sources_used.add("csv")
        elif suffix == ".loc":
            loc_res = parse_loc_bytes(raw)
            if loc_res:
                loc_id, parsed = loc_res
                if loc_id.lower() == target_locale.lower():
                    has_target_locale = True
                elif loc_id.lower() in src_set:
                    filtered = filter_asset_entries(parsed, asset_prefixes, include_all=include_all_keys)
                    if filtered:
                        explicit_entries.update(filtered)
                        sources_used.add("loc")
        elif suffix == ".prefab":
            parsed = parse_prefab_bytes(raw)
            if parsed:
                prefab_fallback_entries.update(parsed)
                sources_used.add("prefab")

    for file_path in sorted(mod_dir.rglob("*")):
        if not file_path.is_file():
            continue
        suffix = file_path.suffix.lower()
        rel = str(file_path.relative_to(mod_dir))

        if suffix == ".cok":
            if zipfile.is_zipfile(file_path):
                try:
                    with zipfile.ZipFile(file_path, "r") as zf:
                        for info in zf.infolist():
                            if info.is_dir():
                                continue
                            inner_suffix = Path(info.filename).suffix.lower()
                            if inner_suffix in (".json", ".csv", ".loc", ".prefab"):
                                try:
                                    process_file_bytes(
                                        f"{rel}!/{info.filename}", zf.read(info)
                                    )
                                    sources_used.add("cok")
                                except Exception:
                                    continue
                except Exception:
                    continue
        elif suffix in (".json", ".csv", ".loc", ".prefab"):
            try:
                process_file_bytes(rel, file_path.read_bytes())
            except Exception:
                continue

    # Explicit localization entries override fallback prefab names
    merged = dict(prefab_fallback_entries)
    merged.update(explicit_entries)
    return merged, has_target_locale, sorted(sources_used)


def run_extract(
    config_path: Optional[Path] = None,
    mods_dir_override: Optional[Path] = None,
    include_all_keys: bool = False,
    skip_existing_zh: bool = False,
    only_mod_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    mods_dir = mods_dir_override or paths["mods_subscribed_dir"]
    packs_dir: Path = paths["packs_dir"]
    manifest_path: Path = paths["manifest_path"]
    source_locales: List[str] = cfg.get("source_locales", ["en-US", "en"])
    target_locale: str = cfg.get("target_locale", "zh-HANS")
    asset_prefixes: List[str] = cfg.get("asset_key_prefixes", ["Assets.NAME[", "Assets.DESCRIPTION["])
    skip_mod_ids: Set[str] = {str(x) for x in cfg.get("skip_mod_ids", [])}

    if not mods_dir.exists():
        raise FileNotFoundError(
            f"未找到 mods_subscribed 目录: {mods_dir}\n"
            f"请检查 config.json 中的 cs2_appdata_dir 或使用 --mods-dir 指定路径。"
        )

    manifest = load_manifest(manifest_path)
    mods_meta: Dict[str, Any] = manifest["mods"]
    packs_dir.mkdir(parents=True, exist_ok=True)

    # Group folders by mod_id and pick the highest numeric version if duplicates exist
    latest_mod_dirs: Dict[str, Tuple[int, str, Path]] = {}
    for entry in sorted(mods_dir.iterdir()):
        if not entry.is_dir():
            continue
        parsed = parse_mod_folder_name(entry.name)
        if parsed:
            mod_id, ver_str = parsed
            ver_num = int(ver_str)
        else:
            mod_id, ver_str, ver_num = entry.name, "0", 0

        if mod_id in skip_mod_ids:
            continue
        if only_mod_ids and mod_id not in only_mod_ids:
            continue

        prev = latest_mod_dirs.get(mod_id)
        if prev is None or ver_num >= prev[0]:
            latest_mod_dirs[mod_id] = (ver_num, ver_str, entry)

    stats = {
        "scanned": 0,
        "extracted": 0,
        "updated": 0,
        "skipped_no_keys": 0,
        "skipped_has_zh": 0,
        "total_keys": 0,
    }

    for mod_id, (_ver_num, ver_str, mod_dir) in sorted(latest_mod_dirs.items()):
        stats["scanned"] += 1
        entries, has_zh, sources = extract_from_mod_dir(
            mod_dir=mod_dir,
            source_locales=source_locales,
            target_locale=target_locale,
            asset_prefixes=asset_prefixes,
            include_all_keys=include_all_keys,
        )

        if not entries:
            stats["skipped_no_keys"] += 1
            continue

        if skip_existing_zh and has_zh:
            stats["skipped_has_zh"] += 1
            print(f"[跳过] {mod_id}_v{ver_str}: 原模组已自带 {target_locale}")
            continue

        existing_meta = mods_meta.get(mod_id, {})
        display_name = existing_meta.get("name") or _guess_mod_display_name(mod_dir, mod_id)
        pack_folder_name = existing_meta.get("pack_dir") or f"{mod_id}_{sanitize_slug(display_name)}"
        pack_dir = packs_dir / pack_folder_name
        en_path = pack_dir / "en-US.json"
        zh_path = pack_dir / f"{target_locale}.json"

        is_new = not en_path.exists()
        old_en = read_json(en_path) if en_path.exists() else {}
        if old_en != entries or existing_meta.get("version") != ver_str:
            write_json(en_path, entries, sort_keys=True)
            if not is_new:
                stats["updated"] += 1

        # Create empty target json if it does not exist yet (never overwrite existing translations)
        if not zh_path.exists():
            write_json(zh_path, {}, sort_keys=True)

        zh_data = read_json(zh_path)
        translated_count = sum(1 for k in entries if isinstance(zh_data.get(k), str) and zh_data[k].strip())

        mods_meta[mod_id] = {
            "mod_id": mod_id,
            "name": display_name,
            "version": ver_str,
            "pack_dir": pack_folder_name,
            "sources": sources,
            "upstream_has_zh": has_zh,
            "key_count": len(entries),
            "translated_count": translated_count,
            "last_extracted": now_iso(),
        }

        stats["extracted"] += 1
        stats["total_keys"] += len(entries)
        tag = "新增" if is_new else "同步"
        zh_flag = " (原包已有中文)" if has_zh else ""
        print(
            f"[{tag}] {pack_folder_name} (v{ver_str}) -> "
            f"{len(entries)} 条词条 [{','.join(sources)}]{zh_flag}"
        )

    save_manifest(manifest_path, manifest)
    print(
        f"\n提取完成: 扫描 {stats['scanned']} 个模组，收录 {stats['extracted']} 个资产包"
        f"（共 {stats['total_keys']} 条词条，更新 {stats['updated']} 个，无词条跳过 {stats['skipped_no_keys']} 个）。"
    )
    return stats


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(description="扫描 CS2 mods_subscribed 并提取外文资产本地化词条")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument("--mods-dir", type=Path, default=None, help="手动指定 mods_subscribed 路径")
    parser.add_argument(
        "--include-all-keys",
        action="store_true",
        help="提取全部本地化 Key（默认仅提取 config.json 中的资产命名空间）",
    )
    parser.add_argument(
        "--skip-existing-zh",
        action="store_true",
        help="若原模组已自带目标语言（如 zh-HANS）则跳过",
    )
    parser.add_argument(
        "--mod-ids",
        nargs="+",
        default=None,
        help="只扫描指定的 ModID 列表，如 --mod-ids 84123 89012",
    )
    args = parser.parse_args()
    run_extract(
        config_path=args.config,
        mods_dir_override=args.mods_dir,
        include_all_keys=args.include_all_keys,
        skip_existing_zh=args.skip_existing_zh,
        only_mod_ids=set(args.mod_ids) if args.mod_ids else None,
    )


if __name__ == "__main__":
    main()
