# 维护者工具使用指南（Python 自动化流水线）

本仓库内置一套零第三方依赖（Python 3.9+ 标准库）的自动化维护脚本，日常新增资产更新流程如下：

## 日常更新 6 步流程

```bat
cd C:\Users\hhhhu\.gemini\antigravity\scratch\cs2-asset-l10n-toolkit

:: 1. 扫描本地已下载模组，提取新外文资产词条
python cs2l10n.py extract --skip-existing-zh

:: 2. 增量比对，生成只包含新增/变动词条的待翻清单（扩展其他语种时加 --locale zh-HANT）
python cs2l10n.py todo --locale zh-HANS

:: 3. 用 DeepSeek 批量翻译（需先设置密钥）
set OPENAI_API_KEY=你的密钥
python cs2l10n.py translate --api-base https://api.deepseek.com/v1 --model deepseek-chat

:: 4. 质量检查（BOM/JSON/占位符/标签/跨包冲突）
python cs2l10n.py lint

:: 5. 合并全部语种词典并同步更新 mod/lang/<locale>.json 与根目录 COVERAGE.md
python cs2l10n.py build --mode bilingual-desc --deploy

:: 6. 修改 mod/Properties/PublishConfiguration.xml 中的版本号与更新日志后推送新版本
dotnet publish mod\CS2AssetChineseLoc.csproj -p:PublishProfile=PublishNewVersion
```

## 仅更新 Paradox Mods 标题、简介或外链（不发新版本）

修改 `mod/Properties/PublishConfiguration.xml` 后直接执行：

```bat
dotnet publish mod\CS2AssetChineseLoc.csproj -p:PublishProfile=UpdateMetadata
```

## 其他常用命令

* 查看所有资产包翻译进度：`python cs2l10n.py status`
* 运行自动化单元测试：`python -m unittest discover -s tests -v`
* 合并游戏内导出差集：`python cs2l10n.py diff --baseline work\vanilla_en.json --dump work\all_en.json`
