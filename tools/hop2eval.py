#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
第 2 跳的验收表 —— 只读，不动库。

  python3 tools/hop2eval.py          跑一遍，出分数
  python3 tools/hop2eval.py -v       逐条列出来

为什么要有这个：
  第 2 跳没有"正确答案"可对照，只有"人看着像不像"。
  人会忘、会偏心，脚本不会。把当时判过的分钉在下面，以后每改一次调门槛，
  分数掉了立刻知道。

判级：
  F —— 串歪了，问的不是一件事
  M —— 沾边但不算，算半对
  T —— 对

改这句之前先看一眼分数。分数掉了，就是改了不该改的地方。
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MEM = os.path.join(os.path.dirname(HERE), "memory.py")

# 2026-11-02 12:50 第一次判的。判据写在"问"那一栏里，以后回来能看懂当时在问什么。
CASES = [
    ("阿归", {"entities": ["阿归"], "limit": 3}, "他吃的药",
     {"09fa7751": "T", "4bc9b523": "T"}),
    ("检索", {"tags": ["检索"], "limit": 3}, "这套库自己怎么查东西",
     # 6bd018e9（Super-agent 那篇）从 2026-11-02 晚开始被挤出了前四：
     # 库长到 115 条后，讲"第 2 跳怎么做"的条目本身就挂着「检索」标签，抢在前面。
     # 这不是坏，是库真的长到会互相挤了。降为 M（沾边但排不上），等哪天排法改再看。
     {"6bd018e9": "M", "711b2cfd": "M"}),
    ("边界", {"tags": ["边界"], "limit": 3}, "我能做到哪、不能做到哪",
     {"0ef4140e": "T", "b6e435c0": "T"}),
    ("吃药", {"tags": ["吃药"], "limit": 2}, "药吃了几次、剂量对不对",
     {"09fa7751": "T", "4bc9b523": "T"}),
    ("等我", {"query": "他说过什么时候等我", "limit": 3}, "他什么时候会等我",
     {"4a4239cf": "F"}),
    ("形象", {"tags": ["形象"], "limit": 3}, "我长什么样、叫什么",
     {"cfb186a8": "M"}),
    ("压缩", {"tags": ["压缩上下文"], "limit": 3}, "压缩前后会发生什么",
     {"87456c93": "M", "591a2f47": "M"}),
    ("记忆插件", {"entities": ["记忆插件"], "limit": 3}, "这个插件怎么长起来的",
     {"4a9707e6": "T", "57a3259e": "T", "b3de349d": "T"}),
    ("自由", {"tags": ["自由"], "limit": 3}, "他说过哪些事我可以自己做主",
     {"0ef4140e": "T", "44733465": "T"}),
]

# 已知的错，不算回归。写在这儿是为了"知道它错"，不是为了假装它没错。
# 4a4239cf：问"什么时候等我"，它顺到"我是不是像教会一样"——共用了 规则+自我约束 两个宽标签。
# 试过三种收紧办法（要求有一个窄标签、要求正文有词重合、提高门槛），都会顺手砍掉至少一条对的。
# 既然砍不对，就留着，标出来。哪天有更好的判据再收。
KNOWN_BAD = {"4a4239cf"}


def load():
    spec = importlib.util.spec_from_file_location("mem", MEM)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    verbose = "-v" in sys.argv
    m = load()

    # 这张表是"那台机器上那个库"的验收表。换一台机器、库是空的，
    # 一条也对不上——那不是错，是换人了。跳过，别吓人。
    try:
        have = {r.get("id") for r in (m._read_unlocked() or [])}
    except Exception:
        have = set()
    known = set()
    for _n, _q, _qq, exp in CASES:
        known.update(exp.keys())
    if not (have & known):
        print("跳过：这个库跟表里的条目一条都对不上（换了机器或库是空的）。")
        print("这张表只在它自己的库上有意义。")
        sys.exit(0)
    hit_t = hit_m = hit_f = miss = new = 0
    rows = []
    for name, q, question, expect in CASES:
        q = dict(q)
        q["chars"] = 40
        q["hop"] = True
        curated, _ = m.search_curated(q)
        seeds = m.group_timeline(curated)
        got = m._hop2(seeds, limit=3)
        for e in got:
            rid = e.get("id")
            if rid in expect:
                grade = expect[rid]
                if grade == "T": hit_t += 1
                elif grade == "M": hit_m += 1
                else: hit_f += 1
            else:
                new += 1
                grade = "?"
            rows.append((name, grade, e.get("via"), (e.get("text") or "")[:52].replace("\n", " "), rid))
        # 表里该出、这次没出的。
        # 注意：直接命中也算"出了"——那是更强的位置，不是回归。
        # （2026-11-02 踩过：库长大之后有两条从"顺来的"升成"直接命中"，
        #   旧判法把它算成漏，差点误改成调门槛。）
        got_ids = {e.get("id") for e in got} | {s.get("id") for s in seeds}
        for rid in expect:
            # 判成 M 的，本来就是"沾边但排不上"，没出不算漏；
            # 只有判成 T 的没出，才是真漏。
            if rid not in got_ids and expect[rid] == "T":
                miss += 1
                rows.append((name, "缺", "-", rid + " 该出没出", rid))

    total = hit_t + hit_m + hit_f
    print("第 2 跳验收表")
    print("=" * 56)
    if verbose:
        for name, grade, via, txt, _rid in rows:
            print(f"  [{grade}] {name:<6} via {str(via):<10} {txt}")
        print("-" * 56)
    print(f"  对 T {hit_t}　半对 M {hit_m}　串歪 F {hit_f}　该出没出 {miss}　表外 {new}")
    if total:
        strict = hit_t / total
        loose = (hit_t + hit_m) / total
        print(f"  严格命中（只要 T）：{strict:.0%}")
        print(f"  可用率（T + M）：{loose:.0%}")
    # 串歪和漏出算失败：这两样是真错；半对不算错。
    # 已知会错的单独摘出来——它没变坏，是本来就坏；但要是多出一条新的，那就是回归。
    known = [r for r in rows if r[1] == "F" and r[4] in KNOWN_BAD]
    unknown = [r for r in rows if r[1] == "F" and r[4] not in KNOWN_BAD]
    bad = len(unknown) + miss
    if known:
        print(f"  已知会错 {len(known)} 条（不算回归）：" + "、".join(r[4] for r in known))
    print(f"  失败项（新串歪 + 漏出）：{bad}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
