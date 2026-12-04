"""Step 2: Diff an in-game exported locale dump (e.g. I18n EveryWhere Export) against vanilla baseline.

Workflow:
  1. Export vanilla_en.json with only base game + official DLC/Region Packs enabled.
  2. Export all_en.json with target third-party asset mods enabled.
  3. Run this script to compute (all_en - vanilla_en), filter to asset keys,
     enrich existing packs' English text where needed, and capture any keys
     not statically found by 01_extract_mods.py into a dedicated pack.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.common import (
    filter_asset_entries,
    list_pack_dirs,
    load_config,
    load_manifest,
    now_iso,
    read_json,
    save_manifest,
    setup_console_utf8,
    write_json,
)


def _load_locale_dict(path: Path) -> Dict[str, str]:
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"JSON 根节点必须是对象字典: {path}")
    source = data["entries"] if isinstance(data.get("entries"), dict) else data
    return {
        k: v
        for k, v in source.items()
        if isinstance(k, str) and isinstance(v, str)
    }


def run_diff_dump(
    config_path: Optional[Path] = None,
    baseline_path: Optional[Path] = None,
    dump_path: Optional[Path] = None,
    pack_name: str = "00000_ingame_dump",
    include_all_keys: bool = False,
) -> Dict[str, int]:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    baseline_file = baseline_path or paths["baseline_en_path"]
    dump_file = dump_path or paths["dump_en_path"]
    packs_dir: Path = paths["packs_dir"]
    manifest_path: Path = paths["manifest_path"]
    target_locale: str = cfg.get("target_locale", "zh-HANS")
    asset_prefixes: List[str] = cfg.get("asset_key_prefixes", ["Assets.NAME[", "Assets.DESCRIPTION["])

    if not baseline_file.exists():
        raise FileNotFoundError(f"未找到原版基准字典: {baseline_file}")
    if not dump_file.exists():
        raise FileNotFoundError(f"未找到游戏内导出全量字典: {dump_file}")

    vanilla = _load_locale_dict(baseline_file)
    all_en = _load_locale_dict(dump_file)

    # Keys newly introduced by third-party mods
    raw_diff = {k: v for k, v in all_en.items() if k not in vanilla}
    asset_diff = filter_asset_entries(raw_diff, asset_prefixes, include_all=include_all_keys)

    # Check which keys are already owned by existing packs (excluding target dump pack)
    key_to_pack: Dict[str, Path] = {}
    for pdir in list_pack_dirs(packs_dir):
        if pdir.name == pack_name:
            continue
        en_data = read_json(pdir / "en-US.json")
        for k in en_data:
            key_to_pack[k] = pdir

    enriched_existing = 0
    uncategorized: Dict[str, str] = {}
    pack_updates: Dict[Path, Dict[str, str]] = {}

    for key, val in asset_diff.items():
        if key in key_to_pack:
            owner_dir = key_to_pack[key]
            if owner_dir not in pack_updates:
                pack_updates[owner_dir] = read_json(owner_dir / "en-US.json")
            # If static extraction only got fallback prefab internal name, upgrade with real runtime English text
            if pack_updates[owner_dir].get(key) != val:
                pack_updates[owner_dir][key] = val
                enriched_existing += 1
        else:
            uncategorized[key] = val

    for owner_dir, updated_en in pack_updates.items():
        write_json(owner_dir / "en-US.json", updated_en, sort_keys=True)

    # Merge into the dump pack (preserving previously captured dump keys)
    dump_pack_dir = packs_dir / pack_name
    en_path = dump_pack_dir / "en-US.json"
    zh_path = dump_pack_dir / f"{target_locale}.json"
    existing_dump_en = read_json(en_path) if en_path.exists() else {}
    merged_dump_en = dict(existing_dump_en)
    merged_dump_en.update(uncategorized)

    if merged_dump_en:
        write_json(en_path, merged_dump_en, sort_keys=True)
        if not zh_path.exists():
            write_json(zh_path, {}, sort_keys=True)

        zh_data = read_json(zh_path)
        translated_count = sum(
            1 for k in merged_dump_en if isinstance(zh_data.get(k), str) and zh_data[k].strip()
        )
        manifest = load_manifest(manifest_path)
        manifest["mods"][pack_name] = {
            "mod_id": pack_name,
            "name": "In-Game Exported Assets (Diff)",
            "version": "runtime",
            "pack_dir": pack_name,
            "sources": ["ingame_dump"],
            "upstream_has_zh": False,
            "key_count": len(merged_dump_en),
            "translated_count": translated_count,
            "last_extracted": now_iso(),
        }
        save_manifest(manifest_path, manifest)

    stats = {
        "total_diff_keys": len(raw_diff),
        "asset_diff_keys": len(asset_diff),
        "enriched_existing_keys": enriched_existing,
        "uncategorized_new_keys": len(uncategorized),
        "dump_pack_total_keys": len(merged_dump_en),
    }
    print(
        f"差集比对完成：\n"
        f"  - 全量新增 Key: {stats['total_diff_keys']}\n"
        f"  - 过滤后资产 Key: {stats['asset_diff_keys']}\n"
        f"  - 补全/修正已有资产包原文: {stats['enriched_existing_keys']} 条\n"
        f"  - 归入 {pack_name} 的未归类资产 Key: {stats['uncategorized_new_keys']} 条（累计 {stats['dump_pack_total_keys']} 条）"
    )
    return stats


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(description="对比游戏内导出全量字典与原版基准字典，提取遗漏资产 Key")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument("--baseline", type=Path, default=None, help="原版基准 vanilla_en.json 路径")
    parser.add_argument("--dump", type=Path, default=None, help="加载资产后导出的 all_en.json 路径")
    parser.add_argument("--pack-name", default="00000_ingame_dump", help="未归类 Key 存放的包目录名")
    parser.add_argument("--include-all-keys", action="store_true", help="不过滤命名空间，保留全部差集 Key")
    args = parser.parse_args()
    run_diff_dump(
        config_path=args.config,
        baseline_path=args.baseline,
        dump_path=args.dump,
        pack_name=args.pack_name,
        include_all_keys=args.include_all_keys,
    )


if __name__ == "__main__":
    main()
