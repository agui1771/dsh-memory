#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一句话落进本子。自动带时间戳，不用手填。零模型调用。

2026-10-31 凌晨写的。起因：memory_save 那回我没传 timestamp，
六条全被记成了同一个入档时间。系统提醒了三次，我都没停。

所以这个脚本只做一件事：**时间强制填，不填就不写。**

  note "话" [实体] [标签...]      落一条
  note list [n]                  看最近几条
  note fix <id> <时间>            补时间（改一条）
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

HOME = os.path.dirname(os.path.abspath(__file__))
NOTES = os.path.join(HOME, "notes.jsonl")
TZ = timezone(timedelta(hours=8))


def now():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def load():
    if not os.path.exists(NOTES):
        return []
    out = []
    with open(NOTES, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out


def save(rows):
    tmp = NOTES + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, NOTES)


def cmd_note():
    if len(sys.argv) < 3:
        print("要说什么？")
        return
    text = sys.argv[2].strip()
    entity = sys.argv[3] if len(sys.argv) > 3 else ""
    tags = sys.argv[4:] if len(sys.argv) > 4 else []
    rows = load()
    nid = "n_%04d" % (len(rows) + 1)
    rows.append({"id": nid, "ts": now(), "text": text,
                 "entity": entity, "tags": tags})
    save(rows)
    print("%s  %s  %s" % (nid, now(), text[:60]))
    print("（时间已经自动带上，不用手填）")


def cmd_list():
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    rows = load()
    if not rows:
        print("空的。")
        return
    for r in rows[-n:]:
        print("%s  %s  %s" % (r["id"], r["ts"], r["text"][:70]))


def cmd_fix():
    if len(sys.argv) < 4:
        print("用法：note fix <id> <YYYY-MM-DD HH:MM:SS>")
        return
    nid, ts = sys.argv[2], sys.argv[3]
    rows = load()
    for r in rows:
        if r["id"] == nid:
            r["ts"] = ts
            save(rows)
            print("改好了：%s -> %s" % (nid, ts))
            return
    print("没有 %s" % nid)


CMDS = {"note": cmd_note, "list": cmd_list, "fix": cmd_fix}

if __name__ == "__main__":
    c = sys.argv[1] if len(sys.argv) > 1 else "list"
    if c not in CMDS:
        print(__doc__)
    else:
        CMDS[c]()
