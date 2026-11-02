#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
走第二步：标签 → 条目 → 它的别的标签 → 别的条目。
只读，不写库。

  python3 linkwalk.py "边界"            第 1 跳命中的条目
  python3 linkwalk.py "边界" --hop 2    再走一跳，看还能摸到谁
"""
import json, os, sys
from collections import defaultdict, Counter

HOME = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HOME, "memory_db.json")


def load():
    d = json.load(open(DB, encoding="utf-8"))
    return d["memories"]


# 大标签一律排除：AI人设 69/110（63%），挂上去等于把全库连成一团。
# 只用小标签当边。
HUB_MIN = 12   # 一个标签挂超过这么多条，就算"枢纽"，不当边用


def tags_of(r):
    return list(r.get("small_tags") or [])


def hop1(rows, word):
    """问句里的词，直接命中条目（实体/标签/subject/正文）。"""
    hit = []
    for r in rows:
        hay = " ".join([
            r.get("entity") or "", r.get("subject") or "", r.get("text") or "",
            " ".join(r.get("small_tags") or []),
        ])
        if word in hay:
            hit.append(r)
    return hit


def hop2(rows, seeds):
    """从种子条目的其它标签出发，回到别的条目。"""
    seed_ids = {s["id"] for s in seeds}
    # 种子身上有哪些标签
    freq = Counter()
    for r in rows:
        for t in tags_of(r):
            freq[t] += 1
    carry = Counter()
    for s in seeds:
        for t in tags_of(s):
            if freq[t] >= HUB_MIN:      # 枢纽标签跳过
                continue
            carry[t] += 1
    # 谁挂着这些标签
    score = defaultdict(int)
    why = defaultdict(list)
    for r in rows:
        if r["id"] in seed_ids:
            continue
        for t in tags_of(r):
            if t in carry:
                score[r["id"]] += carry[t]       # 越多免种子共用，越强
                why[r["id"]].append(t)
    out = []
    for rid, sc in sorted(score.items(), key=lambda x: -x[1]):
        r = next(x for x in rows if x["id"] == rid)
        out.append((sc, r, sorted(set(why[rid]))))
    return out


def show(r, n=70):
    ts = (r.get("timestamp") or "")[:16]
    ent = r.get("entity") or "-"
    sub = r.get("subject") or ""
    txt = (r.get("text") or "").replace("\n", " ")
    return f"{ts}  [{ent}{'/'+sub if sub else ''}]  {txt[:n]}"


def main():
    if len(sys.argv) < 2:
        print(__doc__); return
    word = sys.argv[1]
    hop = 2 if "--hop" in sys.argv else 1
    rows = load()
    seeds = hop1(rows, word)
    print(f"词：{word}　第 1 跳命中 {len(seeds)} 条")
    for s in seeds:
        print("  ·", show(s))
    if hop == 2:
        far = hop2(rows, seeds)
        print(f"\n第 2 跳：顺标签再摸到 {len(far)} 条（去掉了种子自己）")
        for sc, r, why in far[:15]:
            print(f"  +{sc:<2} 经由 {'、'.join(why[:4])}")
            print("      ", show(r))
        print(f"\n（只展示前 15 条，共 {len(far)} 条）")


if __name__ == "__main__":
    main()
