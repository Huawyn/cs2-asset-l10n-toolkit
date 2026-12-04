"""Unified CLI entrypoint for the Cities: Skylines II Asset Localization Toolkit.

Examples:
  python cs2l10n.py extract --skip-existing-zh
  python cs2l10n.py diff --baseline work/vanilla_en.json --dump work/all_en.json
  python cs2l10n.py todo --locale zh-HANS
  python cs2l10n.py translate --dry-run
  python cs2l10n.py lint
  python cs2l10n.py build --mode bilingual-desc --deploy
  python cs2l10n.py status
"""

from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path

from scripts.common import (
    get_locale_category_dir,
    list_source_entries,
    load_config,
    load_manifest,
    read_json,
    setup_console_utf8,
)


def cmd_status(config_path: Path | None, locale_override: str | None) -> None:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    manifest = load_manifest(paths["manifest_path"])
    target_locale: str = locale_override or cfg.get("target_locale", "zh-HANS")

    mods_by_file = {
        meta.get("file"): meta
        for meta in manifest.get("mods", {}).values()
        if isinstance(meta, dict)
    }

    src_entries = list_source_entries(cfg)
    if not src_entries:
        print("当前还没有任何已提取的词典包。请先运行: python cs2l10n.py extract")
        return

    total_en = 0
    total_tr = 0
    print(f"目标语种: {target_locale}")
    print(f"{'分类/词典文件名':<50} {'版本':<8} {'已翻/总计':<12} {'进度':>7}")
    print("-" * 82)
    for cat, sf in src_entries:
        en_data = read_json(sf)
        tr_path = get_locale_category_dir(cfg, target_locale, cat) / sf.name
        tr_data = read_json(tr_path) if tr_path.exists() else {}
        n_en = len(en_data)
        n_tr = sum(1 for k in en_data if isinstance(tr_data.get(k), str) and tr_data[k].strip())
        total_en += n_en
        total_tr += n_tr
        ver = (mods_by_file.get(sf.name) or {}).get("version", "-")
        pct = (n_tr / n_en * 100.0) if n_en else 100.0
        rel_label = f"{cat}/{sf.name}"
        print(f"{rel_label:<50} v{str(ver):<7} {f'{n_tr}/{n_en}':<12} {pct:6.1f}%")

    print("-" * 82)
    overall = (total_tr / total_en * 100.0) if total_en else 100.0
    print(f"{'总计 (' + str(len(src_entries)) + ' 个词典包)':<59} {f'{total_tr}/{total_en}':<12} {overall:6.1f}%")


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(
        prog="cs2l10n",
        description="《都市：天际线 2》外文资产多语言本地化自动化工具集",
    )
    parser.add_argument("--config", type=Path, default=None, help="全局自定义 config.json 路径")
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. extract
    p_ext = sub.add_parser("extract", help="扫描 pdx_mods / mods_subscribed 提取外文资产或功能模组词条")
    p_ext.add_argument("--mods-dir", type=Path, default=None)
    p_ext.add_argument("--category", default="Asset", choices=("Asset", "Mod"))
    p_ext.add_argument("--include-all-keys", action="store_true")
    p_ext.add_argument("--skip-existing-zh", action="store_true")
    p_ext.add_argument("--skip-i18n-builtin", action="store_true")
    p_ext.add_argument("--mod-ids", nargs="+", default=None)
    p_ext.add_argument("--import-json", type=Path, default=None, help="直接导入外部导出的 en-US.json 到指定分类")
    p_ext.add_argument("--name", default=None, help="配合 --import-json 指定显示名称")

    # 2. diff
    p_diff = sub.add_parser("diff", help="对比游戏内导出全量字典与原版基准字典")
    p_diff.add_argument("--baseline", type=Path, default=None)
    p_diff.add_argument("--dump", type=Path, default=None)
    p_diff.add_argument("--pack-name", default="000000_ingame_dump")
    p_diff.add_argument("--include-all-keys", action="store_true")

    # 3. todo
    p_todo = sub.add_parser("todo", help="增量比对已翻内容，生成 todo_translate.json")
    p_todo.add_argument("--locale", default=None)
    p_todo.add_argument("--todo-path", type=Path, default=None)
    p_todo.add_argument("--prune-orphans", action="store_true")

    # 4. translate
    p_tr = sub.add_parser("translate", help="批量调用 AI 接口翻译 todo_translate.json")
    p_tr.add_argument("--locale", default=None)
    p_tr.add_argument("--todo-path", type=Path, default=None)
    p_tr.add_argument("--api-base", default=None)
    p_tr.add_argument("--model", default=None)
    p_tr.add_argument("--batch-size", type=int, default=None)
    p_tr.add_argument("--only-new", action="store_true")
    p_tr.add_argument("--packs", nargs="+", default=None)
    p_tr.add_argument("--dry-run", action="store_true")

    # 5. lint
    p_lint = sub.add_parser("lint", help="质量检查（BOM/语法/占位符/标签/跨包冲突）")
    p_lint.add_argument("--locale", default=None)
    p_lint.add_argument("--strict", action="store_true")

    # 6. build
    p_build = sub.add_parser("build", help="合并全部语种词典并生成 lang/<locale>.json 与 COVERAGE.md")
    p_build.add_argument("--locale", default=None)
    p_build.add_argument(
        "--mode",
        choices=("normal", "bilingual-desc", "bilingual-name"),
        default="normal",
    )
    p_build.add_argument("--dist-dir", type=Path, default=None)
    p_build.add_argument("--deploy", action="store_true")
    p_build.add_argument("--deploy-dir", type=Path, default=None)

    # 7. status
    p_status = sub.add_parser("status", help="查看所有资产包的翻译进度统计")
    p_status.add_argument("--locale", default=None)

    # 8. release-notes
    p_rn = sub.add_parser("release-notes", help="自动对比上版快照生成更新概览，并可写入 PublishConfiguration.xml")
    p_rn.add_argument("--version", default=None)
    p_rn.add_argument("--apply-xml", action="store_true")
    p_rn.add_argument("--mark-released", action="store_true")

    args = parser.parse_args()

    if args.command == "extract":
        mod = importlib.import_module("scripts.01_extract_mods")
        mod.run_extract(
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
    elif args.command == "diff":
        mod = importlib.import_module("scripts.02_diff_dump")
        mod.run_diff_dump(
            config_path=args.config,
            baseline_path=args.baseline,
            dump_path=args.dump,
            pack_name=args.pack_name,
            include_all_keys=args.include_all_keys,
        )
    elif args.command == "todo":
        mod = importlib.import_module("scripts.03_sync_todo")
        mod.run_sync_todo(
            config_path=args.config,
            locale_override=args.locale,
            todo_path_override=args.todo_path,
            prune_orphans=args.prune_orphans,
        )
    elif args.command == "translate":
        mod = importlib.import_module("scripts.04_ai_translate")
        mod.run_ai_translate(
            config_path=args.config,
            locale_override=args.locale,
            todo_path_override=args.todo_path,
            api_base_override=args.api_base,
            model_override=args.model,
            batch_size_override=args.batch_size,
            only_new=args.only_new,
            only_packs=set(args.packs) if args.packs else None,
            dry_run=args.dry_run,
        )
    elif args.command == "lint":
        mod = importlib.import_module("scripts.05_lint")
        errors, _warnings = mod.run_lint(
            config_path=args.config,
            locale_override=args.locale,
            strict=args.strict,
        )
        if errors:
            sys.exit(1)
    elif args.command == "build":
        mod = importlib.import_module("scripts.06_build_pack")
        mod.run_build(
            config_path=args.config,
            locale_override=args.locale,
            mode=args.mode,
            dist_dir_override=args.dist_dir,
            deploy_dir_override=args.deploy_dir,
            deploy=args.deploy,
        )
    elif args.command == "status":
        cmd_status(args.config, args.locale)
    elif args.command == "release-notes":
        mod = importlib.import_module("scripts.07_release_notes")
        mod.run_release_notes(
            config_path=args.config,
            version_override=args.version,
            apply_xml=args.apply_xml,
            mark_released=args.mark_released,
        )


if __name__ == "__main__":
    main()
