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


def _decode_il_instructions(il: bytes) -> List[Tuple[int, int, Optional[int]]]:
    """Decode ECMA-335 IL bytecodes into (offset, opcode, operand_int) tuples.

    Supports all standard 1-byte and 0xFE 2-byte opcodes so token scanning never
    misaligns on operand bytes.
    """
    # Inline operand byte widths for 1-byte opcodes (default 0 for unlisted single-byte ops)
    # 1-byte operand: short branch, short var/arg, ldc.i4.s
    ops_1b = {
        0x0E, 0x0F, 0x10, 0x11, 0x12, 0x13, 0x1F,
        0x2B, 0x2C, 0x2D, 0x2E, 0x2F, 0x30, 0x31, 0x32, 0x33, 0x34, 0x35, 0x36, 0x37,
        0xDE,
    }
    # 4-byte operand: i4, r4, branch, call, callvirt, ldstr, tokens, etc.
    ops_4b = {
        0x20, 0x22, 0x27, 0x28, 0x29,
        0x38, 0x39, 0x3A, 0x3B, 0x3C, 0x3D, 0x3E, 0x3F, 0x40, 0x41, 0x42, 0x43, 0x44,
        0x6F, 0x70, 0x71, 0x72, 0x73, 0x74, 0x75, 0x79, 0x7B, 0x7C, 0x7D, 0x7E, 0x7F,
        0x80, 0x81, 0x8C, 0x8D, 0x8F, 0xA3, 0xA4, 0xA5, 0xC2, 0xC6, 0xD0, 0xDD,
    }
    # 8-byte operand: ldc.i8, ldc.r8
    ops_8b = {0x21, 0x23}
    # 2-byte 0xFE opcodes
    fe_ops_2b = {0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E}
    fe_ops_4b = {0x06, 0x07, 0x15, 0x16, 0x1C}
    fe_ops_1b = {0x12, 0x19}

    out: List[Tuple[int, int, Optional[int]]] = []
    i = 0
    n = len(il)
    while i < n:
        op = il[i]
        off = i
        i += 1
        if op == 0xFE and i < n:
            op2 = il[i]
            i += 1
            full_op = 0xFE00 | op2
            if op2 in fe_ops_1b and i + 1 <= n:
                out.append((off, full_op, il[i]))
                i += 1
            elif op2 in fe_ops_2b and i + 2 <= n:
                out.append((off, full_op, struct.unpack_from("<H", il, i)[0]))
                i += 2
            elif op2 in fe_ops_4b and i + 4 <= n:
                out.append((off, full_op, struct.unpack_from("<I", il, i)[0]))
                i += 4
            else:
                out.append((off, full_op, None))
        elif op == 0x45 and i + 4 <= n:  # switch
            cnt = struct.unpack_from("<I", il, i)[0]
            out.append((off, op, cnt))
            i += 4 + cnt * 4
        elif op in ops_1b and i + 1 <= n:
            val = struct.unpack_from("<b", il, i)[0] if op == 0x1F else il[i]
            out.append((off, op, val))
            i += 1
        elif op in ops_4b and i + 4 <= n:
            out.append((off, op, struct.unpack_from("<I", il, i)[0]))
            i += 4
        elif op in ops_8b and i + 8 <= n:
            out.append((off, op, None))
            i += 8
        else:
            out.append((off, op, None))
    return out


def _fnv1a_32_utf16(text: str) -> int:
    h = 0x811C9DC5
    for ch in text:
        h = ((h ^ ord(ch)) * 0x01000193) & 0xFFFFFFFF
    return h


