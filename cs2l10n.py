"""Unified CLI entrypoint for the Cities: Skylines II Asset Localization Toolkit.

Examples:
  python cs2l10n.py extract
  python cs2l10n.py diff --baseline work/vanilla_en.json --dump work/all_en.json
  python cs2l10n.py todo
  python cs2l10n.py translate --dry-run
  python cs2l10n.py lint
  python cs2l10n.py build --mode bilingual-desc
  python cs2l10n.py status
"""

from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path

from scripts.common import list_pack_dirs, load_config, load_manifest, read_json, setup_console_utf8


def cmd_status(config_path: Path | None) -> None:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    packs_dir: Path = paths["packs_dir"]
    manifest = load_manifest(paths["manifest_path"])
    target_locale: str = cfg.get("target_locale", "zh-HANS")
    mods_by_pack = {
        meta.get("pack_dir"): meta
        for meta in manifest.get("mods", {}).values()
        if isinstance(meta, dict)
    }

    pack_dirs = list_pack_dirs(packs_dir)
    if not pack_dirs:
        print("当前还没有任何已提取的资产包。请先运行: python cs2l10n.py extract")
        return

    total_en = 0
    total_zh = 0
    print(f"{'资产包目录':<38} {'版本':<8} {'已翻/总计':<12} {'进度':>7}")
    print("-" * 70)
    for pdir in pack_dirs:
        en_data = read_json(pdir / "en-US.json")
        zh_path = pdir / f"{target_locale}.json"
        zh_data = read_json(zh_path) if zh_path.exists() else {}
        n_en = len(en_data)
        n_zh = sum(1 for k in en_data if isinstance(zh_data.get(k), str) and zh_data[k].strip())
        total_en += n_en
        total_zh += n_zh
        ver = (mods_by_pack.get(pdir.name) or {}).get("version", "-")
        pct = (n_zh / n_en * 100.0) if n_en else 100.0
        print(f"{pdir.name:<38} v{str(ver):<7} {f'{n_zh}/{n_en}':<12} {pct:6.1f}%")

    print("-" * 70)
    overall = (total_zh / total_en * 100.0) if total_en else 100.0
    print(f"{'总计 (' + str(len(pack_dirs)) + ' 个资产包)':<47} {f'{total_zh}/{total_en}':<12} {overall:6.1f}%")


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(
        prog="cs2l10n",
        description="《都市：天际线 2》外文资产模组汉化自动化工具集",
    )
    parser.add_argument("--config", type=Path, default=None, help="全局自定义 config.json 路径")
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. extract
    p_ext = sub.add_parser("extract", help="扫描 mods_subscribed 提取各外文资产词条")
    p_ext.add_argument("--mods-dir", type=Path, default=None)
    p_ext.add_argument("--include-all-keys", action="store_true")
    p_ext.add_argument("--skip-existing-zh", action="store_true")
    p_ext.add_argument("--mod-ids", nargs="+", default=None)

    # 2. diff
    p_diff = sub.add_parser("diff", help="对比游戏内导出全量字典与原版基准字典")
    p_diff.add_argument("--baseline", type=Path, default=None)
    p_diff.add_argument("--dump", type=Path, default=None)
    p_diff.add_argument("--pack-name", default="00000_ingame_dump")
    p_diff.add_argument("--include-all-keys", action="store_true")

    # 3. todo
    p_todo = sub.add_parser("todo", help="增量比对已翻内容，生成 todo_translate.json")
    p_todo.add_argument("--todo-path", type=Path, default=None)
    p_todo.add_argument("--prune-orphans", action="store_true")

    # 4. translate
    p_tr = sub.add_parser("translate", help="批量调用 AI 接口翻译 todo_translate.json")
    p_tr.add_argument("--todo-path", type=Path, default=None)
    p_tr.add_argument("--api-base", default=None)
    p_tr.add_argument("--model", default=None)
    p_tr.add_argument("--batch-size", type=int, default=None)
    p_tr.add_argument("--only-new", action="store_true")
    p_tr.add_argument("--packs", nargs="+", default=None)
    p_tr.add_argument("--dry-run", action="store_true")

    # 5. lint
    p_lint = sub.add_parser("lint", help="质量检查（BOM/语法/占位符/标签/跨包冲突）")
    p_lint.add_argument("--strict", action="store_true")

    # 6. build
    p_build = sub.add_parser("build", help="合并词典并生成 dist/lang/zh-HANS.json 与 COVERAGE.md")
    p_build.add_argument(
        "--mode",
        choices=("normal", "bilingual-desc", "bilingual-name"),
        default="normal",
    )
    p_build.add_argument("--dist-dir", type=Path, default=None)
    p_build.add_argument("--deploy", action="store_true")
    p_build.add_argument("--deploy-dir", type=Path, default=None)

    # 7. status
    sub.add_parser("status", help="查看当前所有资产包的翻译进度统计")

    args = parser.parse_args()

    if args.command == "extract":
        mod = importlib.import_module("scripts.01_extract_mods")
        mod.run_extract(
            config_path=args.config,
            mods_dir_override=args.mods_dir,
            include_all_keys=args.include_all_keys,
            skip_existing_zh=args.skip_existing_zh,
            only_mod_ids=set(args.mod_ids) if args.mod_ids else None,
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
            todo_path_override=args.todo_path,
            prune_orphans=args.prune_orphans,
        )
    elif args.command == "translate":
        mod = importlib.import_module("scripts.04_ai_translate")
        mod.run_ai_translate(
            config_path=args.config,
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
        errors, _warnings = mod.run_lint(config_path=args.config, strict=args.strict)
        if errors:
            sys.exit(1)
    elif args.command == "build":
        mod = importlib.import_module("scripts.06_build_pack")
        mod.run_build(
            config_path=args.config,
            mode=args.mode,
            dist_dir_override=args.dist_dir,
            deploy_dir_override=args.deploy_dir,
            deploy=args.deploy,
        )
    elif args.command == "status":
        cmd_status(args.config)


if __name__ == "__main__":
    main()
