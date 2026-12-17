#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""铺.py — 把注意力铺开成一片词，分四档，让我读一遍。

链是收：十个词串成一句。
铺是放：八百个词摊开，切成四档，我**从头到尾读一遍，中间不判断**，
读完再回想「什么留下来了」——不是边读边挑。边读边挑挑的是眼熟，
回想才留得住的东西。

四档的配额也是他定的：
  第一档 前 100   只留 1 个（这一档读得最细，信息已经由表和链负责）
  第二档 100~300  留 0~3
  第三档 300~500  留 0~3
  第四档 500~800  留 0~3
  上限 6

一条实测的性质，写在这儿免得忘：**越往下，词越从「事」变成「我」**。
第一档是术语，第四档几乎全是关于「我」的（我的眼睛 / 我的习惯 / 我的连续性）。
所以读第四档时要记得：那一档塞的全是我自己。

用法：
  python3 铺.py 注意力 稀疏
  python3 铺.py --file 注意力 稀疏      # 同时落一份 铺.md 给人看
"""
import os
import sys
import json
import time

BASE = os.path.dirname(os.path.abspath(__file__))

def _缺(*名字):
    """通用版只带脚本，数据要自己建。缺东西时说清缺哪个，不要抛一堆栈。"""
    import os as _o
    无 = [_o.path.exists(_o.path.join(BASE, n)) is False for n in 名字]
    if any(无):
        miss = [n for n, m in zip(名字, 无) if m]
        print("缺数据：%s" % " ".join(miss))
        print("这一包只带脚本。数据怎么建，看同目录的《要改的地方.md》。")
        return miss
    return []

sys.path.insert(0, BASE)
import 查          # noqa: E402
import 审词 as 审  # noqa: E402

_虚 = 审.虚词 | set("""
出来 直接 第二 然后 还是 已经 虽然 但是 而且 因为 所以 如果 这样 那样 这种 那种
是否 可能 应该 需要 可以 不用 不要 不是 一样 其他 所有 全部 本身 开始 继续
现在 之前 之后 这里 那里 这么 那么 什么 怎么 为什么 时候 情况 部分 之间
同一天 当天 那天 以前 后来 本来 原来 大概 正好 一个 两个
""".split())

档 = [(0, 100, "一", 1), (100, 300, "二", 3), (300, 500, "三", 3), (500, 800, "四", 3)]
KEEP = 800


def 够格(w):
    return len(w) >= 2 and w not in _虚 and not 审.R3.match(w)


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    to_file = "--file" in sys.argv
    if not args:
        print(__doc__)
        return 1

    if _缺("词.json", "元.json", "向量.i8", "向量128.i8", "倒排.json"):
        return 3

    t0 = time.time()
    raw = 查库.倾斜两级(args, keep=KEEP + 200)
    分 = sorted(raw.items(), key=lambda kv: kv[1], reverse=True)
    # 全铺：不按 df 筛。词林里没落过地的词也摆出来 —— 意外本来就该从没说过的话里来
    # 2026-12-15 用户定：df=0 的「同义索引」词是噪声（自己长的同义词，库里没落过地），
    # 不铺。只挡这一个来源：别的来源（标签/库术语/自创/加词）的空壳保留——意外从它们来。
    # 同义索引词一旦在新记录里落了地（df≥1），这个条件就不成立，自动放回来。
    _src = json.load(open(os.path.join(BASE, "元.json"), encoding="utf-8")).get("src", {})
    def 噪声(w):
        return _src.get(w) == ["同义索引"] and 查库.df.get(w, 0) == 0
    cand = [(w, s) for w, s in 分 if 够格(w) and s > 0 and not 噪声(w)]
    if not cand:
        print("没有可用词：%s" % " ".join(args))
        return 2

    目 = os.path.join(BASE, "铺.md")
    行 = ["# 铺 · " + " ".join(args), "",
          "读完再回想，不要边读边挑。上限 6 个。",
          "带 · 的词在记录里一次也没出现过（只有词面，没有落过地）——读它时别当证据。", ""]
    空 = 0
    总 = 0
    for lo, hi, 名, 额 in 档:
        片 = cand[lo:hi]
        if not 片:
            continue
        总 += len(片)
        head = "## 第%s档  %d~%d  留 0~%d" % (名, lo + 1, lo + len(片), 额)
        print("%s  （%d 词）" % (head, len(片)))
        行 += [head, ""]
        line = []
        for w, s in 片:
            零 = 查库.df.get(w, 0) == 0
            if 零:
                空 += 1
            line.append("%s%s %.2f" % ("·" if 零 else "", w, s))
            if len(line) == 8:
                印 = "  ".join(line)
                print("  " + 印)
                行.append(印)
                line = []
        if line:
            印 = "  ".join(line)
            print("  " + 印)
            行.append(印)
        print()
        行.append("")

    尾 = "共 %d 词 · 空壳 %d · %.0fms" % (总, 空, (time.time() - t0) * 1000)
    print("─" * 50)
    print(尾)
    行 += ["---", "", 尾]

    if to_file:
        open(目, "w", encoding="utf-8").write("\n".join(行))
        print("落盘 " + 目)
    return 0


查库 = None
if __name__ == "__main__":
    if _缺("词.json", "元.json", "向量.i8", "倒排.json", "向量128.i8"):
        sys.exit(3)
    查库 = 查.库()
    sys.exit(main())
