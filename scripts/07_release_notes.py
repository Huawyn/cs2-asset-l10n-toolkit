"""Step 7: Automatic release-notes (ChangeLog) generator & XML syncer.

Compares current Localization/ packs against work/last_release_snapshot.json:
  - Detects newly added asset packs, updated packs, newly added languages, and net new entries
  - Generates clean Chinese release notes in dist/RELEASE_NOTES.md
  - With --apply-xml: bumps ModVersion, updates <ChangeLog>, and syncs counts in
    PublishConfiguration.xml and README.md
  - With --mark-released: records the current state as the new baseline snapshot after publishing
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.common import (
    TRAILING_HEX_HASH_RE,
    get_locale_category_dir,
    list_source_entries,
    list_target_locales,
    load_config,
    load_manifest,
    now_iso,
    read_json,
    setup_console_utf8,
    write_json,
)

CATEGORY_LABELS = {
    "Asset": "资产包",
    "Mod": "功能模组",
    "Plugin": "插件",
}

LOCALE_DISPLAY_NAMES = {
    "zh-HANS": "简体中文",
    "zh-HANT": "繁体中文",
    "ja-JP": "日语",
    "ko-KR": "韩语",
    "de-DE": "德语",
    "fr-FR": "法语",
    "es-ES": "西班牙语",
    "ru-RU": "俄语",
    "pt-BR": "葡萄牙语",
    "it-IT": "意大利语",
    "pl-PL": "波兰语",
}


def _bump_patch_version(version: str) -> str:
    parts = [p for p in version.strip().split(".") if p.isdigit()]
    if len(parts) == 3:
        return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
    if len(parts) == 2:
        return f"{parts[0]}.{int(parts[1]) + 1}.0"
    return "1.0.1"


def _read_current_xml_version(xml_path: Path) -> str:
    if not xml_path.exists():
        return "1.0.0"
    text = xml_path.read_text(encoding="utf-8-sig")
    m = re.search(r'<ModVersion\s+Value="([^"]+)"\s*/>', text)
    return m.group(1).strip() if m else "1.0.0"


def collect_current_state(cfg: Dict[str, Any]) -> Dict[str, Any]:
    paths = cfg["_paths"]
    default_locale: str = cfg.get("target_locale", "zh-HANS")
    manifest = load_manifest(paths["manifest_path"])
    mods_by_file = {
        meta.get("file"): meta
        for meta in manifest.get("mods", {}).values()
        if isinstance(meta, dict)
    }

    src_entries = list_source_entries(cfg)
    locales = list_target_locales(cfg)
    if not locales:
        locales = [default_locale]

    en_cache = {(cat, sf.name): read_json(sf) for cat, sf in src_entries}
    locale_counts: Dict[str, int] = {}
    primary_packs: Dict[str, Dict[str, Any]] = {}

    for locale in locales:
        unique_keys = set()
        for cat, sf in src_entries:
            fname = sf.name
            pack_key = f"{cat}/{fname}"
            en_data = en_cache[(cat, fname)]
            target_dir = get_locale_category_dir(cfg, locale, cat)
            tr_path = target_dir / fname
            tr_data = read_json(tr_path) if tr_path.exists() else {}
            translated = 0
            for k in en_data:
                v = tr_data.get(k)
                if isinstance(v, str) and v.strip():
                    translated += 1
                    unique_keys.add(k)
            if locale == default_locale:
                meta = mods_by_file.get(fname, {})
                mod_id = str(meta.get("mod_id") or fname.split("_", 1)[0].lstrip("0") or "0")
                primary_packs[pack_key] = {
                    "category": cat,
                    "mod_id": mod_id,
                    "name": meta.get("name") or sf.stem,
                    "file": fname,
                    "translated": translated,
                    "total": len(en_data),
                }
        locale_counts[locale] = len(unique_keys)

    xml_path = paths["project_root"] / "mod" / "Properties" / "PublishConfiguration.xml"
    return {
        "captured_at": now_iso(),
        "version": _read_current_xml_version(xml_path),
        "default_locale": default_locale,
        "locales": locale_counts,
        "pack_count": len(primary_packs),
        "unique_entry_count": locale_counts.get(default_locale, 0),
        "packs": primary_packs,
    }


def _normalize_pack_map(raw_packs: Dict[str, Any]) -> Dict[str, Any]:
    norm: Dict[str, Any] = {}
    for k, v in raw_packs.items():
        if "/" not in k:
            cat = (v or {}).get("category") or "Asset"
            norm[f"{cat}/{k}"] = {**v, "category": cat}
        else:
            cat = k.split("/", 1)[0]
            norm[k] = {**v, "category": (v or {}).get("category") or cat}
    return norm


def _compute_diff(prev: Optional[Dict[str, Any]], curr: Dict[str, Any]) -> Dict[str, Any]:
    prev_packs: Dict[str, Any] = _normalize_pack_map((prev or {}).get("packs", {}))
    curr_packs: Dict[str, Any] = _normalize_pack_map(curr.get("packs", {}))
    prev_locales: Dict[str, int] = (prev or {}).get("locales", {})
    curr_locales: Dict[str, int] = curr.get("locales", {})

    added_packs = [curr_packs[f] for f in sorted(curr_packs) if f not in prev_packs]
    removed_packs = [prev_packs[f] for f in sorted(prev_packs) if f not in curr_packs]
    updated_packs = []
    for f in sorted(curr_packs):
        if f in prev_packs:
            old_t = int(prev_packs[f].get("translated", 0))
            new_t = int(curr_packs[f].get("translated", 0))
            if new_t != old_t:
                updated_packs.append({**curr_packs[f], "delta": new_t - old_t})

    added_locales = [loc for loc in sorted(curr_locales) if loc not in prev_locales and curr_locales[loc] > 0]
    prev_unique = int((prev or {}).get("unique_entry_count", 0))
    curr_unique = int(curr.get("unique_entry_count", 0))

    return {
        "has_baseline": prev is not None,
        "prev_version": (prev or {}).get("version", ""),
        "added_packs": added_packs,
        "removed_packs": removed_packs,
        "updated_packs": updated_packs,
        "added_locales": added_locales,
        "net_entry_delta": curr_unique - prev_unique,
    }


def _format_changelog_bullets(curr: Dict[str, Any], diff: Dict[str, Any]) -> List[str]:
    bullets: List[str] = []
    added_packs = diff["added_packs"]
    updated_packs = diff["updated_packs"]
    added_locales = diff["added_locales"]

    if added_locales:
        names = "、".join(LOCALE_DISPLAY_NAMES.get(loc, loc) for loc in added_locales)
        bullets.append(f"- 新增支持语种：{names}。")

    if added_packs:
        by_cat: Dict[str, List[Dict[str, Any]]] = {}
        for p in added_packs:
            by_cat.setdefault(p.get("category") or "Asset", []).append(p)
        parts = []
        for cat in ("Mod", "Plugin", "Asset"):
            plist = by_cat.get(cat)
            if not plist:
                continue
            label = CATEGORY_LABELS.get(cat, cat)
            sample_names = [TRAILING_HEX_HASH_RE.sub("", p["name"]).strip() for p in plist[:5]]
            suffix = "等" if len(plist) > 5 else ""
            detail = f"（包含{'、'.join(sample_names)}{suffix}）" if sample_names else ""
            parts.append(f"新增 {len(plist)} 个{label}{detail}")
        bullets.append(
            f"- {'；'.join(parts)}，总收录增至 {curr['pack_count']} 个模组与资产包、{curr['unique_entry_count']} 条对齐官方术语的译文。"
        )
    elif updated_packs:
        delta = diff["net_entry_delta"]
        sign = f"+{delta}" if delta > 0 else str(delta)
        bullets.append(
            f"- 更新 {len(updated_packs)} 个已有模组/资产包译文（净变化 {sign} 条），总收录 {curr['pack_count']} 个模组与资产包、{curr['unique_entry_count']} 条译文。"
        )
    else:
        bullets.append(
            f"- 校对并优化现有译文，当前共收录 {curr['pack_count']} 个模组与资产包、{curr['unique_entry_count']} 条对齐官方术语的译文。"
        )

    if added_packs and updated_packs:
        bullets.append(f"- 同步更新 {len(updated_packs)} 个已有资产包的新增词条并优化译文。")

    if diff["removed_packs"]:
        bullets.append(f"- 清理 {len(diff['removed_packs'])} 个冗余或原生中文资产包，保持合集纯粹。")

    return bullets


def _round_down_ten(n: int) -> int:
    return (n // 10) * 10


def _apply_to_xml_and_readme(
    project_root: Path,
    next_version: str,
    bullets: List[str],
    pack_count: int,
    unique_count: int,
) -> Tuple[bool, bool]:
    xml_path = project_root / "mod" / "Properties" / "PublishConfiguration.xml"
    readme_path = project_root / "README.md"
    approx_entries = _round_down_ten(unique_count)
    xml_updated = False
    readme_updated = False

    if xml_path.exists():
        text = xml_path.read_text(encoding="utf-8-sig")
        text = re.sub(
            r'<ModVersion\s+Value="[^"]+"\s*/>',
            f'<ModVersion Value="{next_version}" />',
            text,
            count=1,
        )
        changelog_block = "<ChangeLog>\n" + "\n".join(bullets) + "\n  </ChangeLog>"
        text = re.sub(
            r"<ChangeLog>.*?</ChangeLog>",
            changelog_block,
            text,
            flags=re.DOTALL,
            count=1,
        )
        # Update numeric summary in LongDescription
        text = re.sub(
            r"目前已收录 \*\*\d+ 个(?:纯外文资产包|外文与区域资产包|外文模组与资产包)、\d+ 余条(?:资产)?译文\*\*",
            f"目前已收录 **{pack_count} 个外文模组与资产包、{approx_entries} 余条译文**",
            text,
        )
        text = re.sub(
            r"（已覆盖 \d+ 个(?:外文(?:与区域)?资产包|外文模组与资产包)、\d+ 余条译文）",
            f"（已覆盖 {pack_count} 个外文模组与资产包、{approx_entries} 余条译文）",
            text,
        )
        xml_path.write_text(text, encoding="utf-8", newline="\n")
        xml_updated = True

    if readme_path.exists():
        rtext = readme_path.read_text(encoding="utf-8-sig")
        rtext = re.sub(
            r"\[查看全部 \d+ 个已收录(?:资产包|模组与资产包)（COVERAGE\.md）\]",
            f"[查看全部 {pack_count} 个已收录模组与资产包（COVERAGE.md）]",
            rtext,
        )
        rtext = re.sub(
            r"（`zh-HANS`，已收录 \d+ 个(?:纯外文|外文与区域)?(?:资产包|模组与资产包)、\d+ 余条译文）",
            f"（`zh-HANS`，已收录 {pack_count} 个外文模组与资产包、{approx_entries} 余条译文）",
            rtext,
        )
        readme_path.write_text(rtext, encoding="utf-8", newline="\n")
        readme_updated = True

    return xml_updated, readme_updated


def run_release_notes(
    config_path: Optional[Path] = None,
    version_override: Optional[str] = None,
    apply_xml: bool = False,
    mark_released: bool = False,
) -> Dict[str, Any]:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    project_root: Path = paths["project_root"]
    notes_path: Path = paths["release_notes_path"]
    snapshot_path = project_root / "work" / "last_release_snapshot.json"

    curr = collect_current_state(cfg)
    prev = read_json(snapshot_path) if snapshot_path.exists() else None
    diff = _compute_diff(prev, curr)

    base_version = diff["prev_version"] or curr["version"]
    next_version = version_override or (
        _bump_patch_version(base_version) if diff["has_baseline"] else curr["version"]
    )
    bullets = _format_changelog_bullets(curr, diff)

    md_lines = [
        f"# 更新概览 (建议版本: v{next_version})",
        "",
        f"- 生成时间：`{now_iso()}`",
        f"- 对比基准：`v{diff['prev_version']}`" if diff["has_baseline"] else "- 对比基准：无历史基准（首次记录）",
        f"- 当前总计：**{curr['pack_count']}** 个资产包，**{curr['unique_entry_count']}** 条唯一译文（较上版净增 {diff['net_entry_delta']:+d} 条）",
        "",
        "## 可直接用于 Paradox Mods `<ChangeLog>` 的更新记录",
        "",
        *bullets,
    ]
    if diff["added_packs"]:
        md_lines.extend(["", f"## 本次新增资产包 ({len(diff['added_packs'])} 个)", ""])
        for p in diff["added_packs"]:
            md_lines.append(f"- `{p['mod_id']}` {p['name']}（{p['translated']} 条）")
    if diff["updated_packs"]:
        md_lines.extend(["", f"## 本次更新的老资产包 ({len(diff['updated_packs'])} 个)", ""])
        for p in diff["updated_packs"]:
            md_lines.append(f"- `{p['mod_id']}` {p['name']}（{p['delta']:+d} 条）")

    notes_path.parent.mkdir(parents=True, exist_ok=True)
    notes_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8", newline="\n")

    if apply_xml:
        xml_ok, readme_ok = _apply_to_xml_and_readme(
            project_root=project_root,
            next_version=next_version,
            bullets=bullets,
            pack_count=curr["pack_count"],
            unique_count=curr["unique_entry_count"],
        )
        print(f"已自动写入 v{next_version} 与更新记录 -> PublishConfiguration.xml={xml_ok}, README.md={readme_ok}")

    if mark_released:
        curr["version"] = version_override or _read_current_xml_version(
            project_root / "mod" / "Properties" / "PublishConfiguration.xml"
        )
        write_json(snapshot_path, curr, sort_keys=True)
        print(f"已将 v{curr['version']} ({curr['pack_count']} 包 / {curr['unique_entry_count']} 条) 记录为最新发版基准。")
    else:
        print(f"\n=== 自动生成更新概览 (建议版本 v{next_version}) ===")
        for line in bullets:
            print(" ", line)
        print(f"详细清单已保存到: {notes_path}")

    return {
        "next_version": next_version,
        "bullets": bullets,
        "added_count": len(diff["added_packs"]),
        "updated_count": len(diff["updated_packs"]),
        "net_entry_delta": diff["net_entry_delta"],
        "notes_file": str(notes_path),
    }


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(description="自动对比上版发版快照，生成更新概览并可选写入 PublishConfiguration.xml")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument("--version", default=None, help="手动指定新版本号（默认自动递增补丁号，如 1.0.1 -> 1.0.2）")
    parser.add_argument("--apply-xml", action="store_true", help="自动写入 PublishConfiguration.xml 的版本号、ChangeLog 与 README 计数")
    parser.add_argument("--mark-released", action="store_true", help="发版成功后记录当前状态为最新基准快照")
    args = parser.parse_args()
    run_release_notes(
        config_path=args.config,
        version_override=args.version,
        apply_xml=args.apply_xml,
        mark_released=args.mark_released,
    )


if __name__ == "__main__":
    main()
