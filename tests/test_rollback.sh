#!/usr/bin/env bash
# 回退预检回归：坏候选 + 伪健康 curl 不得通过；好候选通过且事件数不变。
set -u
ROOT=/home/sadism/Documents/Codex/karen
B="$ROOT/bin/karen-resident"
H="$(mktemp -d)"
export KAREN_RESIDENT_HOME="$H"
fail=0
ok() { echo "PASS  $1"; }
bad() { echo "FAIL  $1"; fail=1; }

mkdir -p "$H/run" "$H/logs"
PYTHONPATH="$ROOT/src" python3 - "$H" <<'PY'
import sys
from karen.runtime import Runtime
rt = Runtime(sys.argv[1], offline=True)
rt.store.append("notice", "test", "self_report", {"kind": "seed"}, episode="test")
rt.close()
PY
c1=$(python3 -c "import sqlite3;print(sqlite3.connect('$H/karen.db').execute('select count(*) from events').fetchone()[0])")

# 伪健康 curl：任何端口都返回 0，验证预检不再依赖端口探测
mkdir -p "$H/fakebin"
printf '#!/bin/sh\nexit 0\n' > "$H/fakebin/curl"
chmod +x "$H/fakebin/curl"
export PATH="$H/fakebin:$PATH"

mkdir -p "$H/releases/broken/src"
out="$("$B" rollback broken 2>&1)"; rc=$?
if [[ $rc -ne 0 && ! -e "$H/current" ]] && grep -q "预检失败" <<<"$out"; then
  ok "坏候选被拒，未切换 current（exit=$rc）"
else
  bad "坏候选误通过：rc=$rc current=$(readlink "$H/current" 2>/dev/null)"; echo "$out"
fi

out="$("$B" rollback ../escape 2>&1)"; rc=$?
if [[ $rc -ne 0 && ! -e "$H/current" ]]; then ok "路径穿越被拒"; else bad "路径穿越未拒绝 rc=$rc"; fi

NAME="$("$B" snapshot | sed 's/^快照：//; s/（.*//')"
out="$("$B" rollback "$(basename "$NAME")" 2>&1)"; rc=$?
c2=$(python3 -c "import sqlite3;print(sqlite3.connect('$H/karen.db').execute('select count(*) from events').fetchone()[0])")
if [[ $rc -eq 0 && -e "$H/current" && "$c1" = "$c2" ]]; then
  ok "好候选通过（events $c1→$c2，current 指向快照）"
else
  bad "好候选失败 rc=$rc current=$(readlink "$H/current" 2>/dev/null)"; echo "$out"
fi
rm -rf "$H"
exit $fail
