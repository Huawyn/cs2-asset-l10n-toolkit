"""Step 3: Incremental diff & TODO generator (multi-language aware).

Compares Localization/en-US/Asset/*.json against:
  - Localization/<locale>/Asset/*.json
  - work/snapshots/<locale>/*.json
and emits only untranslated ("new") or source-changed ("changed") entries into todo_translate.json.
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
    get_snapshot_path,
    list_source_entries,
    load_config,
    load_manifest,
    now_iso,
    read_json,
    save_manifest,
    setup_console_utf8,
    write_json,
)


def run_sync_todo(
    config_path: Optional[Path] = None,
    locale_override: Optional[str] = None,
    todo_path_override: Optional[Path] = None,
    prune_orphans: bool = False,
) -> Dict[str, Any]:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    manifest_path: Path = paths["manifest_path"]
    todo_path: Path = todo_path_override or paths["todo_path"]
    target_locale: str = locale_override or cfg.get("target_locale", "zh-HANS")
    default_locale: str = cfg.get("target_locale", "zh-HANS")

    manifest = load_manifest(manifest_path)
    mods_by_file = {
        meta.get("file"): meta
        for meta in manifest.get("mods", {}).values()
        if isinstance(meta, dict)
    }

    todo_packs: List[Dict[str, Any]] = []
    summary = {
        "packs_total": 0,
        "keys_total": 0,
        "translated_total": 0,
        "new_todo": 0,
        "changed_todo": 0,
        "orphans_found": 0,
        "orphans_pruned": 0,
    }

    for category, src_file in list_source_entries(cfg):
        summary["packs_total"] += 1
        filename = src_file.name
        target_cat_dir = get_locale_category_dir(cfg, target_locale, category)
        target_cat_dir.mkdir(parents=True, exist_ok=True)
        tr_path = target_cat_dir / filename
        snap_path = get_snapshot_path(cfg, target_locale, filename, category=category)

        en_data: Dict[str, str] = read_json(src_file)
        tr_data: Dict[str, str] = read_json(tr_path) if tr_path.exists() else {}
        snap_data: Dict[str, str] = read_json(snap_path) if snap_path.exists() else {}

        snap_dirty = False
        for k, en_val in en_data.items():
            tr_val = tr_data.get(k)
            if isinstance(tr_val, str) and tr_val.strip() and k not in snap_data:
                snap_data[k] = en_val
                snap_dirty = True

        orphans = [k for k in tr_data if k not in en_data]
        summary["orphans_found"] += len(orphans)
        if prune_orphans and orphans:
            for k in orphans:
                tr_data.pop(k, None)
                snap_data.pop(k, None)
            write_json(tr_path, tr_data, sort_keys=True)
            snap_dirty = True
            summary["orphans_pruned"] += len(orphans)

        if snap_dirty:
            write_json(snap_path, snap_data, sort_keys=True)

        items: List[Dict[str, str]] = []
        translated_in_pack = 0

        for k, en_val in sorted(en_data.items()):
            tr_val = tr_data.get(k)
            has_translation = isinstance(tr_val, str) and bool(tr_val.strip())

            if not has_translation:
                items.append({"key": k, "status": "new", "source": en_val})
                summary["new_todo"] += 1
            else:
                translated_in_pack += 1
                prev_en = snap_data.get(k)
                if prev_en is not None and prev_en != en_val:
                    items.append(
                        {
                            "key": k,
                            "status": "changed",
                            "source": en_val,
                            "previous_source": prev_en,
                            "previous_translation": tr_val,
                        }
                    )
                    summary["changed_todo"] += 1

        summary["keys_total"] += len(en_data)
        summary["translated_total"] += translated_in_pack

        meta = mods_by_file.get(filename)
        if meta is not None and target_locale == default_locale:
            meta["key_count"] = len(en_data)
            meta["translated_count"] = translated_in_pack

        if items:
            todo_packs.append(
                {
                    "category": category,
                    "file": filename,
                    "mod_name": (meta or {}).get("name", src_file.stem),
                    "mod_id": (meta or {}).get("mod_id", ""),
                    "count": len(items),
                    "items": items,
                }
            )

    save_manifest(manifest_path, manifest)

    todo_payload = {
        "generated_at": now_iso(),
        "target_locale": target_locale,
        "summary": summary,
        "packs": todo_packs,
    }
    write_json(todo_path, todo_payload, sort_keys=False)

    pct = (summary["translated_total"] / summary["keys_total"] * 100.0) if summary["keys_total"] else 100.0
    print(
        f"[{target_locale}] 增量对比完成（已翻译 {summary['translated_total']}/{summary['keys_total']} = {pct:.1f}%）：\n"
        f"  - 新增待翻: {summary['new_todo']} 条\n"
        f"  - 原文变动待复核: {summary['changed_todo']} 条\n"
        f"  - 上游已移除孤儿词条: {summary['orphans_found']} 条（已清理 {summary['orphans_pruned']} 条）\n"
        f"  - 待翻清单已写入: {todo_path}"
    )
    return todo_payload


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(description="增量比对已翻译词典，生成待翻译 TODO 清单")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument("--locale", default=None, help="目标语言代码（默认取 config.json，如 zh-HANS / zh-HANT / ja-JP）")
    parser.add_argument("--todo-path", type=Path, default=None, help="自定义输出 todo_translate.json 路径")
    parser.add_argument("--prune-orphans", action="store_true", help="清理上游已删除的孤儿词条")
    args = parser.parse_args()
    run_sync_todo(
        config_path=args.config,
        locale_override=args.locale,
        todo_path_override=args.todo_path,
        prune_orphans=args.prune_orphans,
    )


if __name__ == "__main__":
    main()
