#!/bin/sh
# 卸载 dsh-memory。记忆库文件不会被删除。
set -e
PKG=dsh-memory
PROFILE="$1"
if [ -z "$PROFILE" ]; then
  if [ -n "$DSH_PROFILE_DIR" ]; then PROFILE="$DSH_PROFILE_DIR"
  elif [ -n "$DSH_HOME" ] && [ -n "$DSH_PROFILE" ]; then PROFILE="$DSH_HOME/profiles/$DSH_PROFILE"
  else PROFILE="$HOME/.dsh/profiles/web"; fi
fi
[ -f "$PROFILE/package.json" ] || { echo "找不到 profile: $PROFILE"; exit 1; }

rm -rf "$PROFILE/node_modules/$PKG"
node - "$PROFILE/package.json" "$PKG" <<'JSEOF'
const fs = require('fs')
const [file, name] = process.argv.slice(2)
const p = JSON.parse(fs.readFileSync(file, 'utf8'))
if (p.dependencies) delete p.dependencies[name]
if (p.dsh && p.dsh.profile && Array.isArray(p.dsh.profile.bundles)) {
  p.dsh.profile.bundles = p.dsh.profile.bundles.filter((x) => x !== name)
}
fs.writeFileSync(file, JSON.stringify(p, null, 2) + '\n')
JSEOF
echo "✅ 已卸载。记忆库没动，想删手动删。"
