"""Step 4: Batch AI translator using any OpenAI-compatible Chat Completions API.

Reads work/todo_translate.json (automatically picking up its target_locale) and writes
translated JSONs directly into Localization/<locale>/Asset/<filename>.json and
work/snapshots/<locale>/<filename>.json after every batch.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.common import (
    extract_placeholders,
    extract_tags,
    get_locale_category_dir,
    get_snapshot_path,
    load_config,
    read_json,
    setup_console_utf8,
    write_json,
)

CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def build_system_prompt(glossary: Dict[str, Any], target_locale: str, category: str = "Asset") -> str:
    terms = glossary.get("terms", {})
    rules = glossary.get("style_rules", [])

    terms_lines = "\n".join(f"- {en} -> {zh}" for en, zh in terms.items())
    rules_lines = "\n".join(f"{i + 1}. {rule}" for i, rule in enumerate(rules))

    if category == "Asset":
        role_desc = f"任务：将用户提供的资产模组本地化条目翻译为地道、简洁的目标语言（目标语言代码：{target_locale}）。"
        extra_rule = "3. 同一资产包内的系列建筑/道具命名风格必须保持统一。"
    else:
        role_desc = f"任务：将用户提供的功能模组/插件（{category}）界面 UI、设置项及说明文本翻译为地道、简洁、准确的目标语言（目标语言代码：{target_locale}）。"
        extra_rule = "3. 按钮、标签页、开关名称要简短直观，设置说明要忠实准确，保留快捷键说明与术语一致性。"

    return (
        f"你是《都市：天际线 2》（Cities: Skylines II）资深本地化译者。\n"
        f"{role_desc}\n\n"
        f"【硬性要求】\n"
        f"1. 必须仅输出合法的 JSON 对象，Key 必须与输入完全一致，严禁增删或改动任何 Key。\n"
        f"2. 严禁修改、删除或翻译花括号占位符（如 {{0}}、{{VALUE}}）及富文本标签（如 <br>、<b>）。\n"
        f"{extra_rule}\n"
        f"{rules_lines}\n\n"
        f"【术语表】\n{terms_lines}\n"
    )


def build_user_prompt(mod_name: str, batch_items: List[Dict[str, str]]) -> str:
    payload = {}
    hints = {}
    for item in batch_items:
        key = item["key"]
        payload[key] = item["source"]
        if item.get("status") == "changed" and item.get("previous_translation"):
            hints[key] = {
                "old_source": item.get("previous_source", ""),
                "old_translation": item.get("previous_translation", ""),
            }

    parts = [
        f"当前资产包名称：{mod_name}",
        "请翻译以下 JSON 对象的 Value（保留所有 Key 原样不变）：",
        json.dumps(payload, ensure_ascii=False, indent=2),
    ]
    if hints:
        parts.append(
            "以下条目的英文原文发生过修改，供参考的历史译文如下（请按新原文更新）：\n"
            + json.dumps(hints, ensure_ascii=False, indent=2)
        )
    return "\n\n".join(parts)


def call_openai_compatible_api(
    api_base: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.2,
    timeout_seconds: int = 120,
    max_retries: int = 3,
) -> Dict[str, str]:
    endpoint = api_base.rstrip("/") + "/chat/completions"
    body = {
        "model": model,
        "temperature": temperature,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")

    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(
            endpoint,
            data=encoded,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Authorization": f"Bearer {api_key}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
            content = resp_data["choices"][0]["message"]["content"].strip()
            cleaned = CODE_FENCE_RE.sub("", content).strip()
            parsed = json.loads(cleaned)
            if not isinstance(parsed, dict):
                raise ValueError("模型返回的 JSON 根节点不是对象")
            return {
                str(k): str(v)
                for k, v in parsed.items()
                if isinstance(k, str) and isinstance(v, str)
            }
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ValueError, KeyError) as exc:
            last_err = exc
            if attempt < max_retries:
                wait = 2 ** attempt
                print(f"  [重试 {attempt}/{max_retries}] API 调用失败 ({exc})，{wait}s 后重试...")
                time.sleep(wait)
            else:
                break
    raise RuntimeError(f"API 翻译失败（已重试 {max_retries} 次）: {last_err}")


def validate_translated_pair(source: str, translated: str) -> Optional[str]:
    if not translated.strip():
        return "译文为空"
    if extract_placeholders(source) != extract_placeholders(translated):
        return f"占位符不匹配: 原文={extract_placeholders(source)}, 译文={extract_placeholders(translated)}"
    if extract_tags(source) != extract_tags(translated):
        return f"标签不匹配: 原文={extract_tags(source)}, 译文={extract_tags(translated)}"
    return None


def run_ai_translate(
    config_path: Optional[Path] = None,
    locale_override: Optional[str] = None,
    todo_path_override: Optional[Path] = None,
    api_base_override: Optional[str] = None,
    model_override: Optional[str] = None,
    batch_size_override: Optional[int] = None,
    only_new: bool = False,
    only_packs: Optional[Set[str]] = None,
    dry_run: bool = False,
    translator_fn: Optional[Callable[[str, str], Dict[str, str]]] = None,
) -> Dict[str, int]:
    cfg = load_config(config_path)
    paths = cfg["_paths"]
    todo_path: Path = todo_path_override or paths["todo_path"]
    glossary_path: Path = paths["glossary_path"]

    ai_cfg = cfg.get("ai", {})
    api_base = api_base_override or ai_cfg.get("api_base", "https://api.openai.com/v1")
    api_key_env = ai_cfg.get("api_key_env", "OPENAI_API_KEY")
    model = model_override or ai_cfg.get("model", "gpt-4o-mini")
    batch_size = batch_size_override or int(ai_cfg.get("batch_size", 30))
    temperature = float(ai_cfg.get("temperature", 0.2))
    timeout_seconds = int(ai_cfg.get("timeout_seconds", 120))

    if not todo_path.exists():
        raise FileNotFoundError(f"未找到待翻译清单 {todo_path}，请先运行 todo 步骤。")

    todo_data = read_json(todo_path)
    target_locale: str = locale_override or todo_data.get("target_locale") or cfg.get("target_locale", "zh-HANS")
    default_cat: str = cfg["_paths"]["category_dir"]

    glossary = read_json(glossary_path) if glossary_path.exists() else {}
    prompt_cache: Dict[str, str] = {}

    api_key = os.environ.get(api_key_env, "")
    if not dry_run and translator_fn is None and not api_key:
        raise EnvironmentError(
            f"未检测到环境变量 {api_key_env}。\n"
            f"请先设置密钥（CMD: set {api_key_env}=你的密钥；PowerShell: $env:{api_key_env}=\"你的密钥\"）。"
        )

    stats = {"batches": 0, "accepted": 0, "rejected": 0, "skipped_packs": 0}

    for pack_entry in todo_data.get("packs", []):
        category = pack_entry.get("category") or default_cat
        filename = pack_entry.get("file") or f"{pack_entry.get('pack_dir', '')}.json"
        stem = Path(filename).stem
        if only_packs and filename not in only_packs and stem not in only_packs and f"{category}/{filename}" not in only_packs:
            stats["skipped_packs"] += 1
            continue

        mod_name = pack_entry.get("mod_name", stem)
        items = pack_entry.get("items", [])
        if only_new:
            items = [it for it in items if it.get("status") == "new"]
        if not items:
            continue

        if category not in prompt_cache:
            prompt_cache[category] = build_system_prompt(glossary, target_locale, category=category)
        system_prompt = prompt_cache[category]

        target_cat_dir = get_locale_category_dir(cfg, target_locale, category)
        tr_path = target_cat_dir / filename
        snap_path = get_snapshot_path(cfg, target_locale, filename, category=category)

        tr_data: Dict[str, str] = read_json(tr_path) if tr_path.exists() else {}
        snap_data: Dict[str, str] = read_json(snap_path) if snap_path.exists() else {}

        print(f"\n[{target_locale}/{category}] 处理词典: {filename} ({mod_name}) — 待翻 {len(items)} 条")

        for start in range(0, len(items), batch_size):
            batch = items[start : start + batch_size]
            stats["batches"] += 1
            user_prompt = build_user_prompt(mod_name, batch)

            if dry_run:
                print(
                    f"  [Dry-Run 批次 {stats['batches']}] {len(batch)} 条 "
                    f"(示例 Key: {batch[0]['key']})"
                )
                continue

            if translator_fn is not None:
                translated_map = translator_fn(system_prompt, user_prompt)
            else:
                translated_map = call_openai_compatible_api(
                    api_base=api_base,
                    api_key=api_key,
                    model=model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    timeout_seconds=timeout_seconds,
                )

            batch_accepted = 0
            batch_rejected = 0
            for item in batch:
                k = item["key"]
                src = item["source"]
                if k not in translated_map:
                    print(f"  [警告] 缺失译文 Key: {k}")
                    batch_rejected += 1
                    continue
                val = translated_map[k].strip()
                err = validate_translated_pair(src, val)
                if err:
                    print(f"  [拒绝] {k}: {err}")
                    batch_rejected += 1
                    continue
                tr_data[k] = val
                snap_data[k] = src
                batch_accepted += 1

            write_json(tr_path, tr_data, sort_keys=True)
            write_json(snap_path, snap_data, sort_keys=True)
            stats["accepted"] += batch_accepted
            stats["rejected"] += batch_rejected
            print(
                f"  [批次 {stats['batches']}] 写入 {batch_accepted} 条，校验拒绝 {batch_rejected} 条"
            )

    print(
        f"\nAI 翻译结束: 共处理 {stats['batches']} 个批次，"
        f"成功写入 {stats['accepted']} 条，校验拒绝 {stats['rejected']} 条。"
    )
    return stats


def main() -> None:
    setup_console_utf8()
    parser = argparse.ArgumentParser(description="批量调用 OpenAI 兼容 API 翻译 todo_translate.json")
    parser.add_argument("--config", type=Path, default=None, help="自定义 config.json 路径")
    parser.add_argument("--locale", default=None, help="覆盖目标语言代码")
    parser.add_argument("--todo-path", type=Path, default=None, help="自定义 todo_translate.json 路径")
    parser.add_argument("--api-base", default=None, help="覆盖 API Base URL")
    parser.add_argument("--model", default=None, help="覆盖模型名称")
    parser.add_argument("--batch-size", type=int, default=None, help="每批翻译条数")
    parser.add_argument("--only-new", action="store_true", help="只翻新增条目")
    parser.add_argument("--packs", nargs="+", default=None, help="仅翻译指定文件名或前缀")
    parser.add_argument("--dry-run", action="store_true", help="仅预览批次，不发送请求")
    args = parser.parse_args()
    run_ai_translate(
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


if __name__ == "__main__":
    main()
