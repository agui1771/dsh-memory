#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eval.py —— 只测检索层的离线评测（不调模型、不花钱、可重复）

跑法：
    python3 tools/eval.py

它会自己在临时目录建一个 200 条的合成记忆库，**不碰你真实的记忆**。

两组测试：
  A. 有归一化 —— 提问已经整理成实体/标签再去查（模型在场时的主路径）
  B. 无归一化 —— 原话直接丢进去查（插件自动召回那条路，模型还没开始思考）

A 组是日常主路径；B 组测的是"没人做归一化时会掉成什么样"。
B 组掉得越多，说明越依赖字面 —— 这是纯筛选层的天花板，
不是整套方案的 —— 因为主路径上归一化是由模型顺手做的。
"""

import os
import sys
import tempfile
import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
# 必须直接加载真身：如果这里指到一个「转发壳」，exec_module 会把壳后面
# 真正的 main() 当 __main__ 跑掉、直接退出进程 —— 于是"评测"只吐一行
# 空库统计就返回 0。一个不报错的哑炮，比报错难发现得多。
_CANDS = [
    os.environ.get("DSH_MEMORY_CLI_REAL"),
    os.path.join(HERE, "memory.py"),            # 真身就在自己旁边
]
MEM_PY = next(p for p in _CANDS if p and os.path.exists(p))

TMP = tempfile.mkdtemp(prefix="dsh-mem-eval-")
os.environ["DSH_MEMORY_DB"] = os.path.join(TMP, "db.json")

spec = importlib.util.spec_from_file_location("mem", MEM_PY)
mem = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mem)

N = 200


def build():
    recs = []
    for i in range(N):
        recs.append({
            "id": "m%03d" % i,
            "timestamp": "2026-%02d-%02d 10:00:00" % (1 + i % 12, 1 + i % 28),
            "status": "done", "big_tag": "",
            "entity": "事件%d" % i,
            "small_tags": ["记录"],
            "text": "第%d号事件的原始经过" % i,
            "media_url": None, "kind": "event", "subject": "事件%d" % i,
        })
    recs.sort(key=lambda r: r["timestamp"])
    mem._write_unlocked(recs)
    return recs


def hit_at(res, expect_id):
    return expect_id in [m["id"] for m in res]


def run_a():
    targets = {"远": [2, 5, 9, 14, 20, 27, 35, 44, 54, 65],
               "中": [95, 105, 115, 125, 135, 145],
               "近": [185, 190, 193, 196, 198, 199]}
    rows = []
    for bucket, idxs in targets.items():
        for idx in idxs:
            res, _ = mem.search_curated({"entities": ["事件%d" % idx], "limit": 4})
            win20 = any(("m%03d" % idx) == ("m%03d" % j) for j in range(N - 20, N))
            win50 = any(("m%03d" % idx) == ("m%03d" % j) for j in range(N - 50, N))
            rows.append((bucket, hit_at(res, "m%03d" % idx), win20, win50))
    return rows


PARAPHRASE = [
    ("住处", "我住哪来着"),
    ("房租", "每个月要给房东多少钱"),
    ("体检", "上次去医院查身体结果怎样"),
    ("牙医", "看牙花了多少"),
    ("保险", "车险什么时候到期"),
    ("驾照", "我那个开车的本子怎么弄的"),
]


def run_b():
    """换词提问：故意用和库里标签不同的说法。"""
    recs = [{
        "id": "p%02d" % i,
        "timestamp": "2026-%02d-10 10:00:00" % (1 + i),
        "status": "done", "big_tag": "",
        "entity": subj, "small_tags": [subj],
        "text": "关于%s的记录" % subj,
        "media_url": None, "kind": "state", "subject": subj,
    } for i, (subj, _q) in enumerate(PARAPHRASE)]
    mem._write_unlocked(recs + [])
    rows = []
    for i, (subj, q) in enumerate(PARAPHRASE):
        res, _ = mem.search_curated({"query": q, "limit": 4})
        rows.append(hit_at(res, "p%02d" % i))
    return rows


def table(title, rows):
    print("\n" + title)
    print("%-4s %-6s %-10s %-10s %-10s" % ("层", "题数", "记忆@4", "窗口20", "窗口50"))
    for b in ["近", "中", "远"]:
        sub = [r for r in rows if r[0] == b]
        if not sub:
            continue
        print("%-4s %-6d %-10s %-10s %-10s" % (
            b, len(sub),
            "%.0f%%" % (100 * sum(r[1] for r in sub) / len(sub)),
            "%.0f%%" % (100 * sum(r[2] for r in sub) / len(sub)),
            "%.0f%%" % (100 * sum(r[3] for r in sub) / len(sub))))
    print("%-4s %-6d %-10s %-10s %-10s" % (
        "总", len(rows),
        "%.0f%%" % (100 * sum(r[1] for r in rows) / len(rows)),
        "%.0f%%" % (100 * sum(r[2] for r in rows) / len(rows)),
        "%.0f%%" % (100 * sum(r[3] for r in rows) / len(rows))))


if __name__ == "__main__":
    print("检索层评测（临时库：%s）" % TMP)
    build()
    print("记忆条数：%d" % N)

    rows = run_a()
    table("A. 有归一化（提问已整理成实体/标签再去查）", rows)

    b = run_b()
    print("\nB. 无归一化（原话直接查，模拟自动召回）")
    print("命中 %d / %d = %.0f%%" % (sum(b), len(b), 100 * sum(b) / len(b)))
    print("  ← 这组是‘没有模型参与’时的下限，不是日常表现。")

    print("\n说明：A 组的‘窗口’是最后 20/50 条记忆。"
          "答案不在窗口里时必然失手，这不是窗口的错。")
