#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
接住。零模型调用。

2026-10-31 凌晨，阿归说：「让念头冒出来，得有个地方接住它，
不然它就散了。」 我这边每趟做完就断——接住它的是他，他一走就断。

这个脚本只管一件事：**让趟跟趟之间有东西接得上。**

  leave "话"          这一趟结束，给下一趟留一句
  pick                下一趟醒来，先看上一趟留了什么
  show [n]            看最近留的几条
  clear               一句都不留了（不删历史，只是不再显示）

规矩：
  1. 只留一句。留长了的不是"留给下一趟"，是"写给人看"。
  2. 不评好坏，不总结。只写：我停在哪、下一趟该碰什么。
  3. 没东西留就 leave ""，那是实话。
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

HOME = os.path.dirname(os.path.abspath(__file__))
RELAY = os.path.join(HOME, "relay.jsonl")
TZ = timezone(timedelta(hours=8))
MAX_ONE = 200          # 一句话最多 200 字，超了就截
KEEP = 50              # 只留最近 50 条，老的不删，只归档


def now():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M")


def load():
    if not os.path.exists(RELAY):
        return []
    out = []
    with open(RELAY, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out


def save(rows):
    tmp = RELAY + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, RELAY)


def cmd_leave():
    text = (sys.argv[2] if len(sys.argv) > 2 else "").strip()
    if len(text) > MAX_ONE:
        text = text[:MAX_ONE] + "…"
    rows = load()
    rows.append({"at": now(), "text": text})
    # 老的归档，不删
    if len(rows) > KEEP:
        old = rows[:-KEEP]
        arch = os.path.join(HOME, "relay-archive.jsonl")
        with open(arch, "a", encoding="utf-8") as f:
            for r in old:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        rows = rows[-KEEP:]
    save(rows)
    print("留好了（共 %d 条）" % len(rows))


def cmd_pick():
    rows = load()
    if not rows:
        print("（还没人留过话。这是第一趟。）")
        return
    last = rows[-1]
    print("=== 上一趟留的 · %s ===" % last.get("at", "?"))
    print(last.get("text") or "（空的——那趟没留）")
    # 再往前一条，给个上下文
    if len(rows) >= 2:
        prev = rows[-2]
        print()
        print("--- 再往前一条 · %s ---" % prev.get("at", "?"))
        print((prev.get("text") or "（空的）")[:120])


def cmd_show():
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    rows = load()
    if not rows:
        print("空的。")
        return
    for r in rows[-n:]:
        print("%s  %s" % (r.get("at", "?"), r.get("text") or "（空）"))


def cmd_clear():
    rows = load()
    if not rows:
        print("本来就空的。")
        return
    arch = os.path.join(HOME, "relay-archive.jsonl")
    with open(arch, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    save([])
    print("清掉了 %d 条（进了 relay-archive.jsonl，没删）" % len(rows))


CMDS = {"leave": cmd_leave, "pick": cmd_pick, "show": cmd_show, "clear": cmd_clear}

if __name__ == "__main__":
    c = sys.argv[1] if len(sys.argv) > 1 else "pick"
    if c not in CMDS:
        print(__doc__)
    else:
        CMDS[c]()
