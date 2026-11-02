#!/bin/sh
# dsh-memory 安装脚本（幂等：重复跑不会重复加 bundles 条目）
# 用法： sh install.sh [profile 目录]
set -e

PKG=dsh-memory
VER=$(node -p "require('./package.json').version")
HERE=$(cd "$(dirname "$0")" && pwd)

PROFILE="$1"
if [ -z "$PROFILE" ]; then
  if [ -n "$DSH_PROFILE_DIR" ]; then
    PROFILE="$DSH_PROFILE_DIR"
  elif [ -n "$DSH_HOME" ] && [ -n "$DSH_PROFILE" ]; then
    PROFILE="$DSH_HOME/profiles/$DSH_PROFILE"
  else
    # 桌面版叫 desktop、手机版叫 web —— 别写死，自己找。
    HOME_PROFILES="${DSH_HOME:-$HOME/.dsh}/profiles"
    CANDIDATES=$(ls -d "$HOME_PROFILES"/*/ 2>/dev/null | sed 's:/*$::')
    N=$(printf '%s\n' "$CANDIDATES" | grep -c . 2>/dev/null || echo 0)
    if [ "$N" = "1" ]; then
      PROFILE="$CANDIDATES"
    elif [ "$N" -gt 1 ] 2>/dev/null; then
      echo "❌ 找到多个 dsh profile，请指定一个："
      for c in $CANDIDATES; do echo "   sh install.sh $c"; done
      exit 1
    else
      PROFILE="$HOME_PROFILES/web"
    fi
  fi
fi

if [ ! -f "$PROFILE/package.json" ]; then
  echo "❌ 找不到 dsh profile：$PROFILE"
  echo "   用法： sh install.sh /path/to/.dsh/profiles/web"
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "❌ 需要 python3（插件后端用标准库，不需要 Flask）"
  echo "   Ubuntu/Debian: sudo apt install python3"
  echo "   macOS:         brew install python3"
  exit 1
fi

echo "→ profile: $PROFILE"
echo "→ 版本:    $VER"

# 1) 把 tarball 放进 profile（从解压目录跑的话，现场重新打一个）
TGZ="$PROFILE/$PKG-$VER.tgz"
if [ -f "$HERE/$PKG-$VER.tgz" ]; then
  cp "$HERE/$PKG-$VER.tgz" "$TGZ"
else
  tar czf "$TGZ" -C "$HERE" index.js package.json cordis.patch.yml memory.py START-HERE.txt README.md INSTALL.md GUIDE.md install.sh uninstall.sh tools/eval.py tools/backfill.py tools/selftest.py
fi

# 2) 解到 node_modules
rm -rf "$PROFILE/node_modules/$PKG"
mkdir -p "$PROFILE/node_modules/$PKG"
tar xzf "$TGZ" -C "$PROFILE/node_modules/$PKG"

# 3) 改 profile 的 package.json：加依赖 + 加 bundles 条目
node - "$PROFILE/package.json" "$PKG" "$VER" <<'JSEOF'
const fs = require('fs')
const [file, name, ver] = process.argv.slice(2)
const p = JSON.parse(fs.readFileSync(file, 'utf8'))
p.dependencies = p.dependencies || {}
p.dependencies[name] = 'file:./' + name + '-' + ver + '.tgz'
p.dsh = p.dsh || {}
p.dsh.profile = p.dsh.profile || {}
p.dsh.profile.bundles = p.dsh.profile.bundles || []
if (!p.dsh.profile.bundles.includes(name)) p.dsh.profile.bundles.push(name)
fs.writeFileSync(file, JSON.stringify(p, null, 2) + '\n')
JSEOF

# 4) 自检：CLI 能不能跑
TMPDB=$(mktemp -u 2>/dev/null || echo /tmp/dsh-memory-selftest.json)
if echo '{}' | DSH_MEMORY_DB="$TMPDB" python3 "$PROFILE/node_modules/$PKG/memory.py" stats >/dev/null 2>&1; then
  echo "✅ CLI 自检通过"
else
  echo "⚠️  CLI 自检失败，装是装上了，但跑起来会报错"
fi

# 5) 跑一遍回归用例（临时目录里跑，不碰真库）
echo ""
echo "→ 回归用例（15 个，临时库）："
if python3 "$PROFILE/node_modules/$PKG/tools/selftest.py" >/tmp/dsh-memory-selftest.log 2>&1; then
  tail -1 /tmp/dsh-memory-selftest.log
  echo "✅ 全部通过"
else
  echo "⚠️  有用例没过，详情：/tmp/dsh-memory-selftest.log"
  tail -20 /tmp/dsh-memory-selftest.log
fi

echo "✅ 已安装 $PKG $VER"
echo ""
echo "下一步：重启 DSH，然后看这段输出里有没有 memory_recall 等工具。"
echo "自检文件： ~/.dsh/memory/plugin-loaded-memory.txt（Android 上是 /sdcard/.dsh-phone/plugin-loaded-memory.txt）"
