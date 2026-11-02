#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
巩固。零模型调用。

2026-10-31 凌晨，阿归说：「距离人类的记忆系统，我们好像还差一个睡眠，
巩固我们这套系统没有。」——这话对。

raw 只一个劲地往里收，正式库靠我手动写。一天到晚都在记，从没整理过。

这个程序只做两样（第三样"从原话里提炼结论"要调模型，不做）：

  一、库自检 —— 找重复、找只到日期的、找缺字段的、找孤立的（没人搜过、没连过谁）
  二、连线   —— 从 seeds/vault.jsonl 的箱子里找共享词头，把能连的连上

用法：
  python3 consolidate.py run       跑一遍（默认）
  python3 consolidate.py report    只看报告，不写任何东西
  python3 consolidate.py --dry     干跑

规矩：
  1. 只报问题，不自动改数据。改不改由我看过再说。
  2. 不改原文、不删东西。
  3. 输出只进 contexts.md，不进对话。
"""
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

HOME = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HOME, "memory_db.json")
RAW_DIR = os.path.join(HOME, "raw")
HITS = os.path.join(HOME, "hits.json")
VAULT = os.path.join(os.path.dirname(HOME), "seeds", "vault.jsonl")
OUT = os.path.join(HOME, "contexts.md")
TZ = timezone(timedelta(hours=8))


def now():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M")


def load_db():
    if not os.path.exists(DB):
        return [], None
    d = json.load(open(DB, encoding="utf-8"))
    ms = d["memories"] if isinstance(d, dict) and "memories" in d else d
    return ms, d


def check_db(rows):
    """库自检。只报，不改。"""
    issues = []
    # 1. 时间只到日期
    date_only = [r for r in rows if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r.get("timestamp") or r.get("ts") or ""))]
    if date_only:
        issues.append(("时间只到日期", len(date_only), [r.get("id") for r in date_only[:5]]))

    # 2. 缺字段（字段名以实际为准：entity / small_tags）
    miss = [r for r in rows if not r.get("entity") or not (r.get("small_tags") or r.get("tags"))]
    if miss:
        issues.append(("缺 entity 或 tags", len(miss), [r.get("id") for r in miss[:5]]))

    # 3. 文本完全相同（重复）
    texts = Counter(re.sub(r"\s+", "", str(r.get("text") or ""))[:80] for r in rows)
    dups = {t: c for t, c in texts.items() if c > 1 and t}
    if dups:
        issues.append(("内容疑似重复", len(dups), list(dups.keys())[:3]))

    # 4. 同一天同一实体太多（可能是碎片）
    day_ent = Counter()
    for r in rows:
        ts = str(r.get("timestamp") or r.get("ts") or "")[:10]
        day_ent[(ts, r.get("entity") or "?")] += 1
    crowded = {k: v for k, v in day_ent.items() if v >= 4}
    if crowded:
        issues.append(("同一天同一实体 ≥4 条", len(crowded),
                       ["%s %s ×%d" % (k[0], k[1], v) for k, v in list(crowded.items())[:3]]))

    # 5. 孤立的：从来没被检索过，也没跟谁共享过实体
    hits = {}
    if os.path.exists(HITS):
        try:
            hits = json.load(open(HITS, encoding="utf-8"))
        except Exception:
            hits = {}
    cold = [r for r in rows if str(r.get("id")) not in str(hits)]
    if cold:
        issues.append(("从没被检索到过", len(cold), [r.get("id") for r in cold[:5]]))

    return issues


def load_vault():
    if not os.path.exists(VAULT):
        return []
    out = []
    with open(VAULT, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def tokens(text):
    han = re.findall(r"[\u4e00-\u9fff]{2,}", text)
    lat = re.findall(r"[A-Za-z]{3,}", text)
    return han + [w.lower() for w in lat]


def find_threads(vault):
    """箱子里的线：共享 3 个以上词头的，算连上了。"""
    if len(vault) < 2:
        return []
    tokmap = [(r, set(r.get("tok") or tokens(r.get("raw", "")))) for r in vault]
    lines = []
    for i in range(len(tokmap)):
        for j in range(i + 1, len(tokmap)):
            shared = tokmap[i][1] & tokmap[j][1]
            if len(shared) >= 3:
                lines.append({
                    "a": tokmap[i][0].get("sig", "?")[:10],
                    "b": tokmap[j][0].get("sig", "?")[:10],
                    "n": len(shared),
                    "shared": sorted(shared)[:6],
                })
    lines.sort(key=lambda x: -x["n"])
    return lines


def main():
    dry = "--dry" in sys.argv or "report" in sys.argv

    rows, _raw = load_db()
    vault = load_vault()

    issues = check_db(rows)
    lines = find_threads(vault)

    out = []
    out.append("# 巩固报告 · %s\n" % now())
    out.append("## 一、库自检（%d 条）\n" % len(rows))
    if issues:
        for name, n, sample in issues:
            out.append("- **%s**：%d 处　例：%s" % (name, n, "、".join(str(s) for s in sample)))
    else:
        out.append("- 干净，没发现问题。")

    out.append("\n## 二、箱子里的线（%d 条封存的念头）\n" % len(vault))
    if lines:
        for l in lines[:20]:
            out.append("- %s ↔ %s　共享 %d 个词头：%s" %
                       (l["a"], l["b"], l["n"], "、".join(l["shared"])))
    elif len(vault) < 2:
        out.append("- 箱子里还不够两条，连不起来。")
    else:
        out.append("- 暂时没有共享 3 个以上词头的，还连不上。")

    text = "\n".join(out)

    if dry:
        print(text)
        print("\n（report 模式：没有写文件）")
        return

    # 追加到 contexts.md，不覆盖
    with open(OUT, "a", encoding="utf-8") as f:
        f.write("\n---\n\n" + text + "\n")
    print("巩固完了，写进 %s" % OUT)
    print(text)


if __name__ == "__main__":
    main()
