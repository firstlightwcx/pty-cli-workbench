#!/bin/bash
# 打包三个平台的离线/半离线一键安装包：
#   1. 风洞三叶-macOS-AppleSilicon-arm64.zip（新款 M 系列 Mac）
#   2. 风洞三叶-macOS-Intel-x86_64.zip（老款 Intel Mac）
#   3. 风洞三叶-Windows-x64.zip（Windows 10/11 x64，基于 ConPTY）
# 用法：scripts/build_packages.sh [输出目录] [离线wheels目录]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$ROOT/dist}"
WHEELS_SRC="${2:-}"
APP_NAME="风洞三叶"

rm -rf "$OUT"
mkdir -p "$OUT"

# 1) 准备纯源码拷贝（与 Git 跟踪文件一致，排除运行时与测试产物）
SRC_STAGE="$OUT/_src"
mkdir -p "$SRC_STAGE"
rsync -a \
  --exclude='.git/' \
  --exclude='.venv/' \
  --exclude='.run/' \
  --exclude='.bak/' \
  --exclude='dist/' \
  --exclude='__pycache__/' \
  --exclude='*.pyc' \
  --exclude='.DS_Store' \
  --exclude='data/' \
  --exclude='config.json' \
  "$ROOT/" "$SRC_STAGE/"

