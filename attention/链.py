#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""链.py — 这一轮给我十个词，我自由发挥，把它们串成一句话（≤150 字）

这一层的形状（2026-12-06 定下的）：
  · 不是检索，是念头。十个词：起点、终点**先定**，中间把那段路锁住
  · 跳几个都无所谓；中间词之间的间距也不定，差不多用完就行，不必全用
  · 中间词数随情况：少的时候六个词，多的时候十个词都用满
  · **不用共享记录**。串起来靠我自由发挥，不靠证据
  · 整条链——最后拼出来的那句话——上限 150 字

所以这个文件只干两件事：取十个词；给每个词的坐标、日期、和它周围那一句。
拼是下一层的事，不在这里。

用法：
  python3 链.py 注意力 稀疏
  python3 链.py --json 注意力 稀疏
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

MAX_CHARS = 150      # 成品上限：最后拼出来的那句话 150 字
N_WORD = 9           # 起点 + 中间八个；第十个是尾
TOP = 30             # 从前面这么多名里取
TAIL_HI = 400        # 尾的搜索区间 [TOP, TAIL_HI)
KEEP = 400
MIN_DF = 3
FLOOR = 0.02

try:
    _INV = json.load(open(os.path.join(BASE, "倒排.json"), encoding="utf-8"))
    _TE = json.load(open(os.path.join(BASE, "词事件表.json"), encoding="utf-8"))
except FileNotFoundError:
    _INV, _TE = {}, {}
_词RID = {_w: set(_r) for _w, _r in _INV.items()}
_RID词 = {}
for _w, _rids in _INV.items():
    for _r in _rids:
        _RID词.setdefault(_r, set()).add(_w)
def _找库():
    """memory_db.json 在哪：先看环境变量，再往上找四级，找不到就用同目录"""
    c = os.environ.get("MEM_DB")
    if c and os.path.exists(c):
        return c
    p = BASE
    for _ in range(4):
        p = os.path.dirname(p)
        c = os.path.join(p, "memory_db.json")
        if os.path.exists(c):
            return c
    return os.path.join(BASE, "memory_db.json")


try:
    _MEM = json.load(open(_找库(), encoding="utf-8"))["memories"]
except (FileNotFoundError, KeyError, ValueError):
    _MEM = []
_BY = {m.get("id"): m for m in _MEM}


def 记录(w):
    return set(_INV.get(w, ()))


def 够格(w):
    return (len(w) >= 2 and w not in _虚 and not 审.R3.match(w)
            and not _像代号(w))


def _像代号(w):
    """含数字或连字符的词不上。

    2026-12-08 10:4x 实证：连着几轮的联想反复是 照片090246、GCJ-02、arm64、
    d8、3D、context-lab、记忆系统-小的 —— 全是文件名、工具链、表格编号。
    字面共现分不低，可牵着它想不出任何东西，等于白占一个名额。
    只挡"形状像代号"的：MC、API、QSA 这类纯字母词照样过。
    """
    return any(ch.isdigit() or ch in "_-" for ch in w)


# ── 字面避让：长得像的词先让开，别白占名额 ─────────────────
# （原叫「判重」，2026-12-06 astra 审：它只是字面避让，共享一个「事」字
#   不等于白占一个名额——别拿它冒充事实判断。近义重复这里判不了。）
# 由 GPT 给的方案改的（L 那道门写成代码），cos 不参与避让——实测好坏词的余弦完全混在一起
# （以为/认为 0.19、旧事/成事 0.57、接住/接缝 0.53）。
#
# 规则：两词共享的某个字是「虚字」→ 避让；或最长公共子串≥2 且覆盖较短词一半 → 避让。
# 这样「接住/接缝」（共享「接」，实义）能过，「旧事/成事」（共享「事」）被拦。
避让字 = set("说事好以为做来去过有是不的了着就都也还又再才只要能会可这那些个"
             "上下大小多少到一二三两几里中外前后时天年人用给让把被对从向于之其"
             "此该本每各另别更最很太")


def _公共(w, y):
    """最长公共子串长度（中文词，几字以内，直接暴力）"""
    best = 0
    for i in range(len(w)):
        for j in range(len(y)):
            k = 0
            while i + k < len(w) and j + k < len(y) and w[i + k] == y[j + k]:
                k += 1
            if k > best:
                best = k
    return best


def 字面避让(w, 已选):
    """w 和已选里某个词是不是在占同一个位置"""
    for y in 已选:
        if w == y:
            return True
        if set(w) & set(y) & 避让字:
            return True
        c = _公共(w, y)
        if c >= 2 and 2 * c >= min(len(w), len(y)):
            return True
    return False


def 平方间隔(n_top, n=N_WORD):
    """前密后疏地取 n 个下标：分数跨度自然拉开（一排平的高度串不成线）"""
    if n_top <= n:
        return list(range(n_top))
    out = []
    for k in range(n):
        i = round((n_top - 1) * (k / (n - 1)) ** 1.8)
        if not out or out[-1] != i:
            out.append(i)
    i = 0
    while len(out) < n and i < n_top:
        if i not in out:
            out.append(i)
            out.sort()
        i += 1
    return out


