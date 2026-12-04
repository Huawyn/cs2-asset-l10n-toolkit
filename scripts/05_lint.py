"""Step 5: Automated translation quality linter (CI-ready).

Checks:
  1. UTF-8 without BOM & valid JSON dictionary
  2. No empty/whitespace-only translations
  3. Exact placeholder parity ({0}, {VALUE}, %s, etc.)
  4. Exact rich-text tag parity (<br>, <b>, etc.)
  5. Cross-pack duplicate Key conflict detection (same Key with conflicting Chinese values)
  6. Warnings for untranslated (identical to English) entries and orphan keys
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.common import (
    extract_placeholders,
    extract_tags,
    has_utf8_bom,
    list_pack_dirs,
    load_config,
    read_json,
    setup_console_utf8,
)

LATIN_LETTERS_RE = re.compile(r"[A-Za-z]{4,}")


def run_lint(
    config_path: Optional[Path] = None,
    strict: bool = False,
) -> Tuple[List[str], List[str]]:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    packs_dir: Path = paths["packs_dir"]
    target_locale: str = cfg.get("target_locale", "zh-HANS")

    errors: List[str] = []
    warnings: List[str] = []

    # key -> (pack_name, translation)
    seen_keys: Dict[str, Tuple[str, str]] = {}
    pack_dirs = list_pack_dirs(packs_dir)

    for pack_dir in pack_dirs:
        en_path = pack_dir / "en-US.json"
        zh_path = pack_dir / f"{target_locale}.json"
        pack_label = pack_dir.name

        try:
            en_data = read_json(en_path)
        except Exception as exc:
            errors.append(f"[{pack_label}] en-US.json 无法解析: {exc}")
            continue

        if not zh_path.exists():
            warnings.append(f"[{pack_label}] 缺少 {target_locale}.json")
            continue

        if has_utf8_bom(zh_path):
            errors.append(f"[{pack_label}] {target_locale}.json 包含 UTF-8 BOM，请保存为无 BOM 格式")

        try:
            zh_data = read_json(zh_path)
        except Exception as exc:
            errors.append(f"[{pack_label}] {target_locale}.json JSON 语法错误: {exc}")
            continue

        if not isinstance(zh_data, dict):
            errors.append(f"[{pack_label}] {target_locale}.json 根节点必须是对象字典")
            continue

        for k, zh_val in zh_data.items():
            if not isinstance(k, str) or not isinstance(zh_val, str):
                errors.append(f"[{pack_label}] 非法键值对类型: {k!r}")
                continue

            if not zh_val.strip():
                errors.append(f"[{pack_label}] 译文为空字符串: {k}")
                continue

            if k not in en_data:
                warnings.append(f"[{pack_label}] 孤儿词条（en-US.json 中已不存在）: {k}")
                continue

            en_val = en_data[k]
            en_ph = extract_placeholders(en_val)
            zh_ph = extract_placeholders(zh_val)
            if en_ph != zh_ph:
                errors.append(
                    f"[{pack_label}] 占位符不匹配 {k}: 原文={en_ph}, 译文={zh_ph}"
                )

            en_tags = extract_tags(en_val)
            zh_tags = extract_tags(zh_val)
            if en_tags != zh_tags:
                errors.append(
                    f"[{pack_label}] 富文本标签不匹配 {k}: 原文={en_tags}, 译文={zh_tags}"
                )

            if zh_val.strip() == en_val.strip() and LATIN_LETTERS_RE.search(en_val):
                warnings.append(f"[{pack_label}] 疑似未翻译（与英文原文完全一致）: {k} = {zh_val!r}")

            prev = seen_keys.get(k)
            if prev is not None and prev[1] != zh_val:
                errors.append(
                    f"[跨包冲突] Key={k} 在 {prev[0]} ({prev[1]!r}) 与 {pack_label} ({zh_val!r}) 中译文不一致"
                )
            else:
                seen_keys[k] = (pack_label, zh_val)

    print(
        f"质检完成: 共检查 {len(pack_dirs)} 个资产包，{len(seen_keys)} 条唯一已翻词条。\n"
        f"  - 错误 (Errors): {len(errors)}\n"
        f"  - 警告 (Warnings): {len(warnings)}"
    )
    if errors:
        print("\n=== 错误列表 ===")
        for msg in errors:
            print(f"  [ERR]  {msg}")
    if warnings:
        print("\n=== 警告列表 ===")
        for msg in warnings[:50]:
            print(f"  [WARN] {msg}")
        if len(warnings) > 50:
            print(f"  ... 还有 {len(warnings) - 50} 条警告已省略")

    if strict and warnings:
        errors.extend(warnings)
    return errors, warnings


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(description="检查所有资产包翻译质量与跨包冲突（支持 CI）")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument("--strict", action="store_true", help="将 Warning 也视为失败（返回非 0 退出码）")
    args = parser.parse_args()
    errors, _warnings = run_lint(config_path=args.config, strict=args.strict)
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
