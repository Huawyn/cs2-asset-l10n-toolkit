"""Step 1: Scan CS2 pdx_mods / mods_subscribed and extract asset localization files.

Writes source English JSONs to:
  Localization/en-US/Asset/<6-digit-ModID>_<CleanName>.json
and initializes empty target locale JSONs (without overwriting existing translations) at:
  Localization/<target_locale>/Asset/<6-digit-ModID>_<CleanName>.json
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
    format_pack_filename,
    get_locale_category_dir,
    load_config,
    load_manifest,
    now_iso,
    parse_mod_folder_name,
    read_json,
    save_manifest,
    setup_console_utf8,
    write_json,
)

LOCALE_CODE_RE = re.compile(r"^[a-z]{2}(?:-[A-Za-z0-9]{2,8})*$")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
JP_KANA_RE = re.compile(r"[\u3040-\u30ff]")
KR_RE = re.compile(r"[\uac00-\ud7af]")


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
    source = data["entries"] if isinstance(data.get("entries"), dict) else data
    return {
        k: v
        for k, v in source.items()
        if isinstance(k, str) and isinstance(v, str)
    }


def parse_csv_locale_bytes(
    raw: bytes, source_locales: Iterable[str], target_locale: str
) -> Tuple[Dict[str, str], bool]:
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
    for loc in source_locales:
        if stem.endswith(f".{loc}") or stem.endswith(f"_{loc}"):
            return True
    return False


def _is_target_locale_filename(filename: str, target_locale: str) -> bool:
    stem = Path(filename).stem.lower()
    tl = target_locale.lower()
    return stem == tl or stem.endswith(f".{tl}") or stem.endswith(f"_{tl}")


def _is_native_chinese_entries(entries: Dict[str, str]) -> bool:
    vals = list(entries.values())
    if not vals:
        return False
    has_cjk = any(CJK_RE.search(v) for v in vals)
    has_jp = any(JP_KANA_RE.search(v) for v in vals)
    has_kr = any(KR_RE.search(v) for v in vals)
    return has_cjk and not has_jp and not has_kr


def _guess_mod_display_name(mod_dir: Path, mod_id: str) -> str:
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
                    match = re.search(r'<DisplayName\s+Value="([^"]+)"', text)
                    if match:
                        return match.group(1).strip()
            except Exception:
                pass

    helper_prefixes = ("0harmony", "reinforced", "newtonsoft", "system.", "microsoft.", "mono.", "unity")
    for ext in ("*.cok", "*.dll"):
        matches = [
            m
            for m in sorted(mod_dir.glob(ext))
            if not m.name.lower().startswith(helper_prefixes)
            and not m.stem.lower().endswith(("_win_x86_64", "_linux_x86_64", "_mac_x86_64"))
        ]
        if matches:
            return matches[0].stem

    return f"Mod_{mod_id}"


def extract_dll_embedded_jsons(raw: bytes) -> Tuple[Dict[str, str], bool]:
    """Scan a .NET assembly for length-prefixed embedded JSON localization dictionaries."""
    found_dicts: List[Dict[str, str]] = []
    idx = 0
    raw_len = len(raw)
    while idx < raw_len:
        p1 = raw.find(b"{\r\n", idx)
        p2 = raw.find(b"{\n", idx)
        if p1 == -1 and p2 == -1:
            break
        pos = p1 if (p2 == -1 or (p1 != -1 and p1 < p2)) else p2
        start = pos - 3 if (pos >= 3 and raw[pos - 3 : pos] == b"\xef\xbb\xbf") else pos
        if start >= 4:
            length = struct.unpack_from("<I", raw, start - 4)[0]
            if 64 < length < 2_000_000 and start + length <= raw_len:
                try:
                    parsed = json.loads(raw[start : start + length].decode("utf-8-sig"))
                    if isinstance(parsed, dict) and len(parsed) >= 3:
                        str_dict = {
                            str(k): str(v)
                            for k, v in parsed.items()
                            if isinstance(k, str) and isinstance(v, str)
                        }
                        if len(str_dict) >= 3:
                            found_dicts.append(str_dict)
                            idx = start + length
                            continue
                except Exception:
                    pass
        idx = pos + 2

    if not found_dicts:
        return {}, False

    has_zh = False
    english_dicts: List[Dict[str, str]] = []
    for d in found_dicts:
        sample_vals = list(d.values())[:60]
        zh_hits = sum(1 for v in sample_vals if CJK_RE.search(v) and not JP_KANA_RE.search(v))
        if zh_hits >= max(3, len(sample_vals) // 4):
            has_zh = True
            continue
        non_ascii_vals = sum(1 for v in sample_vals if any(ord(ch) > 127 for ch in v))
        if non_ascii_vals <= max(2, len(sample_vals) // 8):
            english_dicts.append(d)

    merged: Dict[str, str] = {}
    for d in sorted(english_dicts, key=len, reverse=True):
        merged.update(d)
    if english_dicts:
        merged.update(english_dicts[0])
    # CS2 Simplified Chinese uses locale ID "zh-HANS". If a DLL only embeds zh-CN.json
    # without referencing "zh-HANS" anywhere, its Chinese resource won't load in game.
    has_working_zh = has_zh and (b"zh-HANS" in raw or "zh-HANS".encode("utf-16le") in raw)
    return merged, has_working_zh


def extract_dll_options_locale(dll_path: Path, raw: bytes) -> Dict[str, str]:
    """Extract CS2 ModSetting Options.* localization keys directly from .NET IL (LocaleEN)."""
    bsjb = raw.find(b"BSJB")
    if bsjb < 0 or bsjb + 20 > len(raw):
        return {}
    try:
        ver_len = struct.unpack_from("<I", raw, bsjb + 12)[0]
        pos = bsjb + 16 + ver_len
        _, num_streams = struct.unpack_from("<HH", raw, pos)
        pos += 4
        streams: Dict[str, Tuple[int, int]] = {}
        for _ in range(num_streams):
            off, sz = struct.unpack_from("<II", raw, pos)
            pos += 8
            end = raw.index(b"\x00", pos)
            name = raw[pos:end].decode("ascii", errors="ignore")
            pos = (end + 4) & ~3
            streams[name] = (bsjb + off, sz)

        if "#~" not in streams or "#Strings" not in streams or "#US" not in streams:
            return {}

        st_off, _ = streams["#Strings"]
        us_off, us_sz = streams["#US"]

        def get_str(idx: int) -> str:
            end = raw.index(b"\x00", st_off + idx)
            return raw[st_off + idx : end].decode("utf-8", errors="replace")

        def read_us(token: int) -> Optional[str]:
            idx = token & 0x00FFFFFF
            i = us_off + idx
            if i >= us_off + us_sz:
                return None
            b0 = raw[i]
            if (b0 & 0x80) == 0:
                slen = b0
                i += 1
            elif (b0 & 0xC0) == 0x80:
                slen = ((b0 & 0x3F) << 8) | raw[i + 1]
                i += 2
            else:
                slen = (
                    ((b0 & 0x1F) << 24)
                    | (raw[i + 1] << 16)
                    | (raw[i + 2] << 8)
                    | raw[i + 3]
                )
                i += 4
            if slen <= 1 or i + slen - 1 > us_off + us_sz:
                return ""
            return raw[i : i + slen - 1].decode("utf-16le", errors="replace")

        t_off, _ = streams["#~"]
        heap_sizes = raw[t_off + 6]
        valid_mask = struct.unpack_from("<Q", raw, t_off + 8)[0]
        p = t_off + 24
        rc: Dict[int, int] = {}
        for tid in range(64):
            if valid_mask & (1 << tid):
                rc[tid] = struct.unpack_from("<I", raw, p)[0]
                p += 4

        str_sz = 4 if (heap_sizes & 1) else 2
        guid_sz = 4 if (heap_sizes & 2) else 2
        blob_sz = 4 if (heap_sizes & 4) else 2

        def ridx(off: int, sz: int) -> Tuple[int, int]:
            val = struct.unpack_from("<I", raw, off)[0] if sz == 4 else struct.unpack_from("<H", raw, off)[0]
            return val, off + sz

        def cidx_sz(tables: List[int], bits: int) -> int:
            return 4 if max(rc.get(t, 0) for t in tables) >= (1 << (16 - bits)) else 2

        def tidx_sz(t: int) -> int:
            return 4 if rc.get(t, 0) >= 65536 else 2

        p += rc.get(0, 0) * (2 + str_sz + guid_sz * 3)
        rs_sz = cidx_sz([0, 0x1A, 0x23, 1], 2)
        type_refs: List[Tuple[str, str]] = []
        for _ in range(rc.get(1, 0)):
            p += rs_sz
            ni, p = ridx(p, str_sz)
            nsi, p = ridx(p, str_sz)
            type_refs.append((get_str(nsi), get_str(ni)))

        tdor_sz = cidx_sz([2, 1, 0x1B], 2)
        type_defs: List[Tuple[str, str, str]] = []
        for _ in range(rc.get(2, 0)):
            p += 4
            ni, p = ridx(p, str_sz)
            nsi, p = ridx(p, str_sz)
            ext, p = ridx(p, tdor_sz)
            p += tidx_sz(4) + tidx_sz(6)
            ext_tag = ext & 3
            ext_row = ext >> 2
            base_name = type_refs[ext_row - 1][1] if (ext_tag == 1 and 1 <= ext_row <= len(type_refs)) else ""
            type_defs.append((get_str(nsi), get_str(ni), base_name))

        p += rc.get(3, 0) * tidx_sz(4)
        p += rc.get(4, 0) * (2 + str_sz + blob_sz)
        p += rc.get(5, 0) * tidx_sz(6)
        p += rc.get(6, 0) * (4 + 2 + 2 + str_sz + blob_sz + tidx_sz(8))
        p += rc.get(7, 0) * tidx_sz(8)
        p += rc.get(8, 0) * (2 + 2 + str_sz)

        ifaces: List[Tuple[int, str]] = []
        for _ in range(rc.get(9, 0)):
            cls, p = ridx(p, tidx_sz(2))
            ifc, p = ridx(p, tdor_sz)
            tag = ifc & 3
            row = ifc >> 2
            iname = type_refs[row - 1][1] if (tag == 1 and 1 <= row <= len(type_refs)) else ""
            ifaces.append((cls, iname))

        mrp_sz = cidx_sz([2, 1, 0x1A, 6, 0x1B], 3)
        target_methods = {
            "GetSettingsLocaleID",
            "GetOptionTabLocaleID",
            "GetOptionGroupLocaleID",
            "GetOptionLabelLocaleID",
            "GetOptionDescLocaleID",
        }
        member_ref_tokens: Dict[int, str] = {}
        for row_i in range(1, rc.get(10, 0) + 1):
            p += mrp_sz
            ni, p = ridx(p, str_sz)
            p += blob_sz
            mname = get_str(ni)
            if mname in target_methods:
                member_ref_tokens[0x0A000000 | row_i] = mname

        if not member_ref_tokens:
            return {}

        asm_name = dll_path.stem
        mod_full: Optional[str] = None
        setting_name: Optional[str] = None
        for cls_idx, iname in ifaces:
            if iname == "IMod" and 1 <= cls_idx <= len(type_defs):
                ns, tn, _ = type_defs[cls_idx - 1]
                mod_full = f"{ns}.{tn}" if ns else tn
        for _ns, tn, base in type_defs:
            if base == "ModSetting":
                setting_name = tn
        if not mod_full or not setting_name:
            return {}

        mod_id_str = f"{asm_name}.{mod_full}"
        options: Dict[str, str] = {}
        q = 0
        while q < bsjb - 10:
            if raw[q] == 0x6F:  # callvirt
                tok = struct.unpack_from("<I", raw, q + 1)[0]
                mname = member_ref_tokens.get(tok)
                if mname:
                    val: Optional[str] = None
                    val_pos = -1
                    for fwd in range(5, 16):
                        if q + fwd + 5 <= bsjb and raw[q + fwd] == 0x72 and raw[q + fwd + 4] == 0x70:
                            val = read_us(struct.unpack_from("<I", raw, q + fwd + 1)[0])
                            val_pos = q + fwd
                            break
                    # Skip dynamic concatenated values (e.g. "Output Folder:\n" + Path.Combine(...))
                    if val is not None and val.endswith("\n"):
                        q += 1
                        continue
                    if mname == "GetSettingsLocaleID" and val:
                        options[f"Options.SECTION[{mod_id_str}]"] = val
                    elif val is not None and val_pos > 0:
                        if q >= 5 and raw[q - 5] == 0x72 and raw[q - 1] == 0x70:
                            arg = read_us(struct.unpack_from("<I", raw, q - 4)[0]) or ""
                            if not arg:
                                q += 1
                                continue
                            if mname == "GetOptionTabLocaleID":
                                options[f"Options.TAB[{mod_id_str}.{arg}]"] = val
                            elif mname == "GetOptionGroupLocaleID":
                                options[f"Options.GROUP[{mod_id_str}.{arg}]"] = val
                            elif mname == "GetOptionLabelLocaleID":
                                options[f"Options.OPTION[{mod_id_str}.{setting_name}.{arg}]"] = val
                            elif mname == "GetOptionDescLocaleID":
                                options[f"Options.OPTION_DESCRIPTION[{mod_id_str}.{setting_name}.{arg}]"] = val
            q += 1
        return options
    except Exception:
        return {}


def extract_from_mod_dir(
    mod_dir: Path,
    source_locales: List[str],
    target_locale: str,
    asset_prefixes: List[str],
    include_all_keys: bool = False,
    extract_dll: bool = False,
) -> Tuple[Dict[str, str], bool, List[str]]:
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
                any(
                    seg in lower_name
                    for seg in ("/lang/", "\\lang\\", "/localization/", "\\localization\\", "/locales/", "\\locales\\")
                )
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
                                    process_file_bytes(f"{rel}!/{info.filename}", zf.read(info))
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
        elif extract_dll and suffix == ".dll" and not file_path.name.lower().startswith(("0harmony", "reinforced")):
            try:
                dll_bytes = file_path.read_bytes()
                dll_entries, dll_has_zh = extract_dll_embedded_jsons(dll_bytes)
                if dll_has_zh:
                    has_target_locale = True
                opt_entries = extract_dll_options_locale(file_path, dll_bytes)
                if opt_entries:
                    dll_entries.update(opt_entries)
                    sources_used.add("dll_options")
                if dll_entries:
                    filtered = filter_asset_entries(
                        dll_entries, asset_prefixes, include_all=include_all_keys
                    )
                    if filtered:
                        explicit_entries.update(filtered)
                        sources_used.add("dll")
            except Exception:
                continue

    merged = dict(prefab_fallback_entries)
    merged.update(explicit_entries)
    return merged, has_target_locale, sorted(sources_used)


def load_i18n_everywhere_builtin_keys(mods_dir: Path, target_locale: str) -> Set[str]:
    """Load all localization keys already translated by I18n EveryWhere (PDX ID 75426) itself."""
    if not mods_dir.exists():
        return set()
    latest_ver = -1
    latest_dir: Optional[Path] = None
    for entry in mods_dir.iterdir():
        if not entry.is_dir():
            continue
        parsed = parse_mod_folder_name(entry.name)
        if parsed and parsed[0] == "75426":
            ver = int(parsed[1])
            if ver >= latest_ver:
                latest_ver = ver
                latest_dir = entry
    if latest_dir is None:
        return set()

    loc_dir = latest_dir / "Localization" / target_locale
    if not loc_dir.exists():
        return set()

    keys: Set[str] = set()
    for jf in loc_dir.rglob("*.json"):
        if not jf.is_file():
            continue
        try:
            data = read_json(jf)
            if isinstance(data, dict):
                for k, v in data.items():
                    if isinstance(k, str) and isinstance(v, str) and v.strip():
                        keys.add(k)
        except Exception:
            continue
    return keys


def run_extract(
    config_path: Optional[Path] = None,
    mods_dir_override: Optional[Path] = None,
    category: str = "Asset",
    include_all_keys: bool = False,
    skip_existing_zh: bool = False,
    skip_i18n_builtin: bool = False,
    only_mod_ids: Optional[Set[str]] = None,
    import_json: Optional[Path] = None,
    display_name_override: Optional[str] = None,
) -> Dict[str, Any]:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    mods_dir = mods_dir_override or paths["mods_subscribed_dir"]
    manifest_path: Path = paths["manifest_path"]
    source_locales: List[str] = cfg.get("source_locales", ["en-US", "en"])
    target_locale: str = cfg.get("target_locale", "zh-HANS")
    asset_prefixes: List[str] = cfg.get("asset_key_prefixes", ["Assets.NAME[", "Assets.DESCRIPTION["])
    skip_mod_ids: Set[str] = {str(x) for x in cfg.get("skip_mod_ids", [])}

    is_code_category = category == "Mod"
    effective_include_all = include_all_keys or is_code_category

    en_cat_dir = get_locale_category_dir(cfg, "en-US", category)
    target_cat_dir = get_locale_category_dir(cfg, target_locale, category)
    en_cat_dir.mkdir(parents=True, exist_ok=True)
    target_cat_dir.mkdir(parents=True, exist_ok=True)

    manifest = load_manifest(manifest_path)
    mods_meta: Dict[str, Any] = manifest["mods"]

    if import_json is not None:
        if not import_json.exists():
            raise FileNotFoundError(f"未找到待导入的 JSON 文件: {import_json}")
        raw_entries = read_json(import_json)
        if not isinstance(raw_entries, dict):
            raise ValueError(f"导入文件必须是 JSON 对象字典: {import_json}")
        entries = {
            str(k): str(v)
            for k, v in raw_entries.items()
            if isinstance(k, str) and isinstance(v, str)
        }
        mod_id = next(iter(only_mod_ids)) if only_mod_ids else "0"
        existing_meta = mods_meta.get(mod_id, {})
        display_name = display_name_override or existing_meta.get("name") or import_json.stem
        filename = existing_meta.get("file") or format_pack_filename(mod_id, display_name)
        en_path = en_cat_dir / filename
        zh_path = target_cat_dir / filename
        write_json(en_path, entries, sort_keys=True)
        if not zh_path.exists():
            write_json(zh_path, {}, sort_keys=True)
        zh_data = read_json(zh_path)
        translated_count = sum(
            1 for k in entries if isinstance(zh_data.get(k), str) and zh_data[k].strip()
        )
        mods_meta[mod_id] = {
            "category": category,
            "mod_id": mod_id,
            "name": display_name,
            "version": existing_meta.get("version") or "1",
            "file": filename,
            "sources": ["import_json"],
            "upstream_has_zh": existing_meta.get("upstream_has_zh", False),
            "key_count": len(entries),
            "translated_count": translated_count,
            "last_extracted": now_iso(),
        }
        save_manifest(manifest_path, manifest)
        print(f"[导入/{category}] {filename} ({display_name}) -> {len(entries)} 条词条")
        return {
            "scanned": 1,
            "extracted": 1,
            "updated": 0,
            "skipped_no_keys": 0,
            "skipped_has_zh": 0,
            "total_keys": len(entries),
        }

    if not mods_dir.exists():
        raise FileNotFoundError(
            f"未找到模组缓存目录: {mods_dir}\n"
            f"请检查 config.json 中的 cs2_appdata_dir 或使用 --mods-dir 指定路径。"
        )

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
        existing_cat = (mods_meta.get(mod_id) or {}).get("category")
        if not only_mod_ids and existing_cat and existing_cat != category:
            continue

        prev = latest_mod_dirs.get(mod_id)
        if prev is None or ver_num >= prev[0]:
            latest_mod_dirs[mod_id] = (ver_num, ver_str, entry)

    i18n_builtin_keys = load_i18n_everywhere_builtin_keys(mods_dir, target_locale)

    stats = {
        "scanned": 0,
        "extracted": 0,
        "updated": 0,
        "skipped_no_keys": 0,
        "skipped_has_zh": 0,
        "skipped_i18n_builtin": 0,
        "total_keys": 0,
    }

    for mod_id, (_ver_num, ver_str, mod_dir) in sorted(latest_mod_dirs.items()):
        stats["scanned"] += 1
        entries, has_zh, sources = extract_from_mod_dir(
            mod_dir=mod_dir,
            source_locales=source_locales,
            target_locale=target_locale,
            asset_prefixes=asset_prefixes,
            include_all_keys=effective_include_all,
            extract_dll=is_code_category,
        )

        if not entries:
            stats["skipped_no_keys"] += 1
            continue

        i18n_covered = sum(1 for k in entries if k in i18n_builtin_keys)
        i18n_full = len(entries) > 0 and i18n_covered >= len(entries)

        if (skip_existing_zh or skip_i18n_builtin) and i18n_full:
            stats["skipped_i18n_builtin"] += 1
            print(
                f"[跳过] {mod_id}_v{ver_str}: I18n EveryWhere 本体已完整内置 {target_locale} 翻译 ({i18n_covered}/{len(entries)})"
            )
            continue

        if skip_existing_zh and (has_zh or _is_native_chinese_entries(entries)):
            stats["skipped_has_zh"] += 1
            print(f"[跳过] {mod_id}_v{ver_str}: 原模组已含中文")
            continue

        existing_meta = mods_meta.get(mod_id, {})
        display_name = display_name_override or existing_meta.get("name") or _guess_mod_display_name(mod_dir, mod_id)
        filename = existing_meta.get("file") or format_pack_filename(mod_id, display_name)
        en_path = en_cat_dir / filename
        zh_path = target_cat_dir / filename

        is_new = not en_path.exists()
        old_en = read_json(en_path) if en_path.exists() else {}
        if old_en != entries or existing_meta.get("version") != ver_str:
            write_json(en_path, entries, sort_keys=True)
            if not is_new:
                stats["updated"] += 1

        if not zh_path.exists():
            write_json(zh_path, {}, sort_keys=True)

        zh_data = read_json(zh_path)
        translated_count = sum(1 for k in entries if isinstance(zh_data.get(k), str) and zh_data[k].strip())

        mods_meta[mod_id] = {
            "category": category,
            "mod_id": mod_id,
            "name": display_name,
            "version": ver_str,
            "file": filename,
            "sources": sources,
            "upstream_has_zh": has_zh,
            "i18n_builtin_covered": i18n_covered,
            "key_count": len(entries),
            "translated_count": translated_count,
            "last_extracted": now_iso(),
        }

        stats["extracted"] += 1
        stats["total_keys"] += len(entries)
        tag = "新增" if is_new else "同步"
        flags = []
        if has_zh:
            flags.append("原模组含中文资源")
        if i18n_covered:
            flags.append(f"I18n EveryWhere 已内置 {i18n_covered}/{len(entries)} 条")
        flag_str = f" ({'；'.join(flags)})" if flags else ""
        print(
            f"[{tag}/{category}] {filename} (v{ver_str}) -> "
            f"{len(entries)} 条词条 [{','.join(sources)}]{flag_str}"
        )

    save_manifest(manifest_path, manifest)
    print(
        f"\n提取完成: 扫描 {stats['scanned']} 个模组，收录 {stats['extracted']} 个{category}词典"
        f"（共 {stats['total_keys']} 条词条，更新 {stats['updated']} 个，无词条跳过 {stats['skipped_no_keys']} 个）。"
    )
    return stats


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(description="扫描 CS2 模组缓存并提取外文资产/功能模组本地化词条")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument("--mods-dir", type=Path, default=None, help="手动指定 pdx_mods / mods_subscribed 路径")
    parser.add_argument("--category", default="Asset", choices=("Asset", "Mod"), help="目标分类目录")
    parser.add_argument("--include-all-keys", action="store_true", help="提取全部本地化 Key")
    parser.add_argument("--skip-existing-zh", action="store_true", help="跳过自带目标语言、原生中文或 I18n EveryWhere 已完整内置的模组")
    parser.add_argument("--skip-i18n-builtin", action="store_true", help="仅跳过 I18n EveryWhere 本体已完整内置翻译的模组")
    parser.add_argument("--mod-ids", nargs="+", default=None, help="只扫描指定的 ModID 列表")
    parser.add_argument("--import-json", type=Path, default=None, help="直接导入外部导出的 en-US.json")
    parser.add_argument("--name", default=None, help="配合 --import-json 或 --mod-ids 指定显示名称")
    args = parser.parse_args()
    run_extract(
        config_path=args.config,
        mods_dir_override=args.mods_dir,
        category=args.category,
        include_all_keys=args.include_all_keys,
        skip_existing_zh=args.skip_existing_zh,
        skip_i18n_builtin=args.skip_i18n_builtin,
        only_mod_ids=set(args.mod_ids) if args.mod_ids else None,
        import_json=args.import_json,
        display_name_override=args.name,
    )


if __name__ == "__main__":
    main()