def extract_dll_options_locale(dll_path: Path, raw: bytes) -> Dict[str, str]:
    """Extract CS2 ModSetting Options.* / Assets.* localization keys directly from .NET IL.

    Supports:
      - Direct ModSetting calls: GetSettingsLocaleID, GetOptionTabLocaleID,
        GetOptionGroupLocaleID, GetOptionLabelLocaleID, GetOptionDescLocaleID,
        GetOptionWarningLocaleID, GetBindingMapLocaleID, GetBindingKeyLocaleID,
        GetEnumValueLocaleID<TEnum>
      - C# local helper methods in LocaleEN (e.g. <ReadEntries>g__Tab / Group / Option / Asset)
      - Literal string.Concat descriptions & direct dict.Add(literalKey, literalVal)
      - FNV-1a Curbside.Text[xxxxxxxx] Localized(...) strings when present
    """
    bsjb = raw.find(b"BSJB")
    if bsjb < 0 or bsjb + 20 > len(raw):
        return {}
    try:
        # Parse PE sections so MethodDef RVAs map accurately to file offsets
        pe_off = struct.unpack_from("<I", raw, 0x3C)[0]
        num_sec = struct.unpack_from("<H", raw, pe_off + 6)[0]
        opt_sz = struct.unpack_from("<H", raw, pe_off + 20)[0]
        sec_off = pe_off + 24 + opt_sz
        sections: List[Tuple[int, int, int]] = []
        for s_i in range(num_sec):
            o = sec_off + s_i * 40
            vsize, va, rsize, rptr = struct.unpack_from("<IIII", raw, o + 8)
            sections.append((va, max(vsize, rsize), rptr))

        def rva_to_off(rva: int) -> Optional[int]:
            if rva == 0:
                return None
            for va, sz, rp in sections:
                if va <= rva < va + sz:
                    return rp + (rva - va)
            return None

        ver_len = struct.unpack_from("<I", raw, bsjb + 12)[0]
        pos = (bsjb + 16 + ver_len + 3) & ~3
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

        if "#~" not in streams or "#Strings" not in streams or "#US" not in streams or "#Blob" not in streams:
            return {}

        st_off, _ = streams["#Strings"]
        us_off, us_sz = streams["#US"]
        blob_off, blob_sz = streams["#Blob"]

        def get_str(idx: int) -> str:
            end = raw.index(b"\x00", st_off + idx)
            return raw[st_off + idx : end].decode("utf-8", errors="replace")

        def read_compressed_uint(buf_off: int) -> Tuple[int, int]:
            b0 = raw[buf_off]
            if (b0 & 0x80) == 0:
                return b0, buf_off + 1
            if (b0 & 0xC0) == 0x80:
                return ((b0 & 0x3F) << 8) | raw[buf_off + 1], buf_off + 2
            val = (
                ((b0 & 0x1F) << 24)
                | (raw[buf_off + 1] << 16)
                | (raw[buf_off + 2] << 8)
                | raw[buf_off + 3]
            )
            return val, buf_off + 4

        def read_us(token: int) -> Optional[str]:
            idx = token & 0x00FFFFFF
            i = us_off + idx
            if idx <= 0 or i >= us_off + us_sz:
                return None
            slen, data_start = read_compressed_uint(i)
            if slen <= 1 or data_start + slen - 1 > us_off + us_sz:
                return ""
            return raw[data_start : data_start + slen - 1].decode("utf-16le", errors="replace")

        def read_blob(idx: int) -> bytes:
            i = blob_off + idx
            if idx <= 0 or i >= blob_off + blob_sz:
                return b""
            blen, data_start = read_compressed_uint(i)
            return raw[data_start : data_start + blen]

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
        blob_sz_w = 4 if (heap_sizes & 4) else 2

        def rd(off: int, sz: int) -> int:
            return struct.unpack_from("<I", raw, off)[0] if sz == 4 else struct.unpack_from("<H", raw, off)[0]

        def cidx_sz(tables: List[int], bits: int) -> int:
            return 4 if max(rc.get(t, 0) for t in tables) >= (1 << (16 - bits)) else 2

        def tidx_sz(t: int) -> int:
            return 4 if rc.get(t, 0) >= 65536 else 2

        row_sizes = {
            0x00: 2 + str_sz + guid_sz * 3,
            0x01: cidx_sz([0x00, 0x1A, 0x23, 0x01], 2) + str_sz * 2,
            0x02: 4 + str_sz * 2 + cidx_sz([0x02, 0x01, 0x1B], 2) + tidx_sz(0x04) + tidx_sz(0x06),
            0x03: tidx_sz(0x04),
            0x04: 2 + str_sz + blob_sz_w,
            0x05: tidx_sz(0x06),
            0x06: 4 + 2 + 2 + str_sz + blob_sz_w + tidx_sz(0x08),
            0x07: tidx_sz(0x08),
            0x08: 2 + 2 + str_sz,
            0x09: tidx_sz(0x02) + cidx_sz([0x02, 0x01, 0x1B], 2),
            0x0A: cidx_sz([0x02, 0x01, 0x1A, 0x06, 0x1B], 3) + str_sz + blob_sz_w,
            0x0B: 2 + cidx_sz([0x04, 0x08, 0x17], 2) + blob_sz_w,
            0x0C: cidx_sz(
                [0x06, 0x04, 0x01, 0x02, 0x08, 0x09, 0x0A, 0x00, 0x0E, 0x17, 0x14, 0x11, 0x1A, 0x1B, 0x20, 0x23, 0x26, 0x27, 0x28, 0x2A, 0x2C, 0x2B],
                5,
            )
            + cidx_sz([0x06, 0x0A], 3)
            + blob_sz_w,
            0x0D: cidx_sz([0x04, 0x08], 1) + blob_sz_w,
            0x0E: 2 + cidx_sz([0x02, 0x06, 0x20], 2) + blob_sz_w,
            0x0F: 2 + 4 + tidx_sz(0x02),
            0x10: 4 + tidx_sz(0x04),
            0x11: blob_sz_w,
            0x12: tidx_sz(0x02) + tidx_sz(0x14),
            0x13: tidx_sz(0x14),
            0x14: 2 + str_sz + cidx_sz([0x02, 0x01, 0x1B], 2),
            0x15: tidx_sz(0x02) + tidx_sz(0x17),
            0x16: tidx_sz(0x17),
            0x17: 2 + str_sz + blob_sz_w,
            0x18: 2 + tidx_sz(0x06) + cidx_sz([0x14, 0x17], 1),
            0x19: tidx_sz(0x02) + cidx_sz([0x06, 0x0A], 1) + cidx_sz([0x06, 0x0A], 1),
            0x1A: str_sz,
            0x1B: blob_sz_w,
            0x1C: 2 + cidx_sz([0x04, 0x06], 1) + str_sz + tidx_sz(0x1A),
            0x1D: 4 + tidx_sz(0x04),
            0x20: 4 + 8 + 4 + blob_sz_w + str_sz * 2,
            0x21: 4,
            0x22: 4 + 4 + 4,
            0x23: 8 + 4 + blob_sz_w + str_sz * 2 + blob_sz_w,
            0x24: 4 + tidx_sz(0x23),
            0x25: 4 + 4 + 4 + tidx_sz(0x23),
            0x26: 4 + str_sz + blob_sz_w,
            0x27: 4 + 4 + str_sz * 2 + cidx_sz([0x26, 0x23, 0x27], 2),
            0x28: 4 + 4 + str_sz + cidx_sz([0x26, 0x23, 0x27], 2),
            0x29: tidx_sz(0x02) * 2,
            0x2A: 2 + 2 + cidx_sz([0x02, 0x06], 1) + str_sz,
            0x2B: cidx_sz([0x06, 0x0A], 1) + blob_sz_w,
        }
        offs: Dict[int, int] = {}
        cur = p
        for tid in range(0x2C):
            if tid in rc:
                offs[tid] = cur
                cur += rc[tid] * row_sizes[tid]

        # TypeRef (0x01)
        type_refs: List[Tuple[str, str]] = []
        if 0x01 in offs:
            rs_sz = cidx_sz([0x00, 0x1A, 0x23, 0x01], 2)
            for i in range(rc[0x01]):
                o = offs[0x01] + i * row_sizes[0x01]
                ni = rd(o + rs_sz, str_sz)
                nsi = rd(o + rs_sz + str_sz, str_sz)
                type_refs.append((get_str(nsi), get_str(ni)))

        # Field (0x04)
        field_names: Dict[int, str] = {}
        if 0x04 in offs:
            for i in range(1, rc[0x04] + 1):
                o = offs[0x04] + (i - 1) * row_sizes[0x04]
                field_names[i] = get_str(rd(o + 2, str_sz))

        # Constant (0x0B) -> Field row -> int/str value
        field_constants: Dict[int, Any] = {}
        if 0x0B in offs:
            p_sz = cidx_sz([0x04, 0x08, 0x17], 2)
            for i in range(rc[0x0B]):
                o = offs[0x0B] + i * row_sizes[0x0B]
                ctype = raw[o]
                parent = rd(o + 2, p_sz)
                bidx = rd(o + 2 + p_sz, blob_sz_w)
                if (parent & 3) == 0:  # Field
                    frow = parent >> 2
                    bval = read_blob(bidx)
                    if ctype == 0x0E:  # STRING
                        field_constants[frow] = bval.decode("utf-16le", errors="replace")
                    elif ctype == 0x08 and len(bval) == 4:  # I4
                        field_constants[frow] = struct.unpack("<i", bval)[0]
                    elif ctype == 0x05 and len(bval) == 1:  # U1
                        field_constants[frow] = bval[0]
                    elif ctype == 0x06 and len(bval) == 2:  # I2
                        field_constants[frow] = struct.unpack("<h", bval)[0]

        # TypeDef (0x02)
        tdor_sz = cidx_sz([0x02, 0x01, 0x1B], 2)
        type_defs: List[Tuple[str, str, str, int, int, int, int]] = []
        if 0x02 in offs:
            n_td = rc[0x02]
            for i in range(n_td):
                o = offs[0x02] + i * row_sizes[0x02]
                ni = rd(o + 4, str_sz)
                nsi = rd(o + 4 + str_sz, str_sz)
                ext = rd(o + 4 + str_sz * 2, tdor_sz)
                f_idx = rd(o + 4 + str_sz * 2 + tdor_sz, tidx_sz(0x04))
                m_idx = rd(o + 4 + str_sz * 2 + tdor_sz + tidx_sz(0x04), tidx_sz(0x06))
                if i + 1 < n_td:
                    o2 = offs[0x02] + (i + 1) * row_sizes[0x02]
                    f_end = rd(o2 + 4 + str_sz * 2 + tdor_sz, tidx_sz(0x04))
                    m_end = rd(o2 + 4 + str_sz * 2 + tdor_sz + tidx_sz(0x04), tidx_sz(0x06))
                else:
                    f_end = rc.get(0x04, 0) + 1
                    m_end = rc.get(0x06, 0) + 1
                ext_tag = ext & 3
                ext_row = ext >> 2
                base_name = type_refs[ext_row - 1][1] if (ext_tag == 1 and 1 <= ext_row <= len(type_refs)) else ""
                type_defs.append((get_str(nsi), get_str(ni), base_name, f_idx, f_end, m_idx, m_end))

        # Enum maps: TypeDef 1-based row -> (enum_name, {int_val: member_name})
        enum_maps: Dict[int, Tuple[str, Dict[int, str]]] = {}
        for td_row, (_ns, tn, base, f_idx, f_end, _m0, _m1) in enumerate(type_defs, start=1):
            if base == "Enum":
                val_map: Dict[int, str] = {}
                seq = 0
                for fi in range(f_idx, f_end):
                    fname = field_names.get(fi, "")
                    if not fname or fname == "value__":
                        continue
                    v = field_constants.get(fi, seq)
                    if isinstance(v, int):
                        val_map[v] = fname
                        seq = v + 1
                enum_maps[td_row] = (tn, val_map)

        # MethodDef (0x06)
        mdef_names: Dict[int, str] = {}
        mdef_rvas: Dict[int, int] = {}
        if 0x06 in offs:
            for i in range(1, rc[0x06] + 1):
                o = offs[0x06] + (i - 1) * row_sizes[0x06]
                mdef_rvas[i] = rd(o, 4)
                mdef_names[0x06000000 | i] = get_str(rd(o + 8, str_sz))

        # InterfaceImpl (0x09)
        ifaces: List[Tuple[int, str]] = []
        if 0x09 in offs:
            for i in range(rc[0x09]):
                o = offs[0x09] + i * row_sizes[0x09]
                cls = rd(o, tidx_sz(0x02))
                ifc = rd(o + tidx_sz(0x02), tdor_sz)
                tag = ifc & 3
                row = ifc >> 2
                iname = type_refs[row - 1][1] if (tag == 1 and 1 <= row <= len(type_refs)) else ""
                ifaces.append((cls, iname))

        # MemberRef (0x0A)
        mref_names: Dict[int, str] = {}
        if 0x0A in offs:
            mrp_sz = cidx_sz([0x02, 0x01, 0x1A, 0x06, 0x1B], 3)
            for i in range(1, rc[0x0A] + 1):
                o = offs[0x0A] + (i - 1) * row_sizes[0x0A]
                mref_names[0x0A000000 | i] = get_str(rd(o + mrp_sz, str_sz))

        # MethodSpec (0x2B): map generic method calls like GetEnumValueLocaleID<LogLevel>
        mspec_enum_info: Dict[int, Tuple[str, int]] = {}
        if 0x2B in offs:
            ms_sz = cidx_sz([0x06, 0x0A], 1)
            for i in range(1, rc[0x2B] + 1):
                o = offs[0x2B] + (i - 1) * row_sizes[0x2B]
                coded = rd(o, ms_sz)
                bidx = rd(o + ms_sz, blob_sz_w)
                mtok = (0x06000000 if (coded & 1) == 0 else 0x0A000000) | (coded >> 1)
                mname = mdef_names.get(mtok) or mref_names.get(mtok) or ""
                if mname == "GetEnumValueLocaleID":
                    sig = read_blob(bidx)
                    # GenericInstMethod sig: 0x0A, arity(1), ELEMENT_TYPE_VALUETYPE(0x11), TypeDefOrRefEncoded
                    if len(sig) >= 4 and sig[0] == 0x0A and sig[2] == 0x11:
                        # Decode compressed uint at sig[3:]
                        s3 = sig[3]
                        if (s3 & 0x80) == 0:
                            tdor = s3
                        elif (s3 & 0xC0) == 0x80 and len(sig) >= 5:
                            tdor = ((s3 & 0x3F) << 8) | sig[4]
                        else:
                            tdor = 0
                        if (tdor & 3) == 0:  # TypeDef
                            mspec_enum_info[0x2B000000 | i] = (mname, tdor >> 2)

        all_call_names: Dict[int, str] = {**mdef_names, **mref_names}

        asm_name = dll_path.stem
        mod_full: Optional[str] = None
        setting_name: Optional[str] = None
        for cls_idx, iname in ifaces:
            if iname == "IMod" and 1 <= cls_idx <= len(type_defs):
                ns, tn = type_defs[cls_idx - 1][0], type_defs[cls_idx - 1][1]
                mod_full = f"{ns}.{tn}" if ns else tn
        for _ns, tn, base, *_ in type_defs:
            if base == "ModSetting":
                setting_name = tn
        if not mod_full or not setting_name:
            return {}

        mod_id_str = f"{asm_name}.{mod_full}"

        def get_method_il(m_row: int) -> Optional[bytes]:
            rva = mdef_rvas.get(m_row, 0)
            off = rva_to_off(rva)
            if off is None or off >= len(raw):
                return None
            b0 = raw[off]
            if (b0 & 3) == 2:
                il_off = off + 1
                il_sz = b0 >> 2
            elif (b0 & 3) == 3:
                hdr_sz = (raw[off + 1] >> 4) * 4
                il_sz = struct.unpack_from("<I", raw, off + 4)[0]
                il_off = off + hdr_sz
            else:
                return None
            if il_off + il_sz > len(raw):
                return None
            return raw[il_off : il_off + il_sz]

        # Detect C# local helper functions in LocaleEN (e.g. <ReadEntries>g__Tab|2_0)
        helper_kinds: Dict[int, str] = {}
        for mtok, mname in mdef_names.items():
            if "g__" not in mname:
                continue
            il_bytes = get_method_il(mtok & 0xFFFFFF)
            if not il_bytes:
                continue
            insns = _decode_il_instructions(il_bytes)
            h_calls = {
                all_call_names.get(opnd, "")
                for _, op, opnd in insns
                if op in (0x28, 0x6F) and opnd is not None
            }
            h_strs = {
                read_us(opnd) or ""
                for _, op, opnd in insns
                if op == 0x72 and opnd is not None and (opnd >> 24) == 0x70
            }
            if "GetOptionLabelLocaleID" in h_calls and "GetOptionDescLocaleID" in h_calls:
                helper_kinds[mtok] = "option_pair"
            elif "GetOptionTabLocaleID" in h_calls:
                helper_kinds[mtok] = "tab"
            elif "GetOptionGroupLocaleID" in h_calls:
                helper_kinds[mtok] = "group"
            elif "Assets.NAME[" in h_strs and "Assets.DESCRIPTION[" in h_strs:
                helper_kinds[mtok] = "asset_pair"

        options: Dict[str, str] = {}

        # Inspect every ReadEntries method body using exact IL decoding + lightweight value tracking
        for mtok, mname in mdef_names.items():
            if mname != "ReadEntries":
                continue
            il_bytes = get_method_il(mtok & 0xFFFFFF)
            if not il_bytes or len(il_bytes) < 12:
                continue
            insns = _decode_il_instructions(il_bytes)

            # Track recent pushed values + locals for string.Concat resolution
            locals_str: Dict[int, str] = {}
            val_stack: List[Any] = []
            # Track a small array buffer when C# compiles string.Concat(new string[] { ... })
            arr_items: List[Optional[str]] = []
            pending_key: Optional[str] = None

            def pop_n(cnt: int) -> List[Any]:
                if cnt <= 0:
                    return []
                res = val_stack[-cnt:] if len(val_stack) >= cnt else [None] * (cnt - len(val_stack)) + val_stack[:]
                del val_stack[-cnt:]
                return res

            def last_str() -> Optional[str]:
                for x in reversed(val_stack):
                    if isinstance(x, str):
                        return x
                return None

            for idx_i, (_off, op, opnd) in enumerate(insns):
                if op == 0x72 and opnd is not None and (opnd >> 24) == 0x70:  # ldstr
                    s = read_us(opnd)
                    val_stack.append(s)
                elif 0x16 <= op <= 0x1E:  # ldc.i4.0 .. ldc.i4.8
                    val_stack.append(op - 0x16)
                elif op == 0x15:  # ldc.i4.m1
                    val_stack.append(-1)
                elif op in (0x1F, 0x20) and opnd is not None:  # ldc.i4.s / ldc.i4
                    val_stack.append(opnd)
                elif op == 0x0A:  # stloc.0
                    locals_str[0] = val_stack.pop() if val_stack else ""
                elif op == 0x0B:  # stloc.1
                    locals_str[1] = val_stack.pop() if val_stack else ""
                elif op == 0x0C:  # stloc.2
                    locals_str[2] = val_stack.pop() if val_stack else ""
                elif op == 0x0D:  # stloc.3
                    locals_str[3] = val_stack.pop() if val_stack else ""
                elif op == 0x13 and opnd is not None:  # stloc.s
                    locals_str[opnd] = val_stack.pop() if val_stack else ""
                elif op == 0x06:  # ldloc.0
                    val_stack.append(locals_str.get(0))
                elif op == 0x07:  # ldloc.1
                    val_stack.append(locals_str.get(1))
                elif op == 0x08:  # ldloc.2
                    val_stack.append(locals_str.get(2))
                elif op == 0x09:  # ldloc.3
                    val_stack.append(locals_str.get(3))
                elif op == 0x11 and opnd is not None:  # ldloc.s
                    val_stack.append(locals_str.get(opnd))
                elif op == 0x8D:  # newarr
                    sz = val_stack.pop() if val_stack else 0
                    arr_items = [None] * (sz if isinstance(sz, int) and 0 < sz <= 32 else 0)
                    val_stack.append(("ARRAY", arr_items))
                elif op == 0xA2:  # stelem.ref
                    elem = val_stack.pop() if val_stack else None
                    aidx = val_stack.pop() if val_stack else None
                    arr = val_stack.pop() if val_stack else None
                    if isinstance(arr, tuple) and arr[0] == "ARRAY" and isinstance(aidx, int) and 0 <= aidx < len(arr[1]):
                        arr[1][aidx] = elem if isinstance(elem, str) else None
                elif op == 0x25:  # dup
                    if val_stack:
                        val_stack.append(val_stack[-1])
                elif op == 0x73 and opnd is not None:  # newobj
                    cname = all_call_names.get(opnd, "")
                    if cname == ".ctor" and len(val_stack) >= 2 and isinstance(val_stack[-1], int) and isinstance(val_stack[-2], int):
                        cnt_val = val_stack.pop()
                        ch_val = val_stack.pop()
                        if ch_val in (10, 13):
                            val_stack.append("\n")
                        elif 32 <= ch_val <= 126 and 0 < cnt_val <= 16:
                            val_stack.append(chr(ch_val) * cnt_val)
                        else:
                            val_stack.append("\n")
                elif op in (0x28, 0x6F) and opnd is not None:  # call / callvirt
                    cname = all_call_names.get(opnd, "")
                    if opnd in mspec_enum_info:
                        _mn, enum_td_row = mspec_enum_info[opnd]
                        eval_int = None
                        while val_stack:
                            top = val_stack.pop()
                            if isinstance(top, int):
                                eval_int = top
                                break
                        if enum_td_row in enum_maps and eval_int is not None:
                            ename, emap = enum_maps[enum_td_row]
                            member = emap.get(eval_int)
                            if member:
                                pending_key = f"Options.{mod_id_str}.{ename.upper()}[{member}]"
                                val_stack.append(("KEY", pending_key))
                        continue

                    if opnd in helper_kinds:
                        hkind = helper_kinds[opnd]
                        if hkind == "tab":
                            strs = [x for x in val_stack if isinstance(x, str)]
                            if len(strs) >= 2:
                                options[f"Options.TAB[{mod_id_str}.{strs[-2]}]"] = strs[-1]
                            val_stack.clear()
                        elif hkind == "group":
                            strs = [x for x in val_stack if isinstance(x, str)]
                            if len(strs) >= 2:
                                options[f"Options.GROUP[{mod_id_str}.{strs[-2]}]"] = strs[-1]
                            val_stack.clear()
                        elif hkind == "option_pair":
                            strs = [x for x in val_stack if isinstance(x, str)]
                            if len(strs) >= 3:
                                prop, lbl, desc = strs[-3], strs[-2], strs[-1]
                                options[f"Options.OPTION[{mod_id_str}.{setting_name}.{prop}]"] = lbl
                                options[f"Options.OPTION_DESCRIPTION[{mod_id_str}.{setting_name}.{prop}]"] = desc
                            val_stack.clear()
                        elif hkind == "asset_pair":
                            strs = [x for x in val_stack if isinstance(x, str)]
                            if len(strs) >= 3:
                                aid, aname, adesc = strs[-3], strs[-2], strs[-1]
                                options[f"Assets.NAME[{aid}]"] = aname
                                options[f"Assets.DESCRIPTION[{aid}]"] = adesc
                            val_stack.clear()
                        continue

                    if cname == "get_NewLine":
                        val_stack.append("\n")
                    elif cname == "Concat":
                        if val_stack and isinstance(val_stack[-1], tuple) and val_stack[-1][0] == "ARRAY":
                            items = val_stack.pop()[1]
                            if items and all(isinstance(x, str) for x in items):
                                val_stack.append("".join(items))
                            else:
                                val_stack.append(None)
                        else:
                            # Join trailing literal strings pushed for Concat(a, b[, c[, d]])
                            parts: List[str] = []
                            while val_stack and isinstance(val_stack[-1], str) and len(parts) < 4:
                                parts.append(val_stack.pop())
                            if len(parts) >= 2:
                                val_stack.append("".join(reversed(parts)))
                            else:
                                val_stack.append(None)
                    elif cname == "GetSettingsLocaleID":
                        pending_key = f"Options.SECTION[{mod_id_str}]"
                        val_stack.append(("KEY", pending_key))
                    elif cname == "GetBindingMapLocaleID":
                        pending_key = f"Options.INPUT_MAP[{mod_id_str}]"
                        val_stack.append(("KEY", pending_key))
                    elif cname == "GetOptionTabLocaleID":
                        arg = val_stack.pop() if val_stack and isinstance(val_stack[-1], str) else None
                        if arg:
                            pending_key = f"Options.TAB[{mod_id_str}.{arg}]"
                            val_stack.append(("KEY", pending_key))
                    elif cname == "GetOptionGroupLocaleID":
                        arg = val_stack.pop() if val_stack and isinstance(val_stack[-1], str) else None
                        if arg:
                            pending_key = f"Options.GROUP[{mod_id_str}.{arg}]"
                            val_stack.append(("KEY", pending_key))
                    elif cname == "GetOptionLabelLocaleID":
                        arg = val_stack.pop() if val_stack and isinstance(val_stack[-1], str) else None
                        if arg:
                            pending_key = f"Options.OPTION[{mod_id_str}.{setting_name}.{arg}]"
                            val_stack.append(("KEY", pending_key))
                    elif cname == "GetOptionDescLocaleID":
                        arg = val_stack.pop() if val_stack and isinstance(val_stack[-1], str) else None
                        if arg:
                            pending_key = f"Options.OPTION_DESCRIPTION[{mod_id_str}.{setting_name}.{arg}]"
                            val_stack.append(("KEY", pending_key))
                    elif cname == "GetOptionWarningLocaleID":
                        arg = val_stack.pop() if val_stack and isinstance(val_stack[-1], str) else None
                        if arg:
                            pending_key = f"Options.WARNING[{mod_id_str}.{setting_name}.{arg}]"
                            val_stack.append(("KEY", pending_key))
                    elif cname == "GetBindingKeyLocaleID":
                        arg = val_stack.pop() if val_stack and isinstance(val_stack[-1], str) else None
                        if arg:
                            pending_key = f"Options.OPTION[{mod_id_str}/{arg}/binding]"
                            val_stack.append(("KEY", pending_key))
                    elif cname in ("Add", "set_Item"):
                        val = val_stack.pop() if val_stack else None
                        key_obj = val_stack.pop() if val_stack else None
                        if isinstance(key_obj, tuple) and key_obj[0] == "KEY" and isinstance(val, str):
                            if not val.endswith("\n") and val.strip():
                                options[key_obj[1]] = val
                        elif isinstance(key_obj, str) and isinstance(val, str):
                            if (
                                ("." in key_obj or "[" in key_obj)
                                and not key_obj.startswith(" ")
                                and val.strip()
                                and not val.endswith("\n")
                            ):
                                options[key_obj] = val
                        pending_key = None
                        val_stack.clear()

        # Also extract Curbside.Text[xxxxxxxx] FNV-1a keys when a DLL uses Curbside's Localized(...)
        if "Curbside.Text[".encode("utf-16le") in raw:
            loc_tokens = {tok for tok, nm in mdef_names.items() if nm == "Localized"}
            if loc_tokens:
                for mtok in mdef_names:
                    il_bytes = get_method_il(mtok & 0xFFFFFF)
                    if not il_bytes:
                        continue
                    insns = _decode_il_instructions(il_bytes)
                    for idx_i in range(1, len(insns)):
                        _, op, opnd = insns[idx_i]
                        _, p_op, p_opnd = insns[idx_i - 1]
                        if op in (0x28, 0x6F) and opnd in loc_tokens and p_op == 0x72 and p_opnd is not None and (p_opnd >> 24) == 0x70:
                            s = read_us(p_opnd)
                            if s and s.strip():
                                options[f"Curbside.Text[{_fnv1a_32_utf16(s):08x}]"] = s

        return options
    except Exception:
        return {}


