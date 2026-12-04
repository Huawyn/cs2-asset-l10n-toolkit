"""Step 6: Merge all per-mod translation files directly into mod/lang/<locale>.json and COVERAGE.md.

Eliminates redundant intermediate dist/ copies:
  - Writes merged language packs directly to mod/lang/<locale>.json (or --deploy-dir)
  - Writes coverage table directly to ./COVERAGE.md
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.common import (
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
    "Asset": "资产",
    "Mod": "功能模组",
    "Plugin": "插件",
}


def _format_entry(
    key: str,
    tr_val: str,
    en_val: str,
    en_dict: Dict[str, str],
    mode: str,
    locale: str,
    category: str = "Asset",
) -> str:
    if mode == "normal" or not en_val or category != "Asset":
        return tr_val

    if mode == "bilingual-name" and key.startswith("Assets.NAME["):
        if en_val.lower() not in tr_val.lower():
            return f"{tr_val} ({en_val})"
        return tr_val

    if mode == "bilingual-desc" and key.startswith("Assets.DESCRIPTION["):
        asset_id = key[len("Assets.DESCRIPTION[") : -1]
        orig_name = en_dict.get(f"Assets.NAME[{asset_id}]", "")
        if orig_name and orig_name not in tr_val:
            label = "原名" if locale.lower().startswith("zh") else "Original"
            return f"{tr_val}\n[{label}: {orig_name}]"
        return tr_val

    return tr_val


def run_build(
    config_path: Optional[Path] = None,
    locale_override: Optional[str] = None,
    mode: str = "normal",
    dist_dir_override: Optional[Path] = None,
    deploy_dir_override: Optional[Path] = None,
    deploy: bool = False,
) -> Dict[str, Any]:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    manifest_path: Path = paths["manifest_path"]
    project_root: Path = paths["project_root"]
    default_locale: str = cfg.get("target_locale", "zh-HANS")

    # Output directly to deploy_dir_override / dist_dir_override / local_mod_output_dir (mod/)
    output_root: Path = (
        deploy_dir_override
        or dist_dir_override
        or paths["local_mod_output_dir"]
        or (project_root / "mod")
    )

    src_entries = list_source_entries(cfg)
    locales = [locale_override] if locale_override else list_target_locales(cfg)
    if not locales:
        locales = [default_locale]

    manifest = load_manifest(manifest_path)
    mods_by_file = {
        meta.get("file"): meta
        for meta in manifest.get("mods", {}).values()
        if isinstance(meta, dict)
    }

    en_cache = {(cat, sf.name): read_json(sf) for cat, sf in src_entries}
    locale_outputs: Dict[str, Dict[str, Any]] = {}
    primary_rows: List[Dict[str, Any]] = []
    primary_total_keys = 0
    primary_total_translated = 0

    for locale in locales:
        merged: Dict[str, str] = {}
        conflicts: List[str] = []
        rows: List[Dict[str, Any]] = []
        total_keys = 0
        total_translated = 0

        for cat, sf in src_entries:
            fname = sf.name
            en_data = en_cache[(cat, fname)]
            target_dir = get_locale_category_dir(cfg, locale, cat)
            tr_path = target_dir / fname
            tr_data: Dict[str, str] = read_json(tr_path) if tr_path.exists() else {}

            pack_translated = 0
            for k, en_val in sorted(en_data.items()):
                tr_val = tr_data.get(k)
                if not isinstance(tr_val, str) or not tr_val.strip():
                    continue
                pack_translated += 1
                formatted = _format_entry(
                    k, tr_val.strip(), en_val, en_data, mode, locale, category=cat
                )
                if k in merged and merged[k] != formatted:
                    conflicts.append(f"{k} (来自 {cat}/{fname})")
                merged[k] = formatted

            total_keys += len(en_data)
            total_translated += pack_translated
            meta = mods_by_file.get(fname, {})
            raw_mod_id = meta.get("mod_id") or fname.split("_", 1)[0].lstrip("0") or "0"
            rows.append(
                {
                    "category": cat,
                    "mod_id": raw_mod_id,
                    "file": fname,
                    "name": meta.get("name") or sf.stem,
                    "version": meta.get("version") or "-",
                    "translated": pack_translated,
                    "total": len(en_data),
                    "pct": (pack_translated / len(en_data) * 100.0) if en_data else 0.0,
                }
            )

        lang_out = output_root / "lang" / f"{locale}.json"
        write_json(lang_out, merged, sort_keys=True)

        locale_outputs[locale] = {
            "output_file": str(lang_out),
            "entry_count": len(merged),
            "pack_count": len(rows),
            "conflict_count": len(conflicts),
            "translated": total_translated,
            "total": total_keys,
            "deployed_to": str(lang_out),
        }

        if locale == default_locale or not primary_rows:
            primary_rows = rows
            primary_total_keys = total_keys
            primary_total_translated = total_translated

        print(
            f"[{locale}] 构建完成 (模式={mode}): {lang_out} ({len(merged)} 条词条，冲突 {len(conflicts)})"
        )

    # Generate COVERAGE.md directly in repository root
    overall_pct = (primary_total_translated / primary_total_keys * 100.0) if primary_total_keys else 0.0
    lang_summary_parts = [
        f"`{loc}` ({info['entry_count']} 条)" for loc, info in locale_outputs.items()
    ]
    cat_counts: Dict[str, int] = {}
    for r in primary_rows:
        cat_counts[r["category"]] = cat_counts.get(r["category"], 0) + 1
    cat_summary = " / ".join(
        f"{CATEGORY_LABELS.get(c, c)} {n} 个" for c, n in cat_counts.items()
    )
    md_lines = [
        "# 已覆盖外文模组与资产本地化清单",
        "",
        f"- 更新时间：`{now_iso()}`",
        f"- 构建模式：`{mode}`",
        f"- 已支持语种：{', '.join(lang_summary_parts)}",
        f"- 总覆盖模组数：**{len(primary_rows)}** 个（{cat_summary}）",
        f"- 主语种（`{default_locale}`）词条进度：**{primary_total_translated} / {primary_total_keys}** ({overall_pct:.1f}%)",
        "",
        "| 分类 | Mod ID | 模组名称 | 词典文件 | 版本 | 已翻/总计 | 完成度 |",
        "| :---: | :--- | :--- | :--- | :---: | :---: | :---: |",
    ]
    for row in primary_rows:
        mod_id = str(row["mod_id"])
        cat = row["category"]
        cat_label = CATEGORY_LABELS.get(cat, cat)
        id_cell = (
            f"[{mod_id}](https://mods.paradoxplaza.com/mods/{mod_id}/Windows)"
            if mod_id.isdigit() and mod_id != "0"
            else mod_id
        )
        file_link = f"[`{row['file']}`](./Localization/{default_locale}/{cat}/{row['file']})"
        md_lines.append(
            f"| {cat_label} | {id_cell} | {row['name']} | {file_link} | v{row['version']} | "
            f"{row['translated']}/{row['total']} | {row['pct']:.1f}% |"
        )

    coverage_path = project_root / "COVERAGE.md"
    coverage_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8", newline="\n")

    primary_info = locale_outputs.get(default_locale) or next(iter(locale_outputs.values()))
    return {
        "output_file": primary_info["output_file"],
        "coverage_file": str(coverage_path),
        "entry_count": primary_info["entry_count"],
        "pack_count": primary_info["pack_count"],
        "conflict_count": primary_info["conflict_count"],
        "deployed_to": primary_info["deployed_to"],
        "locales": locale_outputs,
    }


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(description="合并所有语种资产词典到 mod/lang/<locale>.json 与 COVERAGE.md")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument("--locale", default=None, help="仅构建指定语种（默认构建全部语种）")
    parser.add_argument(
        "--mode",
        choices=("normal", "bilingual-desc", "bilingual-name"),
        default="normal",
        help="输出模式: normal=纯译文, bilingual-desc=描述附原名, bilingual-name=名称双语",
    )
    parser.add_argument("--dist-dir", type=Path, default=None, help="兼容参数：自定义输出根目录")
    parser.add_argument("--deploy", action="store_true", help="兼容参数（现默认直接输出至 mod/lang/）")
    parser.add_argument("--deploy-dir", type=Path, default=None, help="自定义输出本地 Mod 根目录")
    args = parser.parse_args()
    run_build(
        config_path=args.config,
        locale_override=args.locale,
        mode=args.mode,
        dist_dir_override=args.dist_dir,
        deploy_dir_override=args.deploy_dir,
        deploy=args.deploy,
    )


if __name__ == "__main__":
    main()
