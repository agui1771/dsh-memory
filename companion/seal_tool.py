#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
给一条记忆封口 —— 不删，只标"它什么时候不再算数"。

借鉴汐汐（2026-10-31）：双时态封口。
我的规矩是只增不改不删，可"变了"这件事我没法表达。
两条同时有效，查的时候不知道哪条还算数。
封口补的就是这一半：旧的不抹掉，但它退出默认检索。

  seal list                 看已封口的
  seal <id> "为什么变了"      封一条（valid_until=现在）
  seal undo <id>            解封
  seal check                体检：字段齐不齐
"""
import json, os, sys
from datetime import datetime, timedelta, timezone

HOME = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HOME, "memory_db.json")
TZ = timezone(timedelta(hours=8))


def now():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def load():
    d = json.load(open(DB, encoding="utf-8"))
    return d, (d["memories"] if isinstance(d, dict) else d)


def save(d, ms):
    if isinstance(d, dict):
        d["memories"] = ms
        json.dump(d, open(DB, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    else:
        json.dump(ms, open(DB, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def cmd_list():
    d, ms = load()
    sealed = [m for m in ms if m.get("valid_until")]
    if not sealed:
        print("还没封口的。")
        return
    for m in sealed:
        print("%s  %s  %s" % (m["id"], m["valid_until"], m.get("seal_note", "")[:50]))
        print("    原文：%s" % m.get("text", "")[:70])


def cmd_seal():
    if len(sys.argv) < 3:
        print("用法：seal <id> \"为什么变了\"")
        return
    mid, note = sys.argv[2], (sys.argv[3] if len(sys.argv) > 3 else "")
    d, ms = load()
    for m in ms:
        if m.get("id") == mid:
            if m.get("valid_until"):
                print("%s 早就封了：%s" % (mid, m["valid_until"]))
                return
            m["valid_until"] = now()
            m["seal_note"] = note
            save(d, ms)
            print("%s 封了口：%s" % (mid, m["valid_until"]))
            print("（条目还在，只是默认不检索了）")
            return
    print("没有 %s" % mid)


def cmd_undo():
    if len(sys.argv) < 3:
        print("用法：seal undo <id>")
        return
    mid = sys.argv[2]
    d, ms = load()
    for m in ms:
        if m.get("id") == mid:
            m["valid_until"] = None
            m["seal_note"] = None
            save(d, ms)
            print("%s 解封了。" % mid)
            return
    print("没有 %s" % mid)


def cmd_check():
    d, ms = load()
    miss = [m.get("id") for m in ms if "valid_until" not in m]
    bad = [m.get("id") for m in ms if m.get("valid_until") and not m.get("seal_note")]
    print("总数 %d" % len(ms))
    print("缺字段 %d %s" % (len(miss), miss[:5]))
    print("封了但没写理由 %d %s" % (len(bad), bad[:5]))
    print("schema %s" % d.get("schema"))


CMDS = {"list": cmd_list, "undo": cmd_undo, "check": cmd_check}

if __name__ == "__main__":
    c = sys.argv[1] if len(sys.argv) > 1 else "check"
    if c in CMDS:
        CMDS[c]()
    elif c == "seal":
        cmd_seal()
    else:
        cmd_seal()
