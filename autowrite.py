#!/usr/bin/env python3
"""autowrite.py —— 从原始库里抽「长期模式」，自动写进正式库。

为什么有这个东西
  正式库的写入一直是"我每轮自己想起来才写"，于是库里全是正在做的项目，
  生活、作息、习惯这些没人提醒就永远进不去。这个脚本补的就是这一段：
  它不问我、不花我的上下文，只做统计，把看得见的模式写成一条记忆。

铁律（写死在代码里，不是口头约定）
  1. 零模型调用。只跑计数和阈值，不"理解"任何一句话。
  2. 只读 raw 库（插件自己 capture 的），不碰 session 日志、不读别的 App。
  3. 只输出结论，不输出原文。跑一次只打印一行，不往我的上下文里灌东西。
  4. 一次最多写 1 条；同类结论没实质变化就跳过；有 PAUSE 文件就整只停摆。

用法
  python3 autowrite.py --dry-run      # 只看它会写什么（不落库）
  python3 autowrite.py                # 真写
"""

import collections
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import memory as M  # noqa: E402  复用它的锁、去重、词表、时区

STATE_FILE = os.path.join(HERE, "autowrite_state.json")
LOG_FILE = os.path.join(HERE, "autowrite.log")

NIGHT_START, NIGHT_END = 23, 6      # 夜间窗口：23:00–05:59
MIN_USER_TURNS = 40                  # 样本太少不下结论
NIGHT_SHARE = 0.40                   # 夜间占比达到这个线才算"以夜间为主"
PEAK_MIN = 3                         # 峰值那个小时至少这么多条
TAG_DAYS = 3                         # 同一话题跨几个不同日子才算"反复"
SKIP_TAGS = {"记忆", "测试", "日志", "原文"}   # 泛词，反复出现也说明不了什么


# ── 状态 ──────────────────────────────────────────────────────────

def _load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"written": {}}


def _save_state(st):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _log(line):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(M.now_str() + " " + line + "\n")
    except Exception:
        pass


def _days_since(ts):
    t = M.parse_time(ts)
    if not t:
        return 1e9
    return (M._now().replace(tzinfo=None) - t).total_seconds() / 86400.0


# ── 取数：只用时间戳和角色，正文只在统计里过一遍，不落任何输出 ──

def collect():
    users = []
    for r in M._iter_raw():
        ts = str(r.get("ts") or "")
        if len(ts) < 16:
            continue
        if r.get("role") == "user":
            users.append(r)
    return users


# ── 规则 1：作息 ─────────────────────────────────────────────────

def rule_sleep(users):
    n = len(users)
    if n < MIN_USER_TURNS:
        return None
    hours = collections.Counter(int(r["ts"][11:13]) for r in users)
    night = sum(v for h, v in hours.items() if h >= NIGHT_START or h < NIGHT_END)
    share = night / float(n)
    if share < NIGHT_SHARE:
        return None
    peak, peak_n = hours.most_common(1)[0]
    if peak_n < PEAK_MIN:
        return None
    days = len({r["ts"][:10] for r in users})
    pct = int(round(share * 100))
    span = "%d天" % days if days > 1 else "当天"
    text = ("主人以夜间活动为主：近%s的%d 条发言里 %d%% 落在 %02d:00–%02d:00，"
            "峰值在 %02d:00（%d 条），白天基本不出现"
            % (span, n, pct, NIGHT_START, NIGHT_END, peak, peak_n))
    return {
        "rule": "sleep",
        "gap_days": 14,
        "evidence": {"n": n, "pct": pct, "peak": peak},
        "event": {
            "text": text,
            "entity": "主人",
            "subject": "作息",
            "big_tag": "AI人设",
            "tags": ["作息"],
            "kind": "state",
            "arousal": 0.3,
        },
    }


# ── 规则 2：反复出现的话题 ───────────────────────────────────────