_UI_STATIC_CONST_RE = re.compile(r'static\s+([A-Za-z_$][\w$]*)\s*=\s*"([^"\\]+)"')
_UI_CALL_CONST_RE = re.compile(
    r'[A-Za-z_$][\w$]*\(\s*[A-Za-z_$][\w$]*\.([A-Za-z_$][\w$]*)\s*,\s*"((?:[^"\\]|\\.)*)"\s*\)'
)
_UI_CALL_LITERAL_RE = re.compile(
    r'[A-Za-z_$][\w$]*\(\s*"([A-Za-z_][\w]*(?:\.[\w]+)*\[[^"\]\\]+\]|[A-Za-z_][\w]*\.[\w.]+)"\s*,\s*"((?:[^"\\]|\\.)*)"\s*\)'
)
_UI_CALL_NULLISH_RE = re.compile(
    r'[A-Za-z_$][\w$]*\(\s*"([A-Za-z_][\w]*(?:\.[\w]+)*\[[^"\]\\]+\]|[A-Za-z_][\w]*\.[\w.]+)"\s*\)\s*(?:\?\?|\|\|)\s*"((?:[^"\\]|\\.)*)"'
)


def _key_namespace(key: str) -> str:
    return re.split(r"[.\[]", key, maxsplit=1)[0]


