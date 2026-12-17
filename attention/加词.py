#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""加词：让候选池能长大（检测 + 追加）

这之前库是死的：词表建库那天定死，之后新记忆里冒出什么新词都进不了候选池，
链和铺永远只能在 5117 个旧词里挑。这个脚本补上那一半。

用法：
    python3 加词.py                    # 检测：列出现有数据里有、候选池里没有的词
    python3 加词.py 词A 词B            # 预演：看这几个词能不能算向量（不落盘）
    python3 加词.py --写 词A 词B       # 落盘追加
    python3 加词.py --自动 --写        # 把检测到的、df≥3 的全加进去

口径与 建.py 完全一致（同一份 GGUF、同一套 int8 量化、同一个投影种子），
所以追加出来的行跟老行可以直接混用；新词加在末尾，老词下标不变。

注意：只加词，不删词、不改老词的向量。df 现算（全库数一遍，951 条几秒）。
"""
import os
import sys
import json
import math
import importlib.util

BASE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.dirname(os.path.dirname(BASE))          # 记忆库/
def _mem():
    """memory_db.json 在哪：包根优先（打包后就在旁边），否则在上一级库里"""
    for c in (os.path.join(BASE, "memory_db.json"), os.path.join(LIB, "memory_db.json")):
        if os.path.exists(c):
            return c
    return os.path.join(BASE, "memory_db.json")


MEM = _mem()
NDIM = 1024
PROJ_DIM = 128
PROJ_SEED = 20261206


def _load_查():
    spec = importlib.util.spec_from_file_location("查", os.path.join(BASE, "查.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _docs():
    recs = json.load(open(MEM))["memories"]
    return [(r.get("text") or "") + " " + (r.get("entity") or "") + " "
            + (r.get("subject") or "") for r in recs], recs


def _读池():
    words = json.load(open(os.path.join(BASE, "词.json"), encoding="utf-8"))
    meta = json.load(open(os.path.join(BASE, "元.json"), encoding="utf-8"))
    return words, meta


def 新词(打印=True):
    """现有数据里出现、候选池里没有的词。返回 [(词, df, 来源)]，按 df 降序。"""
    words, _ = _读池()
    pool = set(words)
    docs, recs = _docs()
    # 词从哪来：倒排（正文切出来的）、词事件表、entity/subject/标签
    cand = {}
    倒排 = json.load(open(os.path.join(BASE, "倒排.json"), encoding="utf-8"))
    for w in 倒排:
        cand.setdefault(w, set()).add("倒排")
    ev = os.path.join(BASE, "词事件表.json")
    if os.path.exists(ev):
        for w in json.load(open(ev, encoding="utf-8")):
            cand.setdefault(w, set()).add("事件表")
    for r in recs:
        for k in ("entity", "subject"):
            v = r.get(k)
            if isinstance(v, str) and v.strip():
                cand.setdefault(v.strip(), set()).add("术语")
        for k in ("tags", "small_tags"):
            v = r.get(k)
            if isinstance(v, list):
                for w in v:
                    if isinstance(w, str) and w.strip():
                        cand.setdefault(w.strip(), set()).add("标签")
    new = {w: s for w, s in cand.items() if w not in pool and w and len(w) <= 12}
    out = []
    for w, s in new.items():
        df = sum(1 for d in docs if w in d)
        out.append((w, df, sorted(s)))
    out.sort(key=lambda x: -x[1])
    if not 打印:
        return out
    print(f"候选池 {len(words)} 词 · 数据里另有 {len(out)} 个词不在池里")
    print(f"{'词':<16}{'df':>5}  来源")
    for w, df, s in out[:60]:
        print(f"{w:<16}{df:>5}  {','.join(s)}")
    if len(out) > 60:
        print(f"… 另 {len(out)-60} 个")
    hard = [x for x in out if x[1] >= 3]
    print(f"\ndf≥3 的 {len(hard)} 个（值得进池）；df<3 的多半是碎片，别加")
    return out


def 量化(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    v = [x / n for x in v]
    sc = (max(abs(x) for x in v) or 1e-9) / 127.0
    b = bytes((max(-127, min(127, int(round(x / sc)))) + 128) & 0xFF for x in v)
    return b, sc


def _投影_rows():
    import random

    def sign_rows(seed, d, n):
        r = random.Random(seed)
        return [bytes(1 if r.getrandbits(1) else 0 for _ in range(n)) for _ in range(d)]
    return sign_rows(PROJ_SEED, PROJ_DIM, NDIM)


def 投影(b):
    v = [(x - 128) for x in b]
    tot = sum(v)
    out = []
    for row in _投影_rows():
        pos = sum(x for x, s in zip(v, row) if s)
        out.append(2 * pos - tot)
    n = math.sqrt(sum(x * x for x in out)) or 1.0
    out = [x / n for x in out]
    sc = (max(abs(x) for x in out) or 1e-9) / 127.0
    return bytes((max(-127, min(127, int(round(x / sc)))) + 128) & 0xFF for x in out), sc


def 追加(新词, 写=False):
    words, meta = _读池()
    have = set(words)
    docs, _ = _docs()
    查 = _load_查()
    q = 查.库()
    待 = [w for w in dict.fromkeys(新词) if w not in have and w and len(w) <= 12]
    if not 待:
        print("没有要加的（都在池里或不合格）")
        return 0
    词b, 词s, 粗b, 粗s, ok, bad = [], [], [], [], [], []
    for w in 待:
        v, _ = q.向量(w)
        if not v:
            bad.append(w)
            continue
        b, sc = 量化(v)
        cb, cs = 投影(b)
        if b in 词b:                      # 同一向量（表外词撞上老词）就不重复加
            continue
        词b.append(b)
        词s.append(sc)
        粗b.append(cb)
        粗s.append(cs)
        ok.append(w)
    df = {}
    for w in ok:
        df[w] = sum(1 for d in docs if w in d)
    print(f"能加 {len(ok)} · 失败 {len(bad)} {bad[:10]}")
    for w in ok:
        print(f"  {w}  df={df[w]}")
    if not 写:
        print("（预演，没落盘。要写就加 --写）")
        return len(ok)
    with open(os.path.join(BASE, "向量.i8"), "ab") as fh:
        for b in 词b:
            fh.write(b)
    with open(os.path.join(BASE, "向量128.i8"), "ab") as fh:
        for b in 粗b:
            fh.write(b)
    words2 = words + ok
    meta["scale"] = meta["scale"] + 词s
    meta["scale128"] = meta["scale128"] + 粗s
    for w in ok:
        meta.setdefault("df", {})[w] = df[w]
        meta.setdefault("src", {})[w] = ["加词"]
    meta["n"] = len(words2)
    meta["built"] = __import__("time").strftime("%Y-%m-%d %H:%M:%S")
    meta["added"] = meta.get("added", 0) + len(ok)
    json.dump(words2, open(os.path.join(BASE, "词.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    json.dump(meta, open(os.path.join(BASE, "元.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    print(f"写完：池 {len(words)} → {len(words2)}")
    return len(ok)


def 刷df(写=False):
    """全库重数一遍 df（词的"出现过几条记录"）。库长大，这个数就变，
    分 = cos/√df 也跟着变——不刷，分数就停在建库那天。"""
    words, meta = _读池()
    docs, _ = _docs()
    old = meta.get("df", {})
    new = {w: sum(1 for d in docs if w in d) for w in words}
    up = [(w, old.get(w, 0), new[w]) for w in words if new[w] != old.get(w, 0)]
    up.sort(key=lambda x: -(x[2] - x[1]))
    print(f"df 变了 {len(up)} 个词（池 {len(words)}）")
    for w, a, b in up[:15]:
        print(f"  {w:<14}{a:>4} → {b}")
    if not 写:
        print("（预演，没落盘）")
        return up
    meta["df"] = new
    meta["built"] = __import__("time").strftime("%Y-%m-%d %H:%M:%S")
    json.dump(meta, open(os.path.join(BASE, "元.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    print("元.json 的 df 已更新；倒排要跟着重建：python3 建倒排.py")
    return up


def _缺(*名字):
    """这一包只带脚本；数据要自己建。缺东西时说清缺哪个，别抛一堆栈。"""
    miss = [n for n in 名字 if not os.path.exists(os.path.join(BASE, n))]
    if miss:
        print("缺数据：%s" % " ".join(miss))
        print("这一包只带脚本。数据怎么建，看同目录的《要改的地方.md》。")
        return miss
    return []


def main():
    args = [a for a in sys.argv[1:]]
    写 = "--写" in args
    auto = "--自动" in args
    修df = "--刷df" in args
    args = [a for a in args if a not in ("--写", "--自动", "--刷df")]
    if _缺("词.json", "元.json", "向量.i8", "倒排.json") or not os.path.exists(_mem()):
        if not os.path.exists(_mem()):
            print("缺数据：memory_db.json")
        return 3
    if 修df:
        刷df(写)
        return
    if not args and not auto:
        新词()
        return
    if auto:
        new = [w for w, df, _ in 新词() if df >= 3]
        print(f"\n自动加 {len(new)} 个 …")
        追加(new, 写)
        return
    追加(args, 写)


if __name__ == "__main__":
    main()