def rule_topics(users):
    vocab = M._load_vocab()
    words = []
    seen = set()
    for big, entry in vocab.items():
        for t in entry.get("tags") or []:
            if t in SKIP_TAGS or t in seen:
                continue
            seen.add(t)
            words.append((big, t))
    days = collections.defaultdict(set)
    for r in users:
        txt = str(r.get("text") or "")
        for big, t in words:
            if t in txt:
                days[(big, t)].add(r["ts"][:10])
    best = None
    for key, ds in days.items():
        if len(ds) < TAG_DAYS:
            continue
        if best is None or len(ds) > len(best[1]):
            best = (key, ds)
    if not best:
        return None
    (big, t), ds = best
    return {
        "rule": "topic:%s" % t,
        "gap_days": 30,
        "evidence": {"tag": t, "days": len(ds)},
        "event": {
            "text": "「%s」是反复出现的话题：%d 个不同日子里都提到过" % (t, len(ds)),
            "entity": t,
            "subject": t,
            "big_tag": big,
            "tags": ["反复出现"],
            "kind": "event",
            "arousal": 0.2,
        },
    }


# ── 判断是否值得写 ───────────────────────────────────────────────

def _latest_state(subject):
    db = M._read_unlocked()
    cands = [m for m in db if str(m.get("subject") or "") == subject
             and (m.get("kind") or "event") == "state"]
    if not cands:
        return None
    cands.sort(key=lambda m: str(m.get("timestamp") or ""))
    return cands[-1]


def _materially_same(cand, old):
    """结论没变就别再写一条 —— 状态类每两周复读一遍是纯噪音。"""
    if cand["rule"] != "sleep" or not old:
        return False
    ev = cand["evidence"]
    txt = str(old.get("text") or "")
    m = re.search(r"(\d+)%", txt)
    mp = re.search(r"峰值在 (\d+):00", txt)
    if not m or not mp:
        return False
    same_pct = abs(int(m.group(1)) - ev["pct"]) <= 10
    same_peak = abs(int(mp.group(1)) - ev["peak"]) <= 1
    return same_pct and same_peak


def candidates():
    users = collect()
    if not users:
        return []
    return [c for c in (rule_sleep(users), rule_topics(users)) if c]


# ── 主流程 ───────────────────────────────────────────────────────

def main():
    dry = "--dry-run" in sys.argv
    if M._paused():
        print("PAUSE 文件存在，整只不动。")
        return 0

    st = _load_state()
    written = st.get("written") or {}

    picked = []
    for c in candidates():
        rec = written.get(c["rule"]) or {}
        if rec.get("at") and _days_since(rec["at"]) < c["gap_days"]:
            continue
        if c["rule"] == "sleep" and _materially_same(c, _latest_state("作息")):
            continue
        picked.append(c)
        if len(picked) >= 1:      # 一次最多一条
            break

    if not picked:
        if "--verbose" in sys.argv:
            print("没有值得写的（样本不足 / 结论未变 / 冷却期内）。")
        return 0

    c = picked[0]
    ev = dict(c["event"])
    ev["timestamp"] = M.now_str()

    if dry:
        print("[dry-run] %s → %s" % (c["rule"], ev["text"]))
        return 0

    res = M.save({"events": [ev]})
    if res.get("added"):
        mid = (res.get("ids") or [""])[0]
        written[c["rule"]] = {"at": M.now_str(), "id": mid}
        _log("rule=%s action=write id=%s pct=%s" % (c["rule"], mid, c["evidence"].get("pct", "")))
        print("写入 1 条（%s）：%s" % (c["rule"], ev["text"]))
    else:
        written[c["rule"]] = {"at": M.now_str(), "id": "", "dup": True}
        _log("rule=%s action=skip-dup" % c["rule"])
        print("被判重复，跳过（%s）。" % c["rule"])
    st["written"] = written
    st["last_run"] = M.now_str()
    _save_state(st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