def extract_ui_module_fallbacks(text: str, namespaces: Set[str]) -> Dict[str, str]:
    """Extract `translate("Mod.Key", "English fallback")` and `translate("Mod.Key") ?? "English fallback"`
    pairs from a mod's UI bundle (.mjs/.js).

    Many UI mods call `translate(key, fallback)` (or `translate(key) ?? fallback`) for keys that are
    NOT registered in the DLL's locale source, so the English fallback is shown in game. Such keys can
    still be supplied via I18n EveryWhere. Only keys belonging to the mod's own namespaces (or wrapped
    in `Tooltip.LABEL[<ModNamespace>...]`) are kept (never official game keys like `SelectedInfoPanel.*`).
    """
    if not namespaces:
        return {}
    consts: Dict[str, str] = {}
    for m in _UI_STATIC_CONST_RE.finditer(text):
        consts.setdefault(m.group(1), m.group(2))

    def _matches_ns(token: str) -> bool:
        if len(token) < 4:
            return False
        return any(token == n or (len(n) >= 4 and (token.startswith(n) or n.startswith(token))) for n in namespaces)

    def ns_ok(key: str) -> bool:
        if _matches_ns(_key_namespace(key)):
            return True
        if key.startswith("Tooltip.") and "[" in key:
            inner = key.split("[", 1)[1].rstrip("]")
            return _matches_ns(_key_namespace(inner))
        return False

    def decode(s: str) -> str:
        try:
            return json.loads(f'"{s}"')
        except Exception:
            return s

    found: Dict[str, str] = {}
    for m in _UI_CALL_CONST_RE.finditer(text):
        key = consts.get(m.group(1))
        val = decode(m.group(2)).strip()
        if key and val and ns_ok(key):
            found.setdefault(key, val)
    for rx in (_UI_CALL_LITERAL_RE, _UI_CALL_NULLISH_RE):
        for m in rx.finditer(text):
            key, val = m.group(1), decode(m.group(2)).strip()
            if val and ns_ok(key):
                found.setdefault(key, val)
    return found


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
    ui_bundles: List[str] = []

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
        elif extract_dll and suffix in (".mjs", ".js") and "node_modules" not in rel.lower():
            try:
                ui_bundles.append(file_path.read_text(encoding="utf-8", errors="ignore"))
            except Exception:
                continue

    if ui_bundles and explicit_entries:
        namespaces = {
            _key_namespace(k)
            for k in explicit_entries
            if _key_namespace(k) not in ("Options", "Assets", "AssetPack", "SubServices", "Services", "Menu", "Common")
        }
        for bundle in ui_bundles:
            ui_entries = extract_ui_module_fallbacks(bundle, namespaces)
            added = {k: v for k, v in ui_entries.items() if k not in explicit_entries}
            if added:
                explicit_entries.update(added)
                sources_used.add("ui_fallback")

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
