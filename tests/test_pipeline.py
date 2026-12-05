"""End-to-end tests for the CS2 Asset Localization Toolkit (multi-language Localization/<locale>/Asset layout)."""

from __future__ import annotations

import importlib
import io
import json
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.common import read_json, write_json

mod_extract = importlib.import_module("scripts.01_extract_mods")
mod_diff = importlib.import_module("scripts.02_diff_dump")
mod_todo = importlib.import_module("scripts.03_sync_todo")
mod_translate = importlib.import_module("scripts.04_ai_translate")
mod_lint = importlib.import_module("scripts.05_lint")
mod_build = importlib.import_module("scripts.06_build_pack")
mod_notes = importlib.import_module("scripts.07_release_notes")


def _encode_7bit_int(value: int) -> bytes:
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _encode_cs_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    return _encode_7bit_int(len(raw)) + raw


def _build_binary_loc(locale_id: str, entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    buf.write(struct.pack("<H", 1))
    buf.write(_encode_cs_string("English"))
    buf.write(_encode_cs_string(locale_id))
    buf.write(_encode_cs_string("English"))
    buf.write(struct.pack("<I", len(entries)))
    for k, v in entries.items():
        buf.write(_encode_cs_string(k))
        buf.write(_encode_cs_string(v))
    buf.write(struct.pack("<I", 0))
    return buf.getvalue()


class PipelineEndToEndTest(unittest.TestCase):
    def test_full_pipeline_extract_diff_todo_translate_lint_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mods_dir = root / "pdx_mods"
            mods_dir.mkdir()

            # 1) Mod with JSON locale + non-asset key that should be filtered out
            m1 = mods_dir / "81001_2"
            (m1 / "lang").mkdir(parents=True)
            write_json(m1 / "ModInfo.json", {"displayName": "UK Terraced Houses"})
            write_json(
                m1 / "lang" / "en-US.json",
                {
                    "Assets.NAME[UK_RowHouse_2x3]": "UK Brick Row House 2x3",
                    "Assets.DESCRIPTION[UK_RowHouse_2x3]": "Classic brick house.<br>Capacity: {0}",
                    "Options.OPTION[SomeCodeMod.Debug]": "Should be filtered out",
                },
            )

            # 2) Mod with .cok ZIP containing binary .loc + .Prefab
            m2 = mods_dir / "82002_1"
            m2.mkdir()
            cok_path = m2 / "JP_CornerStore.cok"
            with zipfile.ZipFile(cok_path, "w") as zf:
                zf.writestr(
                    "en-US.loc",
                    _build_binary_loc(
                        "en-US",
                        {
                            "Assets.NAME[JP_Konbini_2x2]": "Japanese Corner Store 2x2",
                            "Assets.DESCRIPTION[JP_Konbini_2x2]": "Open 24/7 convenience store.",
                        },
                    ),
                )
                zf.writestr(
                    "JP_VendingMachine.Prefab",
                    json.dumps({"name": "JP_VendingMachine"}),
                )

            # 3) Mod with CSV locale that already ships zh-HANS
            m3 = mods_dir / "83003_1"
            m3.mkdir()
            (m3 / "l10n.csv").write_text(
                "Key,en-US,zh-HANS\nAssets.NAME[CN_Arch],Chinese Arch,中式牌坊\n",
                encoding="utf-8",
            )

            cfg_path = root / "config.json"
            write_json(
                cfg_path,
                {
                    "cs2_appdata_dir": str(root),
                    "mods_subscribed_dir": str(mods_dir),
                    "localization_dir": "Localization",
                    "category_dir": "Asset",
                    "snapshots_dir": "work/snapshots",
                    "manifest_path": "manifest.json",
                    "glossary_path": "glossary.json",
                    "todo_path": "work/todo_translate.json",
                    "baseline_en_path": "work/vanilla_en.json",
                    "dump_en_path": "work/all_en.json",
                    "release_notes_path": "work/RELEASE_NOTES.md",
                    "target_locale": "zh-HANS",
                    "source_locales": ["en-US", "en"],
                    "asset_key_prefixes": ["Assets.NAME[", "Assets.DESCRIPTION["],
                    "skip_mod_ids": [],
                    "ai": {"batch_size": 10},
                },
            )
            write_json(root / "glossary.json", {"terms": {"Row House": "联排住宅"}, "style_rules": []})

            # Step 1: Extract (skip mod that already has zh-HANS)
            ext_stats = mod_extract.run_extract(config_path=cfg_path, skip_existing_zh=True)
            self.assertEqual(ext_stats["extracted"], 2)
            self.assertEqual(ext_stats["skipped_has_zh"], 1)
            self.assertEqual(ext_stats["total_keys"], 5)
            self.assertTrue((root / "Localization" / "en-US" / "Asset" / "081001_UK_Terraced_Houses.json").exists())

            # Step 2: Diff in-game dump
            write_json(root / "work" / "vanilla_en.json", {"Assets.NAME[Vanilla_Tree]": "Oak Tree"})
            write_json(
                root / "work" / "all_en.json",
                {
                    "Assets.NAME[Vanilla_Tree]": "Oak Tree",
                    "Assets.NAME[JP_VendingMachine]": "Japanese Vending Machine",
                    "Assets.NAME[Secret_Prop_01]": "Hidden Alley Sign",
                },
            )
            diff_stats = mod_diff.run_diff_dump(config_path=cfg_path)
            self.assertEqual(diff_stats["enriched_existing_keys"], 1)
            self.assertEqual(diff_stats["uncategorized_new_keys"], 1)

            # Step 3: Sync TODO
            todo = mod_todo.run_sync_todo(config_path=cfg_path)
            self.assertEqual(todo["summary"]["new_todo"], 6)
            self.assertEqual(todo["summary"]["changed_todo"], 0)

            # Step 4: Translate using deterministic mock translator
            mock_zh = {
                "Assets.NAME[UK_RowHouse_2x3]": "[英式] 砖砌联排住宅 2x3",
                "Assets.DESCRIPTION[UK_RowHouse_2x3]": "经典砖砌住宅。<br>容量：{0}",
                "Assets.NAME[JP_Konbini_2x2]": "[日式] 街角便利店 2x2",
                "Assets.DESCRIPTION[JP_Konbini_2x2]": "24小时营业便利店。",
                "Assets.NAME[JP_VendingMachine]": "[日式] 自动贩卖机",
                "Assets.NAME[Secret_Prop_01]": "小巷指示牌",
            }

            def fake_llm(_sys: str, _usr: str) -> dict[str, str]:
                return mock_zh

            tr_stats = mod_translate.run_ai_translate(config_path=cfg_path, translator_fn=fake_llm)
            self.assertEqual(tr_stats["accepted"], 6)
            self.assertEqual(tr_stats["rejected"], 0)

            # Re-run TODO: 0 remaining
            todo2 = mod_todo.run_sync_todo(config_path=cfg_path)
            self.assertEqual(todo2["summary"]["new_todo"], 0)
            self.assertEqual(todo2["summary"]["translated_total"], 6)

            # Step 5: Lint
            errors, warnings = mod_lint.run_lint(config_path=cfg_path)
            self.assertEqual(errors, [])
            self.assertEqual(warnings, [])

            # Step 6: Build (bilingual-desc mode + deploy)
            deploy_target = root / "CS2_Local_Mod"
            build_info = mod_build.run_build(
                config_path=cfg_path,
                mode="bilingual-desc",
                deploy_dir_override=deploy_target,
            )
            self.assertEqual(build_info["entry_count"], 6)
            built = read_json(Path(build_info["output_file"]))
            self.assertIn("[原名: UK Brick Row House 2x3]", built["Assets.DESCRIPTION[UK_RowHouse_2x3]"])
            self.assertTrue((deploy_target / "lang" / "zh-HANS.json").exists())
            self.assertTrue(Path(build_info["coverage_file"]).exists())

    def test_lint_catches_placeholder_mismatch_and_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            write_json(
                cfg_path,
                {
                    "localization_dir": "Localization",
                    "category_dir": "Asset",
                    "target_locale": "zh-HANS",
                },
            )

            write_json(root / "Localization" / "en-US" / "Asset" / "001001_A.json", {"Assets.NAME[X]": "Test {0}"})
            write_json(root / "Localization" / "zh-HANS" / "Asset" / "001001_A.json", {"Assets.NAME[X]": "测试 丢了占位符"})

            write_json(root / "Localization" / "en-US" / "Asset" / "001002_B.json", {"Assets.NAME[X]": "Test {0}"})
            write_json(root / "Localization" / "zh-HANS" / "Asset" / "001002_B.json", {"Assets.NAME[X]": "测试 {0}"})

            errors, _warnings = mod_lint.run_lint(config_path=cfg_path)
            self.assertTrue(any("占位符不匹配" in e for e in errors))
            self.assertTrue(any("跨包冲突" in e for e in errors))

    def test_release_notes_diff_apply_and_mark(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            write_json(
                cfg_path,
                {
                    "localization_dir": "Localization",
                    "category_dir": "Asset",
                    "manifest_path": "manifest.json",
                    "release_notes_path": "work/RELEASE_NOTES.md",
                    "target_locale": "zh-HANS",
                },
            )
            xml_path = root / "mod" / "Properties" / "PublishConfiguration.xml"
            xml_path.parent.mkdir(parents=True, exist_ok=True)
            xml_path.write_text(
                '<Publish>\n  <ModVersion Value="1.0.0" />\n  <ChangeLog>\n- init\n  </ChangeLog>\n</Publish>\n',
                encoding="utf-8",
            )
            write_json(root / "Localization" / "en-US" / "Asset" / "001001_A.json", {"Assets.NAME[A]": "A"})
            write_json(root / "Localization" / "zh-HANS" / "Asset" / "001001_A.json", {"Assets.NAME[A]": "甲"})

            # Mark 1.0.0 as baseline
            mod_notes.run_release_notes(config_path=cfg_path, mark_released=True)

            # Add second pack
            write_json(root / "Localization" / "en-US" / "Asset" / "001002_B.json", {"Assets.NAME[B]": "B"})
            write_json(root / "Localization" / "zh-HANS" / "Asset" / "001002_B.json", {"Assets.NAME[B]": "乙"})

            res = mod_notes.run_release_notes(config_path=cfg_path, apply_xml=True)
            self.assertEqual(res["next_version"], "1.0.1")
            self.assertEqual(res["added_count"], 1)
            self.assertEqual(res["net_entry_delta"], 1)
            xml_text = xml_path.read_text(encoding="utf-8")
            self.assertIn('<ModVersion Value="1.0.1" />', xml_text)
            self.assertIn("新增 1 个资产包", xml_text)

    def test_multi_category_asset_and_mod_build_and_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            write_json(
                cfg_path,
                {
                    "localization_dir": "Localization",
                    "category_dir": "Asset",
                    "categories": ["Asset", "Mod"],
                    "snapshots_dir": "work/snapshots",
                    "manifest_path": "manifest.json",
                    "todo_path": "work/todo_translate.json",
                    "release_notes_path": "work/RELEASE_NOTES.md",
                    "local_mod_output_dir": "mod",
                    "target_locale": "zh-HANS",
                    "mod_section_max_width": 24.0,
                    "mod_section_abbreviations": {
                        "Extra Assets Importer": "EAI",
                    },
                },
            )
            write_json(
                root / "Localization" / "en-US" / "Asset" / "001001_House.json",
                {"Assets.NAME[HouseA]": "House A", "Assets.DESCRIPTION[HouseA]": "Nice house"},
            )
            write_json(
                root / "Localization" / "zh-HANS" / "Asset" / "001001_House.json",
                {"Assets.NAME[HouseA]": "住宅A", "Assets.DESCRIPTION[HouseA]": "漂亮的住宅"},
            )
            write_json(
                root / "Localization" / "en-US" / "Mod" / "091433_InfoLoom.json",
                {
                    "Options.SECTION[InfoLoom.Mod]": "Info Loom",
                    "Options.SECTION[EAI.Mod]": "Extra Assets Importer",
                    "Options.SECTION[PO2.Mod]": "Procedural Objects 2",
                    "Options.OPTION[InfoLoom.Hide]": "Hide Section",
                },
            )
            write_json(
                root / "Localization" / "zh-HANS" / "Mod" / "091433_InfoLoom.json",
                {
                    "Options.SECTION[InfoLoom.Mod]": "信息织机",
                    "Options.SECTION[EAI.Mod]": "额外资产导入器",
                    "Options.SECTION[PO2.Mod]": "程序化物件2",
                    "Options.OPTION[InfoLoom.Hide]": "隐藏分区",
                },
            )

            todo = mod_todo.run_sync_todo(config_path=cfg_path)
            self.assertEqual(todo["summary"]["packs_total"], 2)
            self.assertEqual(todo["summary"]["new_todo"], 0)

            errors, warnings = mod_lint.run_lint(config_path=cfg_path)
            self.assertEqual(errors, [])
            self.assertEqual(warnings, [])

            built = mod_build.run_build(config_path=cfg_path, mode="bilingual-desc")
            self.assertEqual(built["pack_count"], 2)
            self.assertEqual(built["entry_count"], 6)
            merged = read_json(Path(built["output_file"]))
            # Asset description gets [原名: ...], Mod options stay clean, Mod SECTION gets 中文｜英文/缩写
            self.assertIn("[原名: House A]", merged["Assets.DESCRIPTION[HouseA]"])
            self.assertEqual(merged["Options.OPTION[InfoLoom.Hide]"], "隐藏分区")
            self.assertEqual(merged["Options.SECTION[InfoLoom.Mod]"], "信息织机｜Info Loom")
            self.assertEqual(merged["Options.SECTION[EAI.Mod]"], "额外资产导入器｜EAI")
            self.assertEqual(merged["Options.SECTION[PO2.Mod]"], "程序化物件2｜Procedural")

            built_normal = mod_build.run_build(config_path=cfg_path, mode="normal")
            merged_normal = read_json(Path(built_normal["output_file"]))
            self.assertEqual(merged_normal["Options.SECTION[InfoLoom.Mod]"], "信息织机")


if __name__ == "__main__":
    unittest.main()