# 2) 收集纯 Python 跨平台 wheels（pyte + wcwidth，适用于 arm64 / x86_64 / Windows）
WHEELS_PURE="$OUT/_wheels_pure"
mkdir -p "$WHEELS_PURE"
if [ -n "$WHEELS_SRC" ] && [ -d "$WHEELS_SRC" ]; then
  for w in "$WHEELS_SRC"/*-none-any.whl; do
    [ -f "$w" ] && cp "$w" "$WHEELS_PURE/"
  done
fi

build_mac_pkg() {
  local ARCH="$1"
  local LABEL="$2"
  local ARCH_ZH="$3"
  local PKG_NAME="${APP_NAME}-macOS-${LABEL}"
  local DIR="$OUT/$PKG_NAME"
  mkdir -p "$DIR/claude-workbench" "$DIR/wheels"
  rsync -a "$SRC_STAGE/" "$DIR/claude-workbench/"
  cp "$WHEELS_PURE"/*.whl "$DIR/wheels/" 2>/dev/null || true

  echo "== 编译 macOS ($ARCH) 原生应用: ${APP_NAME}.app =="
  CWB_ARCH="$ARCH" CWB_PORTABLE=1 bash "$ROOT/native/build.sh" "$DIR/${APP_NAME}.app" "local.claude-workbench"
  file "$DIR/${APP_NAME}.app/Contents/MacOS/ClaudeWorkbench"

  cat > "$DIR/安装.command" <<EOF
#!/bin/bash
# ${APP_NAME} 安装脚本（${ARCH_ZH}）：双击运行，或在终端里执行 bash 安装.command
set -e
HERE="\$(cd "\$(dirname "\$0")" && pwd)"
DEST="\$HOME/claude-workbench"
APP="\$HOME/Applications/${APP_NAME}.app"
say() { printf '%s\n' "\$*"; }
fail() { say ""; say "安装没有完成：\$*"; say "按回车键关闭"; read -r _; exit 1; }

say "== ${APP_NAME} 安装（${ARCH_ZH}） =="
CUR_ARCH="\$(uname -m)"
if [ "\$CUR_ARCH" != "${ARCH}" ]; then
  fail "这台 Mac 的芯片架构是 \$CUR_ARCH，当前安装包适用于 ${ARCH_ZH}（${ARCH}），请下载对应架构的安装包。"
fi
v=\$(sw_vers -productVersion); [ "\${v%%.*}" -ge 13 ] || fail "需要 macOS 13 或更新，这台是 \$v。"

PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 "\$(command -v python3 2>/dev/null)" /usr/bin/python3; do
  if [ -n "\$c" ] && [ -x "\$c" ] && "\$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then PY="\$c"; break; fi
done
[ -n "\$PY" ] || fail "没找到 Python 3.9 或更新的版本。"
say "Python：\$PY（\$("\$PY" --version 2>&1)）"

CL=\$(/bin/zsh -lc 'command -v claude' 2>/dev/null || true)
if [ -n "\$CL" ]; then say "Claude Code CLI：\$CL"; else say "提醒：没找到 claude 命令。工作台要用它，请先安装并登录官方 Claude Code CLI。"; fi

osascript -e 'tell application id "local.claude-workbench" to quit' >/dev/null 2>&1 || true
BK=""
if [ -d "\$DEST" ]; then
  for pid in \$(lsof -ti tcp:"\${CWB_PORT:-47821}" -sTCP:LISTEN 2>/dev/null); do
    ps -p "\$pid" -o command= 2>/dev/null | grep -qF "\$DEST/server.py" && kill -TERM "\$pid" 2>/dev/null || true
  done
  pid=\$(head -1 "\$DEST/.run/ptyd-\${CWB_PORT:-47821}.lock" 2>/dev/null || true)
  if [ -n "\$pid" ] && ps -p "\$pid" -o command= 2>/dev/null | grep -qF "\$DEST/ptyd.py"; then sleep 0.5; kill -TERM "\$pid" 2>/dev/null || true; fi
  BK="\$DEST.bak-\$(date +%Y%m%d-%H%M%S)"
  mv "\$DEST" "\$BK"
  say "旧版本已备份到：\$BK"
fi

say "复制程序到 \$DEST …"
mkdir -p "\$DEST"
rsync -a "\$HERE/claude-workbench/" "\$DEST/"
if [ -n "\$BK" ] && [ -f "\$BK/config.json" ]; then cp -p "\$BK/config.json" "\$DEST/config.json"; say "沿用旧版本的设置（config.json）"; fi
if [ -n "\$BK" ] && [ -d "\$BK/data" ]; then rsync -a "\$BK/data/" "\$DEST/data/"; say "沿用旧版本的对话与额度数据（data/）"; fi

say "建立运行环境 …"
"\$PY" -m venv "\$DEST/.venv" || fail "建立 Python 运行环境失败。"
"\$DEST/.venv/bin/python" -m pip install -q --disable-pip-version-check --no-index --find-links "\$HERE/wheels" pyte 2>/dev/null \\
  || "\$DEST/.venv/bin/python" -m pip install -q --disable-pip-version-check pyte \\
  || fail "安装依赖 pyte 失败。"
"\$DEST/.venv/bin/python" -c 'import pyte' || fail "依赖没装好。"

say "安装 App 到 \$APP …"
mkdir -p "\$HOME/Applications"
if [ -d "\$APP" ]; then rm -rf "\$APP"; fi
ditto "\$HERE/${APP_NAME}.app" "\$APP"
xattr -dr com.apple.quarantine "\$APP" "\$DEST" 2>/dev/null || true

if [ -d "\$DEST/skills/claude-workbench-ui" ]; then
  mkdir -p "\$HOME/.claude/skills"
  rsync -a "\$DEST/skills/claude-workbench-ui/" "\$HOME/.claude/skills/claude-workbench-ui/"
fi

say ""
say "安装完成，正在打开 ${APP_NAME}。以后从“应用程序”里的 ${APP_NAME} 打开即可。"
open "\$APP"
sleep 1
EOF
  chmod +x "$DIR/安装.command"

  cat > "$DIR/安装说明.txt" <<EOF
${APP_NAME} 安装说明（${ARCH_ZH} · ${ARCH}）

核心特色
- 通过真实伪终端（PTY）原样运行官方交互式 Claude Code CLI（兼容官方 Codex / Antigravity CLI），不调 SDK、不改模型请求头，远离风控与封号风险。
- 仅几 MB 超轻量原生 macOS 应用，内含离线依赖。

环境要求
- ${ARCH_ZH}（${ARCH}），macOS 13 或更新
- 已安装 Python 3.9 或更新
- 已安装并登录官方 Claude Code CLI（终端里能运行 claude）；可选安装 codex / agy

安装步骤
1. 解压本安装包到任意目录。
2. 双击“安装.command”。
   如果 macOS 提示“无法打开，因为无法验证开发者”：
   - 右键点“安装.command” → 打开 → 打开；
   - 或在终端执行（把路径换成实际解压位置）：
     xattr -dr com.apple.quarantine ~/Downloads/${PKG_NAME}
     bash ~/Downloads/${PKG_NAME}/安装.command
3. 安装完成后会自动打开“${APP_NAME}”。以后在“访达 → 前往 → 个人 → 应用程序”里打开，可拖到程序坞常驻。

说明
- 程序装在 ~/claude-workbench，App 装在 ~/Applications/${APP_NAME}.app。
- 所有请求走本机官方 CLI 自己的登录与配置，工作台不带任何令牌、不改请求头。
- 安装后可在“设置 → 关于 → 请求头自检”一键验证 claude-cli/<版本> (external, cli) 与 x-app: cli。
- 再次运行安装脚本即可升级，旧版本会自动备份为 ~/claude-workbench.bak-日期。
EOF

  (cd "$OUT" && ditto -c -k --sequesterRsrc --keepParent "$PKG_NAME" "${PKG_NAME}.zip")
  echo "已生成：$OUT/${PKG_NAME}.zip ($(du -sh "$OUT/${PKG_NAME}.zip" | awk '{print $1}'))"
}

build_win_pkg() {
  local PKG_NAME="${APP_NAME}-Windows-x64"
  local DIR="$OUT/$PKG_NAME"
  mkdir -p "$DIR/claude-workbench" "$DIR/wheels"
  rsync -a "$SRC_STAGE/" "$DIR/claude-workbench/"
  cp "$WHEELS_PURE"/*.whl "$DIR/wheels/" 2>/dev/null || true

  # Windows 一键安装脚本（UTF-8 CRLF）
  python3 - "$DIR/安装.bat" <<'PY'
import sys
bat = r'''@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

echo == 风洞三叶 安装（Windows x64 · 原生 ConPTY） ==
set "HERE=%~dp0"
if "%HERE:~-1%"=="\" set "HERE=%HERE:~0,-1%"
set "DEST=%USERPROFILE%\claude-workbench"

set "PY="
where py >nul 2>&1 && (
    py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1 && set "PY=py -3"
)
if "%PY%"=="" (
    where python >nul 2>&1 && (
        python -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1 && set "PY=python"
    )
)
if "%PY%"=="" (
    echo 错误：未找到 Python 3.9 及以上版本，请先从 https://www.python.org/downloads/ 安装 Python（勾选 Add python.exe to PATH）。
    pause
    exit /b 1
)
for /f "delims=" %%V in ('%PY% --version 2^>^&1') do echo Python：%%V

where claude >nul 2>&1
if errorlevel 1 (
    echo 提醒：未在 PATH 中找到 claude 命令，请先安装并登录官方 Claude Code CLI。
) else (
    echo 已检测到官方 Claude Code CLI。
)

if exist "%DEST%" (
    if exist "%DEST%\stop.bat" call "%DEST%\stop.bat" >nul 2>&1
    for /f %%T in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set "TS=%%T"
    set "BK=%DEST%.bak-!TS!"
    move "%DEST%" "!BK!" >nul
    echo 旧版本已备份到：!BK!
)

echo 复制程序到 %DEST% ...
xcopy "%HERE%\claude-workbench" "%DEST%\" /E /I /Y /Q >nul
if defined BK (
    if exist "!BK!\config.json" copy /Y "!BK!\config.json" "%DEST%\config.json" >nul
    if exist "!BK!\data" xcopy "!BK!\data" "%DEST%\data\" /E /I /Y /Q >nul
)

echo 建立 Python 虚拟环境 ...
%PY% -m venv "%DEST%\.venv"
if errorlevel 1 (
    echo 建立虚拟环境失败。
    pause
    exit /b 1
)

echo 安装依赖（pyte + pywinpty，用于 Windows 原生 ConPTY）...
"%DEST%\.venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check --no-index --find-links "%HERE%\wheels" pyte >nul 2>&1
"%DEST%\.venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r "%DEST%\requirements.txt"
if errorlevel 1 (
    echo 安装依赖失败，请检查网络连接（需要安装 pywinpty）。
    pause
    exit /b 1
)

if exist "%DEST%\skills\claude-workbench-ui" (
    if not exist "%USERPROFILE%\.claude\skills" mkdir "%USERPROFILE%\.claude\skills"
    xcopy "%DEST%\skills\claude-workbench-ui" "%USERPROFILE%\.claude\skills\claude-workbench-ui\" /E /I /Y /Q >nul
)

echo 创建桌面快捷方式 ...
powershell -NoProfile -Command "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\风洞三叶.lnk'); $s.TargetPath = $env:DEST + '\start.bat'; $s.WorkingDirectory = $env:DEST; $s.WindowStyle = 7; if (Test-Path ($env:DEST + '\native\AppIcon.ico')) { $s.IconLocation = $env:DEST + '\native\AppIcon.ico' }; $s.Save()" >nul 2>&1

echo.
echo 安装完成！正在启动风洞三叶（以后双击桌面“风洞三叶”快捷方式即可）。
start "" /min cmd /c "%DEST%\start.bat"
timeout /t 2 >nul
'''
with open(sys.argv[1], 'w', encoding='utf-8', newline='\r\n') as f:
    f.write(bat)
PY

  python3 - "$DIR/安装说明.txt" <<'PY'
import sys
txt = '''风洞三叶 安装说明（Windows 10 / 11 x64）

核心特色
- 通过 Windows 原生 ConPTY（pywinpty）原样运行官方交互式 Claude Code CLI（兼容官方 Codex / Antigravity CLI），不调 SDK、不改模型请求头，远离风控与封号风险。
- 无需 Electron，启动即用系统自带 Microsoft Edge / Chrome 独立应用窗口呈现。

环境要求
- Windows 10 (1903+) 或 Windows 11（x64）
- 已安装 Python 3.9 及以上（安装时请勾选 Add python.exe to PATH）
- 已安装并登录官方 Claude Code CLI（命令行里能运行 claude）；可选安装 codex / agy

安装步骤
1. 解压本压缩包到任意目录。
2. 双击运行“安装.bat”。
   - 会自动将程序安装到 %USERPROFILE%\\claude-workbench
   - 创建隔离的 .venv 虚拟环境并安装 pyte 与 pywinpty（首次需联网安装 pywinpty）
   - 在桌面生成“风洞三叶”快捷方式（带三色风轮图标）并自动启动
3. 以后双击桌面“风洞三叶”快捷方式即可打开；如需完全停止后台服务，运行 %USERPROFILE%\\claude-workbench\\stop.bat。

说明
- 所有模型请求均由本机官方 CLI 直接发出，不改请求头、不带任何第三方令牌。
- 启动后可在“设置 → 关于 → 请求头自检”一键实测验证 claude-cli/<版本> (external, cli) 与 x-app: cli。
- 再次运行“安装.bat”即可无缝升级，旧版本与配置自动保留/备份。
'''
with open(sys.argv[1], 'w', encoding='utf-8', newline='\r\n') as f:
    f.write(txt)
PY

  (cd "$OUT" && zip -qr "${PKG_NAME}.zip" "$PKG_NAME")
  echo "已生成：$OUT/${PKG_NAME}.zip ($(du -sh "$OUT/${PKG_NAME}.zip" | awk '{print $1}'))"
}

build_mac_pkg "arm64" "AppleSilicon-arm64" "新款 Apple 芯片 Mac（M 系列）"
build_mac_pkg "x86_64" "Intel-x86_64" "老款 Intel 芯片 Mac"
build_win_pkg

rm -rf "$SRC_STAGE" "$WHEELS_PURE"
(cd "$OUT" && shasum -a 256 *.zip > SHA256SUMS.txt)
echo ""
echo "=== 全部三个安装包构建完成 ==="
ls -lh "$OUT"/*.zip "$OUT/SHA256SUMS.txt"
cat "$OUT/SHA256SUMS.txt"
