"""Step 5: Automated multi-language translation quality linter (CI-ready).

Checks every target locale under Localization/<locale>/Asset/*.json against
Localization/en-US/Asset/*.json:
  1. UTF-8 without BOM & valid JSON dictionary
  2. No empty/whitespace-only translations
  3. Exact placeholder parity ({0}, {VALUE}, %s, etc.)
  4. Exact rich-text tag parity (<br>, <b>, etc.)
  5. Cross-pack duplicate Key conflict detection within each locale
  6. Warnings for untranslated entries and orphan keys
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
    get_locale_category_dir,
    has_utf8_bom,
    list_source_entries,
    list_target_locales,
    load_config,
    read_json,
    setup_console_utf8,
)

LATIN_LETTERS_RE = re.compile(r"[A-Za-z]{4,}")


def run_lint(
    config_path: Optional[Path] = None,
    locale_override: Optional[str] = None,
    strict: bool = False,
) -> Tuple[List[str], List[str]]:
    cfg = load_config(config_path)
    src_entries = list_source_entries(cfg)
    locales = [locale_override] if locale_override else list_target_locales(cfg)
    if not locales:
        locales = [cfg.get("target_locale", "zh-HANS")]

    keep_original_keys = set(cfg.get("lint_keep_original_keys") or [])
    errors: List[str] = []
    warnings: List[str] = []

    en_cache: Dict[Tuple[str, str], Dict[str, str]] = {}
    for cat, sf in src_entries:
        try:
            en_cache[(cat, sf.name)] = read_json(sf)
        except Exception as exc:
            errors.append(f"[en-US/{cat}/{sf.name}] 无法解析: {exc}")

    for locale in locales:
        seen_keys: Dict[str, Tuple[str, str]] = {}

        for cat, sf in src_entries:
            fname = sf.name
            en_data = en_cache.get((cat, fname))
            if en_data is None:
                continue

            target_dir = get_locale_category_dir(cfg, locale, cat)
            tr_path = target_dir / fname
            rel_id = f"{cat}/{fname}"
            label = f"{locale}/{rel_id}"

            if not tr_path.exists():
                warnings.append(f"[{label}] 缺少译文文件")
                continue

            if has_utf8_bom(tr_path):
                errors.append(f"[{label}] 包含 UTF-8 BOM，请保存为无 BOM 格式")

            try:
                tr_data = read_json(tr_path)
            except Exception as exc:
                errors.append(f"[{label}] JSON 语法错误: {exc}")
                continue

            if not isinstance(tr_data, dict):
                errors.append(f"[{label}] 根节点必须是对象字典")
                continue

            for k, tr_val in tr_data.items():
                if not isinstance(k, str) or not isinstance(tr_val, str):
                    errors.append(f"[{label}] 非法键值对类型: {k!r}")
                    continue

                if not tr_val.strip():
                    errors.append(f"[{label}] 译文为空字符串: {k}")
                    continue

                if k not in en_data:
                    warnings.append(f"[{label}] 孤儿词条（en-US 中已不存在）: {k}")
                    continue

                en_val = en_data[k]
                en_ph = extract_placeholders(en_val)
                tr_ph = extract_placeholders(tr_val)
                if en_ph != tr_ph:
                    errors.append(f"[{label}] 占位符不匹配 {k}: 原文={en_ph}, 译文={tr_ph}")

                en_tags = extract_tags(en_val)
                tr_tags = extract_tags(tr_val)
                if en_tags != tr_tags:
                    errors.append(f"[{label}] 富文本标签不匹配 {k}: 原文={en_tags}, 译文={tr_tags}")

                if tr_val.strip() == en_val.strip() and LATIN_LETTERS_RE.search(en_val) and k not in keep_original_keys:
                    warnings.append(f"[{label}] 疑似未翻译（与英文原文完全一致）: {k} = {tr_val!r}")

                prev = seen_keys.get(k)
                if prev is not None and prev[1] != tr_val:
                    errors.append(
                        f"[{locale} 跨包冲突] Key={k} 在 {prev[0]} ({prev[1]!r}) 与 {rel_id} ({tr_val!r}) 中译文不一致"
                    )
                else:
                    seen_keys[k] = (rel_id, tr_val)

        print(f"[{locale}] 质检扫描: {len(src_entries)} 个词典包，{len(seen_keys)} 条唯一已翻词条。")

    print(
        f"质检汇总: 错误 (Errors)={len(errors)}，警告 (Warnings)={len(warnings)}"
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
    parser = argparse.ArgumentParser(description="检查所有语种与资产包的翻译质量及跨包冲突（支持 CI）")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument("--locale", default=None, help="仅检查指定语种（默认检查 Localization/ 下所有目标语种）")
    parser.add_argument("--strict", action="store_true", help="将 Warning 也视为失败")
    args = parser.parse_args()
    errors, _warnings = run_lint(
        config_path=args.config,
        locale_override=args.locale,
        strict=args.strict,
    )
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
