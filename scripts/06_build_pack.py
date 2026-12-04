"""Step 6: Merge all per-mod packs into a single distributable CS2 localization file.

Outputs:
  - dist/lang/zh-HANS.json (UTF-8 without BOM, sorted)
  - dist/COVERAGE.md (Markdown table of covered mods & progress for GitHub/PDX Mods)
  - Optional deploy copy to local CS2 Mods/<YourMod>/lang/ for instant testing

Modes:
  - normal: Pure Chinese translation
  - bilingual-desc: Chinese name; appends "\\n[EN: <original name>]" to descriptions (search-friendly)
  - bilingual-name: "<中文> (<English>)" for Assets.NAME[...] entries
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
    list_pack_dirs,
    load_config,
    load_manifest,
    now_iso,
    read_json,
    setup_console_utf8,
    write_json,
)


def _format_entry(
    key: str,
    zh_val: str,
    en_val: str,
    en_dict: Dict[str, str],
    mode: str,
) -> str:
    if mode == "normal" or not en_val:
        return zh_val

    if mode == "bilingual-name" and key.startswith("Assets.NAME["):
        if en_val.lower() not in zh_val.lower():
            return f"{zh_val} ({en_val})"
        return zh_val

    if mode == "bilingual-desc" and key.startswith("Assets.DESCRIPTION["):
        asset_id = key[len("Assets.DESCRIPTION[") : -1]
        orig_name = en_dict.get(f"Assets.NAME[{asset_id}]", "")
        if orig_name and orig_name not in zh_val:
            return f"{zh_val}\n[原名: {orig_name}]"
        return zh_val

    return zh_val


def run_build(
    config_path: Optional[Path] = None,
    mode: str = "normal",
    dist_dir_override: Optional[Path] = None,
    deploy_dir_override: Optional[Path] = None,
    deploy: bool = False,
) -> Dict[str, Any]:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    packs_dir: Path = paths["packs_dir"]
    manifest_path: Path = paths["manifest_path"]
    dist_dir: Path = dist_dir_override or paths["dist_dir"]
    target_locale: str = cfg.get("target_locale", "zh-HANS")
    local_mod_output: Optional[Path] = deploy_dir_override or paths["local_mod_output_dir"]

    manifest = load_manifest(manifest_path)
    mods_by_pack = {
        meta.get("pack_dir"): meta for meta in manifest.get("mods", {}).values() if isinstance(meta, dict)
    }

    merged: Dict[str, str] = {}
    conflicts: List[str] = []
    coverage_rows: List[Dict[str, Any]] = []
    total_keys = 0
    total_translated = 0

    for pack_dir in list_pack_dirs(packs_dir):
        en_data: Dict[str, str] = read_json(pack_dir / "en-US.json")
        zh_path = pack_dir / f"{target_locale}.json"
        zh_data: Dict[str, str] = read_json(zh_path) if zh_path.exists() else {}

        pack_translated = 0
        for k, en_val in sorted(en_data.items()):
            zh_val = zh_data.get(k)
            if not isinstance(zh_val, str) or not zh_val.strip():
                continue
            pack_translated += 1
            formatted = _format_entry(k, zh_val.strip(), en_val, en_data, mode)
            if k in merged and merged[k] != formatted:
                conflicts.append(f"{k} (来自 {pack_dir.name})")
            merged[k] = formatted

        total_keys += len(en_data)
        total_translated += pack_translated
        meta = mods_by_pack.get(pack_dir.name, {})
        coverage_rows.append(
            {
                "mod_id": meta.get("mod_id") or pack_dir.name.split("_", 1)[0],
                "name": meta.get("name") or pack_dir.name,
                "version": meta.get("version") or "-",
                "translated": pack_translated,
                "total": len(en_data),
                "pct": (pack_translated / len(en_data) * 100.0) if en_data else 0.0,
            }
        )

    lang_out = dist_dir / "lang" / f"{target_locale}.json"
    write_json(lang_out, merged, sort_keys=True)

    # Generate COVERAGE.md
    overall_pct = (total_translated / total_keys * 100.0) if total_keys else 0.0
    md_lines = [
        "# 已覆盖外文资产模组汉化清单",
        "",
        f"- 更新时间：`{now_iso()}`",
        f"- 构建模式：`{mode}`",
        f"- 总覆盖模组数：**{len(coverage_rows)}** 个",
        f"- 总词条进度：**{total_translated} / {total_keys}** ({overall_pct:.1f}%)",
        "",
        "| Mod ID | 模组名称 | 版本 | 已翻/总计 | 完成度 |",
        "| :--- | :--- | :---: | :---: | :---: |",
    ]
    for row in coverage_rows:
        mod_id = row["mod_id"]
        id_cell = (
            f"[{mod_id}](https://mods.paradoxplaza.com/mods/{mod_id}/Windows)"
            if str(mod_id).isdigit() and str(mod_id) != "00000"
            else str(mod_id)
        )
        md_lines.append(
            f"| {id_cell} | {row['name']} | v{row['version']} | "
            f"{row['translated']}/{row['total']} | {row['pct']:.1f}% |"
        )
    coverage_content = "\n".join(md_lines) + "\n"
    coverage_path = dist_dir / "COVERAGE.md"
    coverage_path.parent.mkdir(parents=True, exist_ok=True)
    coverage_path.write_text(coverage_content, encoding="utf-8", newline="\n")

    # Sync COVERAGE.md to repository root as well for GitHub public display
    root_coverage_path = paths["project_root"] / "COVERAGE.md"
    root_coverage_path.write_text(coverage_content, encoding="utf-8", newline="\n")

    deployed_to: Optional[Path] = None
    if deploy or deploy_dir_override is not None:
        if local_mod_output is None:
            raise ValueError(
                "已启用 --deploy，但未配置 config.json 的 local_mod_output_dir，也未传入 --deploy-dir。"
            )
        target_lang_dir = local_mod_output / "lang"
        target_lang_dir.mkdir(parents=True, exist_ok=True)
        deployed_to = target_lang_dir / f"{target_locale}.json"
        shutil.copy2(lang_out, deployed_to)

    print(
        f"构建完成 (模式={mode}):\n"
        f"  - 合并输出: {lang_out} ({len(merged)} 条词条)\n"
        f"  - 覆盖清单: {coverage_path} ({len(coverage_rows)} 个资产包)\n"
        f"  - 同名 Key 覆盖次数: {len(conflicts)}"
    )
    if deployed_to:
        print(f"  - 已部署到本地测试目录: {deployed_to}")

    return {
        "output_file": str(lang_out),
        "coverage_file": str(coverage_path),
        "entry_count": len(merged),
        "pack_count": len(coverage_rows),
        "conflict_count": len(conflicts),
        "deployed_to": str(deployed_to) if deployed_to else None,
    }


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(description="合并所有资产包翻译，输出可发布的 lang/zh-HANS.json 与覆盖清单")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument(
        "--mode",
        choices=("normal", "bilingual-desc", "bilingual-name"),
        default="normal",
        help="输出模式: normal=纯中文, bilingual-desc=描述附原名, bilingual-name=名称中英双语",
    )
    parser.add_argument("--dist-dir", type=Path, default=None, help="自定义输出目录（默认 dist/）")
    parser.add_argument("--deploy", action="store_true", help="构建后自动复制到 config.json 的 local_mod_output_dir/lang/")
    parser.add_argument("--deploy-dir", type=Path, default=None, help="构建后自动复制到指定本地 Mod 根目录")
    args = parser.parse_args()
    run_build(
        config_path=args.config,
        mode=args.mode,
        dist_dir_override=args.dist_dir,
        deploy_dir_override=args.deploy_dir,
        deploy=args.deploy,
    )


if __name__ == "__main__":
    main()
