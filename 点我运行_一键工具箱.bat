@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

:MENU
cls
echo ========================================================
echo      《都市：天际线 2》外文模组与资产汉化 一键工具箱
echo ========================================================
echo   当前目录: %CD%
echo.
echo   [1] 提取新下载的外文资产 + 生成待翻译清单 (extract Asset + todo)
echo   [2] 用 DeepSeek 自动批量翻译待翻词条 (translate)
echo   [3] 质检、合并打包 + 自动生成更新概览 (lint + build + notes)
echo   [4] 自动写入版本号与更新日志，并推送新版本上线 (PublishNewVersion)
echo   [5] 仅更新标题/简介/封面/外链，不升版本 (UpdateMetadata)
echo   [6] 查看当前所有分类翻译进度 (status)
echo   [7] 按模组编号提取指定功能模组或插件 (extract Mod/Plugin + todo)
echo   [0] 退出
echo ========================================================
set "choice="
set /p choice=请输入数字并按回车: 
set "choice=%choice: =%"

if "%choice%"=="1" goto STEP_EXTRACT
if "%choice%"=="2" goto STEP_TRANSLATE
if "%choice%"=="3" goto STEP_BUILD
if "%choice%"=="4" goto STEP_PUBLISH_NEW
if "%choice%"=="5" goto STEP_UPDATE_META
if "%choice%"=="6" goto STEP_STATUS
if "%choice%"=="7" goto STEP_EXTRACT_CODE
if "%choice%"=="0" exit /b 0
echo 输入无效，请重新选择。
pause
goto MENU

:STEP_EXTRACT
echo.
echo === [1/2] 正在扫描并提取新外文资产... ===
python cs2l10n.py extract --skip-existing-zh
echo.
echo === [2/2] 正在生成待翻译清单... ===
python cs2l10n.py todo
echo.
pause
goto MENU

:STEP_TRANSLATE
echo.
if "%OPENAI_API_KEY%"=="" (
    set /p OPENAI_API_KEY=请粘贴你的 DeepSeek API 密钥（sk-开头，按回车继续）: 
)
if "%OPENAI_API_KEY%"=="" (
    echo 未输入密钥，已取消。
    pause
    goto MENU
)
echo.
echo === 正在调用 DeepSeek 批量翻译（支持断点续翻）... ===
python cs2l10n.py translate --api-base https://api.deepseek.com/v1 --model deepseek-chat
echo.
echo === 翻译完成，自动刷新进度与质检 ===
python cs2l10n.py todo
python cs2l10n.py lint
echo.
pause
goto MENU

:STEP_BUILD
echo.
echo === [1/3] 正在执行翻译质量检查... ===
python cs2l10n.py lint
if errorlevel 1 (
    echo.
    echo [提示] 检测到质检错误，请先修复上面的 [ERR] 再打包！
    pause
    goto MENU
)
echo.
echo === [2/3] 正在合并词典并更新 mod\lang 与 COVERAGE.md... ===
python cs2l10n.py build --mode bilingual-desc --deploy
echo.
echo === [3/3] 正在自动对比上版快照，生成本次更新概览... ===
python cs2l10n.py release-notes
echo.
pause
goto MENU

:STEP_PUBLISH_NEW
echo.
echo === 预览将自动写入并发布的更新概览 ===
python cs2l10n.py release-notes
echo.
set "confirm="
set /p confirm=确认自动递增版本号、写入更新日志并立即发布到 Paradox Mods？(输入 y 确认，其他键取消): 
set "confirm=%confirm: =%"
if /i not "%confirm%"=="y" goto MENU
echo.
echo === [1/3] 自动更新 PublishConfiguration.xml 与 README.md... ===
python cs2l10n.py release-notes --apply-xml
if errorlevel 1 (
    echo [错误] 写入配置失败，已中止发布。
    pause
    goto MENU
)
echo.
echo === [2/3] 正在编译并推送新版本到 Paradox Mods... ===
dotnet publish mod\CS2AssetChineseLoc.csproj -p:PublishProfile=PublishNewVersion
if errorlevel 1 (
    echo [错误] Paradox Mods 上传未成功，请检查上方报错信息。
    pause
    goto MENU
)
echo.
echo === [3/3] 发布成功，记录本次版本为最新基准快照... ===
python cs2l10n.py release-notes --mark-released
echo.
echo [完成] 新版本已发布成功，本地测试目录已自动清理！别忘了在 GitHub Desktop 点推送。
pause
goto MENU

:STEP_UPDATE_META
echo.
echo === 正在同步最新标题/简介/封面/外链到 Paradox Mods... ===
dotnet publish mod\CS2AssetChineseLoc.csproj -p:PublishProfile=UpdateMetadata
echo.
pause
goto MENU

:STEP_STATUS
echo.
python cs2l10n.py status
echo.
pause
goto MENU

:STEP_EXTRACT_CODE
echo.
set "cat="
set /p cat=请输入分类（1=Mod 功能模组，2=Plugin 插件，直接回车默认 Mod）: 
set "cat=%cat: =%"
if "%cat%"=="2" (set "catname=Plugin") else (set "catname=Mod")
set "mid="
set /p mid=请输入模组数字编号（如 Info Loom 为 91433，多个用空格隔开）: 
if "%mid%"=="" (
    echo 未输入模组编号，已取消。
    pause
    goto MENU
)
echo.
echo === [1/2] 正在提取 %catname% 词条（编号: %mid%）... ===
python cs2l10n.py extract --category %catname% --mod-ids %mid%
echo.
echo === [2/2] 正在更新待翻译清单... ===
python cs2l10n.py todo
echo.
pause
goto MENU
