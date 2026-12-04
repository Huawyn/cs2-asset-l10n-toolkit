"""Step 6: Merge all per-mod translation files into distributable CS2 language packs.

Builds every target locale under Localization/<locale>/Asset/*.json (e.g. zh-HANS, zh-HANT, ...)
into:
  - dist/lang/<locale>.json
  - mod/lang/<locale>.json (when --deploy is enabled)
  - dist/COVERAGE.md & ./COVERAGE.md (GitHub public coverage table)
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.common import (
    get_locale_asset_dir,
    list_source_files,
    list_target_locales,
    load_config,
    load_manifest,
    now_iso,
    read_json,
    setup_console_utf8,
    write_json,
)


def _format_entry(
    key: str,
    tr_val: str,
    en_val: str,
    en_dict: Dict[str, str],
    mode: str,
    locale: str,
) -> str:
    if mode == "normal" or not en_val:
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
    dist_dir: Path = dist_dir_override or paths["dist_dir"]
    local_mod_output: Optional[Path] = deploy_dir_override or paths["local_mod_output_dir"]
    default_locale: str = cfg.get("target_locale", "zh-HANS")

    src_files = list_source_files(cfg)
    locales = [locale_override] if locale_override else list_target_locales(cfg)
    if not locales:
        locales = [default_locale]

    manifest = load_manifest(manifest_path)
    mods_by_file = {
        meta.get("file"): meta
        for meta in manifest.get("mods", {}).values()
        if isinstance(meta, dict)
    }

    en_cache = {sf.name: read_json(sf) for sf in src_files}
    locale_outputs: Dict[str, Dict[str, Any]] = {}
    primary_rows: List[Dict[str, Any]] = []
    primary_total_keys = 0
    primary_total_translated = 0

    for locale in locales:
        target_dir = get_locale_asset_dir(cfg, locale)
        merged: Dict[str, str] = {}
        conflicts: List[str] = []
        rows: List[Dict[str, Any]] = []
        total_keys = 0
        total_translated = 0

        for sf in src_files:
            fname = sf.name
            en_data = en_cache[fname]
            tr_path = target_dir / fname
            tr_data: Dict[str, str] = read_json(tr_path) if tr_path.exists() else {}

            pack_translated = 0
            for k, en_val in sorted(en_data.items()):
                tr_val = tr_data.get(k)
                if not isinstance(tr_val, str) or not tr_val.strip():
                    continue
                pack_translated += 1
                formatted = _format_entry(k, tr_val.strip(), en_val, en_data, mode, locale)
                if k in merged and merged[k] != formatted:
                    conflicts.append(f"{k} (来自 {fname})")
                merged[k] = formatted

            total_keys += len(en_data)
            total_translated += pack_translated
            meta = mods_by_file.get(fname, {})
            raw_mod_id = meta.get("mod_id") or fname.split("_", 1)[0].lstrip("0") or "0"
            rows.append(
                {
                    "mod_id": raw_mod_id,
                    "file": fname,
                    "name": meta.get("name") or sf.stem,
                    "version": meta.get("version") or "-",
                    "translated": pack_translated,
                    "total": len(en_data),
                    "pct": (pack_translated / len(en_data) * 100.0) if en_data else 0.0,
                }
            )

        lang_out = dist_dir / "lang" / f"{locale}.json"
        write_json(lang_out, merged, sort_keys=True)

        deployed_to: Optional[Path] = None
        if deploy or deploy_dir_override is not None:
            if local_mod_output is None:
                raise ValueError(
                    "已启用 --deploy，但未配置 config.json 的 local_mod_output_dir，也未传入 --deploy-dir。"
                )
            target_lang_dir = local_mod_output / "lang"
            target_lang_dir.mkdir(parents=True, exist_ok=True)
            deployed_to = target_lang_dir / f"{locale}.json"
            shutil.copy2(lang_out, deployed_to)

        locale_outputs[locale] = {
            "output_file": str(lang_out),
            "entry_count": len(merged),
            "pack_count": len(rows),
            "conflict_count": len(conflicts),
            "translated": total_translated,
            "total": total_keys,
            "deployed_to": str(deployed_to) if deployed_to else None,
        }

        if locale == default_locale or not primary_rows:
            primary_rows = rows
            primary_total_keys = total_keys
            primary_total_translated = total_translated

        print(
            f"[{locale}] 构建完成 (模式={mode}): {lang_out} ({len(merged)} 条词条，冲突 {len(conflicts)})"
            + (f" -> 已同步至 {deployed_to}" if deployed_to else "")
        )

    # Generate COVERAGE.md (multi-language summary + per-mod table sorted by Mod ID)
    overall_pct = (primary_total_translated / primary_total_keys * 100.0) if primary_total_keys else 0.0
    lang_summary_parts = [
        f"`{loc}` ({info['entry_count']} 条)" for loc, info in locale_outputs.items()
    ]
    md_lines = [
        "# 已覆盖外文资产模组本地化清单",
        "",
        f"- 更新时间：`{now_iso()}`",
        f"- 构建模式：`{mode}`",
        f"- 已支持语种：{', '.join(lang_summary_parts)}",
        f"- 总覆盖模组数：**{len(primary_rows)}** 个",
        f"- 主语种（`{default_locale}`）词条进度：**{primary_total_translated} / {primary_total_keys}** ({overall_pct:.1f}%)",
        "",
        "| Mod ID | 模组名称 | 词典文件 | 版本 | 已翻/总计 | 完成度 |",
        "| :--- | :--- | :--- | :---: | :---: | :---: |",
    ]
    for row in primary_rows:
        mod_id = str(row["mod_id"])
        id_cell = (
            f"[{mod_id}](https://mods.paradoxplaza.com/mods/{mod_id}/Windows)"
            if mod_id.isdigit() and mod_id != "0"
            else mod_id
        )
        file_link = f"[`{row['file']}`](./Localization/{default_locale}/Asset/{row['file']})"
        md_lines.append(
            f"| {id_cell} | {row['name']} | {file_link} | v{row['version']} | "
            f"{row['translated']}/{row['total']} | {row['pct']:.1f}% |"
        )

    coverage_content = "\n".join(md_lines) + "\n"
    coverage_path = dist_dir / "COVERAGE.md"
    coverage_path.parent.mkdir(parents=True, exist_ok=True)
    coverage_path.write_text(coverage_content, encoding="utf-8", newline="\n")

    root_coverage_path = paths["project_root"] / "COVERAGE.md"
    root_coverage_path.write_text(coverage_content, encoding="utf-8", newline="\n")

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
    parser = argparse.ArgumentParser(description="合并所有语种资产词典，输出 lang/<locale>.json 与 COVERAGE.md")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument("--locale", default=None, help="仅构建指定语种（默认构建全部语种）")
    parser.add_argument(
        "--mode",
        choices=("normal", "bilingual-desc", "bilingual-name"),
        default="normal",
        help="输出模式: normal=纯译文, bilingual-desc=描述附原名, bilingual-name=名称双语",
    )
    parser.add_argument("--dist-dir", type=Path, default=None, help="自定义输出目录")
    parser.add_argument("--deploy", action="store_true", help="构建后同步到 local_mod_output_dir/lang/")
    parser.add_argument("--deploy-dir", type=Path, default=None, help="构建后复制到指定本地 Mod 根目录")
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