def 取十(分):
    cand = [(w, s) for w, s in 分
            if s >= FLOOR and 查库.df.get(w, 0) >= MIN_DF and 够格(w) and 记录(w)]
    if not cand:
        return []

    def _拣(pool, 目标, 已选, 上限):
        """从 pool 里按目标名次取：那个位置被避让，就往后找最近的合格词"""
        out = []
        for want in 目标:
            i = want
            while i < min(上限, len(pool)) and 字面避让(pool[i][0], 已选 + out):
                i += 1
            if i < min(上限, len(pool)):
                out.append(pool[i][0])
                if len(out) == len(目标):
                    break
        return out

    top = cand[:TOP]
    词 = _拣(top, 平方间隔(len(top)), [], len(top))
    # 前 30 凑不齐就放宽到 TAIL_HI，但避让不关（宁可少一个，不拿字面邻居充数）
    if len(词) < N_WORD:
        补 = _拣(top, list(range(len(词), N_WORD)), 词, len(top))
        词 += 补

    # 尾：分数最低那一批里，与前面几个零共享、且离它们最远的
    尾, 尾低 = None, 9.9
    for w, s in cand[TOP:TAIL_HI]:
        if w in 词 or 字面避让(w, 词) or any(记录(w) & 记录(x) for x in 词):
            continue
        cs = [查库.余弦(w, x) for x in 词]
        cs = [c for c in cs if c is not None]
        if not cs:
            continue
        m = sum(cs) / len(cs)
        if m < 尾低:
            尾, 尾低 = w, m
    if 尾:
        词.append(尾)
    return 词


def _摘(body, w, span=36):
    """取含这个词、能自己站住的一句"""
    off = body.find(w)
    if off < 0:
        return ""
    a = max(0, off - span)
    starts = [k for k in (body.rfind("。", 0, off), body.rfind("\n", 0, off),
                          body.rfind("！", 0, off), body.rfind("？", 0, off)) if k >= 0]
    s = max(starts) + 1 if starts else a
    ends = [k for k in (body.find("。", off), body.find("\n", off),
                        body.find("！", off), body.find("？", off)) if k >= 0]
    e = min(ends) + 1 if ends else min(len(body), off + len(w) + span)
    return body[s:e].strip()[:span * 2]


def 位置(w):
    """这个词最靠前的一次出现：rid、日期、以及那一句"""
    best = None
    for rid in _INV.get(w, ()):
        m = _BY.get(rid) or {}
        ts = m.get("timestamp") or ""
        body = m.get("text") or ""
        if not body:
            continue
        seg = _摘(body, w)
        if not seg:
            continue
        if best is None or ts < best[1]:
            best = (rid, ts[:10], seg)
    return best or ("", "", "")


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    as_json = "--json" in sys.argv
    if not args:
        print(__doc__)
        return 1

    if _缺("词.json", "元.json", "向量.i8", "倒排.json", "词事件表.json") \
            or not os.path.exists(_找库()):
        return 3

    t0 = time.time()
    raw = 查库.倾斜两级(args, keep=KEEP)
    分 = sorted(raw.items(), key=lambda kv: kv[1], reverse=True)
    分表 = dict(分)

    词 = 取十(分)
    s0 = 分表.get(词[0], 0) if 词 else 0
    if len(词) < 3:
        print("词不够（%d 个），标签太偏：%s" % (len(词), " ".join(args)))
        return 2

    行 = []
    for i, w in enumerate(词):
        rid, ts, seg = 位置(w)
        行.append({"序": i, "词": w, "分": round(分表.get(w, 0), 3),
                   "rid": rid, "ts": ts, "句": seg,
                   "位": "起点" if i == 0 else ("终点" if i == len(词) - 1 else "中")})

    if as_json:
        print(json.dumps({"标签": args, "词": 行, "上限": MAX_CHARS,
                          "耗时ms": round((time.time() - t0) * 1000)},
                         ensure_ascii=False, indent=1))
        return 0

    印 = ["%s 十个词 · 上限 %d 字 · %.0fms"
          % (" ".join(args), MAX_CHARS, (time.time() - t0) * 1000),
          "═" * 58]
    for r in 行:
        号 = "① ② ③ ④ ⑤ ⑥ ⑦ ⑧ ⑨ ⑩".split()[r["序"]]
        标 = {"起点": " ← 起点", "终点": " ← 终点（接意外）", "中": ""}[r["位"]]
        印.append("%s %-10s %.3f  %s%s" % (号, r["词"], r["分"],
                                           ("[%s %s]" % (r["rid"], r["ts"])) if r["rid"] else "", 标))
        if r["句"]:
            印.append("     " + r["句"])
    印.append("─" * 58)
    印.append("中间 8 个是候选：用六个也行，间距不用等。成品 ≤%d 字。" % MAX_CHARS)

    # ── 停机提示：低分时别硬写 ──────────────────────────────
    # 说清它是什么：起点分量的只是"标签和候选词在这套排序下贴不贴"，
    # 不量"正文里的断言有没有依据"。所以低分只能说"这次没检到"，
    # 不能说"库里没货"；高分更不等于可以写。
    # 0.15 是保守值，没做过盲评（astra 2026-12-06 审：0.12/0.18 对这些例子处置一样）。
    判 = []
    if s0 < 0.15:
        判.append("起点分 %.3f < 0.15 → 这次没检到。别硬写正文；"
                 "要交就交「本次检索无可用结果」，或一条能说清的待核验断言" % s0)
    else:
        判.append("起点分 %.3f（过线不等于有依据：写什么按断言放行，不按词放行）" % s0)
    空 = [w for w in 词 if not 位置(w)[0]]
    if 空:
        判.append("空记录 %d 个（只有词没有 rid，不能当事实用）：%s"
                 % (len(空), " ".join(空)))
    印.append("")
    印.append("─" * 58)
    印.extend(判)
    print("\n".join(印))
    return 0


查库 = None
if __name__ == "__main__":
    if _缺("词.json", "元.json", "向量.i8", "倒排.json", "词事件表.json") \
            or not os.path.exists(_找库()):
        sys.exit(3)
    查库 = 查.库()
    sys.exit(main())
