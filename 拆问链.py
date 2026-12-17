#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拆问链 · 机械版 v0.5（2026-12-15，零模型调用）

流程：题面 → 判槽位 → 第一跳搜 → 能答就停；不能答就挑桥/换问法再搜一跳 → 能答就停。
全部机械：正则 + 数据里长出来的扩展词 + 年份窗 + 「多猜几个候选、由填空的规则来砍」。

v0.5（20:0x）：
  1. 邻条：命中记录前后挨着的也一起看（秒级 ±120s、LoCoMo 同一会话 ±2 轮）。
     LoCoMo 类1 从 80.9% → 90.1%（254/282），题均查询 7.2 → 4.9。
  2. 桥更全：候选键 = 题面实体 + 桥 + 题面关系词（如 steak / accommodation）。
  3. 预算：先每个键试裸键，再按候选顺序展开；每键最多 6 个扩展词，整题默认 24 次查询。

v0.4 相对 v0.3 的三处改动（用户 18:36「嗯，你做吧」后做的三件）：
  1. 证据要齐（取消信）：找到值后，再找同 key 的取消/作废/修改信。
     值上带 status（cancelled / active）和 note_id；信放进 notes。
     总价题不能把作废的那笔当有效金额 —— 这一步只贴状态，不生造答案。
  2. 扩展词从数据里长，不再手写 SYN：
     · 关系词所在标签里的伴词（merchandise → order/college/collection…）
     · 桥 key 命中文档的标签短语（Glasgow → november / hotel reservation confirmation / bmvp 2024…）
     由这两类词给下一问，再拿「键+关系词」的门槛去砍。
  3. 库路径可换（load_db），能把同一套流程搬到 LoCoMo / 其它库上跑量。
"""
import importlib.util
import json
import os
import sys
import re
import collections
import datetime
import bisect

HERE = os.path.dirname(os.path.abspath(__file__))
MEM_PY = os.environ.get("DSH_MEMORY_CLI") or os.path.join(HERE, "memory.py")
DEFAULT_DB = os.environ.get("DSH_MEMORY_DB") or os.path.join(HERE, "memory_db.json")

# ── 运行时状态（load_db 填） ───────────────────────────────────────
mem = None
DB = {}          # id -> record
MEMLIST = []     # 原序
STATE = {}       # tags / tag_docs / word_docs
DB_PATH = ""
_NEIGH = {}      # id 索引：带秒的时间戳 / LoCoMo 的 Dn:m 组


def _clean_tag(t):
    t = str(t).strip().lower()
    if not t or len(t) < 3 or len(t) > 60:
        return ""
    if "entity" in t or '"type"' in t:
        return ""
    return t


HAN_RE = re.compile(r"[\u4e00-\u9fff]+")
CN_QSTOP = re.compile(
    r"什么时候|什么时间|什么|怎么样|怎么|怎样|哪里|哪个|哪一天|哪天|多少|几个|几次|为什么|如何|是否|"
    r"请问|帮我|我们|我的|你的|他的|她的|它的|关于|以及|有没有|是不是|能不能|可不可以|"
    r"[的了吗呢是在有和与及对把被给让向从到里内中上下来去]")
CN_STOP = set("什么时候 什么 怎么 怎样 哪里 哪个 哪天 多少 几个 为什么 如何 是否 请问 帮我 "
              "我们 我的 你的 关于 以及 有没有 是不是 这个 那个 这些 那些 一下 时候".split())


def _index_terms(text):
    """建索引用：英文词 + 中文二字片段，语言无关的通用项。"""
    low = str(text or "").lower()
    out = set(w for w in re.findall(r"[a-z]+", low) if len(w) > 2)
    for run in HAN_RE.findall(low):
        for i in range(len(run) - 1):
            out.add(run[i:i + 2])
    return out


def load_db(db_path, mempy=MEM_PY):
    """换库：读 records，建标签/词倒排；memory 模块也重新载入（它把 DB 路径固化在模块级）。"""
    global mem, DB, MEMLIST, STATE, DB_PATH, _NEIGH, _KEYDOC_CACHE
    DB_PATH = db_path
    os.environ["DSH_MEMORY_DB"] = db_path
    spec = importlib.util.spec_from_file_location("mem", mempy)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mem = mod
    data = json.load(open(db_path, encoding="utf-8"))
    MEMLIST = data.get("memories", []) if isinstance(data, dict) else data
    DB = {m["id"]: m for m in MEMLIST}
    tags = {}
    tag_docs = collections.defaultdict(set)
    word_docs = collections.defaultdict(set)
    meta_docs = collections.defaultdict(set)
    for m in MEMLIST:
        s = set()
        for t in (m.get("small_tags") or []):
            c = _clean_tag(t)
            if c:
                s.add(c)
        e = _clean_tag(m.get("entity"))
        if e and not e.startswith("{'"):
            s.add(e)
        tags[m["id"]] = s
        for t in s:
            tag_docs[t].add(m["id"])
        ws = _index_terms(m.get("text"))
        for t in s:
            ws |= _index_terms(t)
        for w in ws:
            word_docs[w].add(m["id"])
        for w in _index_terms(m.get("entity")) | set(w for t in s for w in _index_terms(t)):
            if len(w) > 2 or HAN_RE.search(w):
                meta_docs[w].add(m["id"])
    doc_tokens = {}
    vocab = set()
    for m in MEMLIST:
        wt = _index_terms(m.get("text"))
        doc_tokens[m["id"]] = wt
        vocab |= wt
    STATE = {"tags": tags, "tag_docs": tag_docs, "word_docs": word_docs, "meta_docs": meta_docs,
             "doc_tokens": doc_tokens, "vocab": vocab}
    _NEIGH = {"epochs": [], "groups": {}}
    _KEYDOC_CACHE = {}
    # 拆问链只读；库在 load_db 后不变，直接让 memory 用内存里这份，别每次搜索重读 14MB
    mod._read_unlocked = lambda: MEMLIST
    return mod


def _ensure_loaded():
    if mem is None:
        load_db(DEFAULT_DB)


# ── 题面解析 ───────────────────────────────────────────────────────
STOP = set("""the a an and or of to in on at for with by from is are was were be been being did do does
how much many what which where when who whom whose why this that these those i my me mine you your
it its as if but not no so than then there their them they we our us he she his her him about after
before over under between into during total in-total paid pay cost spend spent email subject content date
have has had having get got go went make made take took see saw look looked want wanted know knew
think thought say said tell told give gave use used find found feel felt leave left put mean keep
seem help talk turn start show hear play run move like live believe hold bring happen write provide
sit stand lose""".split())
MONTHS = set("january february march april may june july august september october november december".split())
PROPER = re.compile(r"\b(?:[A-Z][a-z]+|[A-Z]{2,})(?:[ \t]+(?:[A-Z][a-z]+|[A-Z]{2,})){0,3}\b")
GENERIC = {"On", "The", "At", "In", "A", "An", "This", "Your", "Date", "Subject", "Content", "From", "To",
           "Dear", "Hello", "I", "It", "Centre", "Reminder", "Order", "Update", "Guests", "Key", "You",
           "Please", "Note", "New", "Day", "July", "November", "August", "September", "October", "December",
           "Trip", "May", "June", "March", "April", "January", "February"}


def slot_type(q):
    ql = q.lower()
    if re.search(r"how much|total cost|price|cost|spend|paid|pay\b|worth|charge|多少钱|价格|花费|花了|费用|总价", ql) \
            and not re.search(r"how many|多少(个|次|条|位|人)", ql):
        return "money"
    if re.search(r"how many|how much time|number of|多少(个|次|条|位|人)", ql):
        return "count"
    if re.search(r"\bwhen\b|what date|what time|which (day|year|month)|什么时候|何时|哪天|哪一天|几号|哪年|几月", ql):
        return "date"
    if re.search(r"where|which (hotel|place|city|country|college|restaurant|town|venue)|in which|at which|哪里|在哪|哪个地方|哪个城市|什么地方", ql):
        return "place"
    return "text"


MONEY = re.compile(
    r"£\s?[\d,]+(?:\.\d+)?|[\d,]+(?:\.\d+)?\s?(?:GBP|pounds?|USD|EUR|dollars?|元|块|人民币)"
    r"|\$\s?[\d,]+(?:\.\d+)?|人民币\s?[\d,]+(?:\.\d+)?", re.I)
DATE = re.compile(
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{1,2},? \d{4}\b"
    r"|\b\d{4}-\d{2}-\d{2}\b"
    r"|\b\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{4}\b"
    r"|\d{4}年\d{1,2}月\d{1,2}日|\d{1,2}月\d{1,2}日", re.I)


def years_of(q):
    return sorted(set(re.findall(r"\b(20\d{2})\b", q)))


def content_words(q):
    ws = re.findall(r"[A-Za-z][A-Za-z'\-]+", q)
    return [w for w in ws if w.lower() not in STOP and len(w) > 2]


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def extract_values(text, slot):
    out = []
    pat = MONEY if slot == "money" else DATE if slot == "date" else None
    if not pat:
        return out
    for s in sentences(text):
        for m in pat.finditer(s):
            out.append((m.group(0).strip(), s))
    return out


def _toks(s):
    out = {w.lower() for w in re.findall(r"[A-Za-z]+", s) if len(w) > 2}
    for run in HAN_RE.findall(str(s or "")):
        for i in range(len(run) - 1):
            out.add(run[i:i + 2])
    return out


LEAD_NOISE = {"help", "tell", "show", "find", "give", "please", "recall", "remember", "saw", "seen",
              "during", "after", "before", "inside", "outside", "near", "today", "yesterday", "tomorrow",
              "can", "could", "would", "should", "may", "might", "must", "let", "my", "our"}


def entities_of(q):
    """题面里的专名短语；把句首/句尾带上的虚词剥掉（"During ECCV" → "ECCV"，"Help" 丢掉）"""
    ph = []
    for m in PROPER.finditer(q):
        toks = m.group(0).strip().split()
        while toks and (toks[0].lower() in STOP or toks[0].lower() in LEAD_NOISE):
            toks.pop(0)
        while toks and (toks[-1].lower() in STOP or toks[-1].lower() in LEAD_NOISE):
            toks.pop()
        p = " ".join(toks)
        if not p or p.lower() in STOP or len(p) < 3 or p in GENERIC:
            continue
        if p not in ph:
            ph.append(p)
    return ph


def relation_words(q, ents=None):
    """题面的关系词：英文内容词 + 中文去疑问词后的片段，去掉实体和月份"""
    if ents is None:
        ents = entities_of(q)
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z\-]+", q):
        wl = w.lower()
        if wl in STOP or wl in MONTHS or len(wl) < 3:
            continue
        if any(wl in e.lower() for e in ents):
            continue
        if wl not in out:
            out.append(wl)
    for run in HAN_RE.findall(q):
        cleaned = CN_QSTOP.sub(" ", run)
        for chunk in cleaned.split():
            if len(chunk) < 2:
                continue
            if any(chunk in e for e in ents):
                continue
            if chunk not in out:
                out.append(chunk)
            for i in range(len(chunk) - 1):
                bg = chunk[i:i + 2]
                if bg not in out:
                    out.append(bg)
    return out


def generic_anchors(q, hits, topn=4):
    """通用锚点：不靠大写/英文，从"查询 ∩ 当前命中记录"里找最像键的片段。
    英文按词、中文按 2~6 字片段；只看库里有、且在当前 top 命中里反复出现的。
    大写专名（entities_of）只是其中一个来源；这里负责兜住它漏掉的情况。"""
    _ensure_loaded()
    docs = []
    for h in (hits or [])[:8]:
        m = DB.get(h.get("id"))
        if not m:
            continue
        hay = (str(m.get("text") or "") + " " + str(m.get("entity") or "") + " "
               + " ".join(str(x) for x in (m.get("small_tags") or []))).lower()
        docs.append(hay)
    if not docs:
        return []
    cands = {}
    for w in re.findall(r"[A-Za-z][A-Za-z0-9.\-]+", q):
        wl = w.lower()
        if len(wl) >= 3 and wl not in STOP and wl not in MONTHS:
            cands[wl] = w
    for run in HAN_RE.findall(q):
        if len(run) < 2:
            continue
        for L in range(2, min(6, len(run)) + 1):
            for i in range(0, len(run) - L + 1):
                sub = run[i:i + L]
                if sub in CN_STOP or CN_QSTOP.search(sub):
                    continue
                if any(ch in "的了吗呢是在有和与及对把被给让向从到里内中上下来去" for ch in sub):
                    continue
                cands[sub] = sub
    scored = []
    for key, disp in cands.items():
        k = key.lower()
        sc, cnt = 0.0, 0
        for r, hay in enumerate(docs):
            if k in hay:
                sc += 1.0 / (r + 1)
                cnt += 1
        if cnt:
            scored.append((sc + 0.02 * min(len(k), 6), cnt, k, disp))
    scored.sort(key=lambda x: (-x[0], -x[1], -len(x[2])))
    out = []
    for _, _, k, disp in scored:
        if any(k in s.lower() or s.lower() in k for s in out):
            continue
        out.append(disp)
        if len(out) >= topn:
            break
    return out


# ── 数据里长出来的扩展词 ───────────────────────────────────────────
_KEYDOC_CACHE = {}


def _key_docs(key):
    """含 key 的文档（text/entity/subject/tags 任一）；逐词取交集"""
    _ensure_loaded()
    key = str(key or "").strip()
    if not key:
        return set()
    if HAN_RE.search(key):
        if key in _KEYDOC_CACHE:
            return _KEYDOC_CACHE[key]
        k = key.lower()
        out = set()
        for m in MEMLIST:
            hay = (str(m.get("text") or "") + " " + str(m.get("entity") or "") + " "
                   + str(m.get("subject") or "") + " "
                   + " ".join(str(x) for x in (m.get("small_tags") or []))).lower()
            if k in hay:
                out.add(m["id"])
        _KEYDOC_CACHE[key] = out
        return out
    kl = [w.lower() for w in re.findall(r"[A-Za-z]+", key) if len(w) > 1]
    if not kl:
        return set()
    sets = []
    for w in kl:
        s = set(STATE["word_docs"].get(w, set()))
        for m in MEMLIST:
            if w in str(m.get("subject") or "").lower():
                s.add(m["id"])
        sets.append(s)
    return set.intersection(*sets) if sets else set()


_FUZZY_CACHE = {}


def _ed1(a, b):
    if abs(len(a) - len(b)) > 1:
        return False
    if a == b:
        return True
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b) if x != y) == 1
    if len(a) > len(b):
        a, b = b, a
    i = j = 0
    skipped = False
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        elif skipped:
            return False
        else:
            skipped = True
            j += 1
    return True


def _fuzzy(w):
    if w in _FUZZY_CACHE:
        return _FUZZY_CACHE[w]
    _ensure_loaded()
    voc = STATE.get("vocab") or set()
    out = [v for v in voc if len(v) >= 5 and v != w and _ed1(w, v)]
    out.sort(key=lambda v: (-len(v), v))
    _FUZZY_CACHE[w] = out[:3]
    return _FUZZY_CACHE[w]


def expansion_candidates(q, key, ents=None, max_rel=3, max_phrase=12):
    """下一跳扩展词。来源有两类（都从库里的标签短语长，不手写同义词）：
      A. 关系词所在的标签短语里，陪它出现的词（merchandise → order/college/collection）
      B. 桥 key 命中的文档的标签短语（Glasgow → november / hotel reservation confirmation）
    """
    _ensure_loaded()
    ents = ents if ents is not None else entities_of(q)
    rels = relation_words(q, ents)
    kl = _index_terms(key)
    rels = [w for w in rels if w not in kl]
    qwords = _index_terms(q)
    out = []
    seen = set()

    # A：关系词所在标签的伴词
    comp = collections.Counter()
    for w in rels:
        for t, ids in STATE["tag_docs"].items():
            if w in t.split() or w == t or (HAN_RE.search(w) and w in t):
                for x in t.split():
                    if x != w and x not in STOP and len(x) > 2 and x not in rels and x not in kl:
                        comp[x] += len(ids)
    for x, _ in comp.most_common(max_rel):
        if x not in seen:
            seen.add(x)
            out.append(x)

    # B：桥 key 命中文档的标签短语（去掉头和尾的虚词；整句就是 key 的不要）
    phr = collections.Counter()
    for i in _key_docs(key):
        for t in STATE["tags"].get(i, ()):
            ws = [w for w in t.split() if w]
            while ws and ws[0] in STOP:
                ws.pop(0)
            while ws and ws[-1] in STOP:
                ws.pop()
            if not ws or len(" ".join(ws)) < 4:
                continue
            t2 = " ".join(ws)
            if set(ws) <= kl:
                continue
            phr[t2] += 1
    for t, _ in phr.most_common(max_phrase):
        if t not in seen:
            seen.add(t)
            out.append(t)

    # D：库词表里的词干/形态变体（research → researching；paint → painted/painting）
    voc = STATE.get("vocab") or set()
    for w in rels:
        if len(w) < 4:
            continue
        stem = w[:max(4, len(w) - 2)]
        vs = [v for v in voc if v != w and len(v) > 2 and (v.startswith(stem) or w.startswith(v[:4]))]
        vs.sort(key=lambda v: (-len(v), v))
        for v in vs[:4]:
            if v not in seen:
                seen.add(v)
                out.append(v)

    # E：关系词在正文里的共现邻居（取前几个，按出现次数）
    for w in rels:
        ids = STATE["word_docs"].get(w, set())
        c = collections.Counter()
        for i in ids:
            for x in STATE["doc_tokens"].get(i, ()):
                if x != w and x not in STOP and len(x) > 3:
                    c[x] += 1
        for x, _ in c.most_common(6):
            if x not in seen:
                seen.add(x)
                out.append(x)

    # F：容得下一个词错（编辑距离 1 的库词；engineeing → engineering）
    global _FUZZY_CACHE
    for w in rels:
        if len(w) < 5:
            continue
        for v in _fuzzy(w):
            if v not in seen and v not in kl and v not in qwords:
                seen.add(v)
                out.append(v)

    # C：槽位通用扩展（与题无关，按问法类型）
    SLOT_EXPAND = {"money": ["total cost", "cost"], "date": ["date"], "place": ["location"]}
    for t in SLOT_EXPAND.get(slot_type(q), []):
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def next_queries(key, q, limit=12):
    """给一个键（桥/实体），先试裸键，再出「键+扩展词」的候选问法"""
    out = [key]
    for c in expansion_candidates(q, key):
        nq = f"{key} {c}"
        if nq not in out:
            out.append(nq)
        if len(out) >= limit:
            break
    return out


# ── 证据齐不齐：取消/作废/修改信 ───────────────────────────────────
MONTH_NUM = {m[:3]: i for i, m in enumerate(
    "january february march april may june july august september october november december".split(), 1)}
MON = r"jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
SPAN_RE = re.compile(
    r"\b(%s)[a-z]*\.?\s+(\d{1,2})(?:\s*,?\s*\d{4})?"
    r"(?:\s*(?:-|–|—|to|until)\s*(?:(%s)[a-z]*\.?\s+)?(\d{1,2}))?" % (MON, MON), re.I)


def stay_spans(text):
    """住宿/行程的日期跨度：'November 24-27' / 'November 24 to November 28, 2024' → (月,日,月,日) 集合"""
    out = set()
    for mm in SPAN_RE.finditer(str(text or "")):
        m1 = MONTH_NUM[mm.group(1)[:3].lower()]
        d1 = int(mm.group(2))
        if mm.group(4):
            m2 = MONTH_NUM[(mm.group(3) or mm.group(1))[:3].lower()]
            d2 = int(mm.group(4))
        else:
            m2, d2 = m1, d1
        if (m1, d1) <= (m2, d2):
            out.add((m1, d1, m2, d2))
    return out


def main_spans(text):
    """多日行程跨度优先；没有多日跨度才退回单日（避免『Nov 24』单日误配到 24-28 那笔）"""
    sp = stay_spans(text)
    multi = {x for x in sp if x[0:2] != x[2:4]}
    return multi or sp


def _is_cancel_doc(m):
    """真的是取消/作废信，而不是确认信里那句『For changes or cancellations, contact…』"""
    head = (str(m.get("subject") or "") + " " + str(m.get("entity") or "")).lower()
    if "cancel" in head:
        return True
    t = str(m.get("text") or "").lower()
    if re.search(r"\b(has been|have been|was|is|were)\s+cancel", t):
        return True
    if re.search(r"cancell?ation\s+of\s+(a |the )?(hotel )?reservation", t):
        return True
    return False


def attach_status(found, keys, years):
    """给值贴状态：找到同 key 的取消信，且行程日期对上 → cancelled。
    取消/作废/改期信一律放进 notes（哪怕没配上某个值），供答题层判总价。
    """
    _ensure_loaded()
    if not found:
        return []
    key_toks = set()
    for k in (keys or []):
        key_toks |= _toks(k)
    notes = []
    for m in MEMLIST:
        if not _is_cancel_doc(m):
            continue
        ts = str(m.get("timestamp") or "")
        if years and ts[:4] not in years:
            continue
        hay = (str(m.get("text") or "") + " " + str(m.get("entity") or "") + " "
               + " ".join(str(x) for x in (m.get("small_tags") or []))).lower()
        if key_toks and not any(k in hay for k in key_toks):
            continue
        spans = main_spans(m.get("text") or "")
        hit_ids = []
        for f in found:
            rec = DB.get(f["id"])
            if not rec:
                continue
            rspans = main_spans(rec.get("text") or "")
            if spans & rspans:
                f["status"] = "cancelled"
                f["note_id"] = m["id"]
                hit_ids.append(f["id"])
        if hit_ids or spans:
            notes.append({
                "id": m["id"], "ts": ts, "kind": "cancellation",
                "text": str(m.get("text") or "")[:220],
                "spans": sorted(spans), "matched": hit_ids,
            })
    return notes


_SPEC_CACHE = {}


# ── 选值 ───────────────────────────────────────────────────────────
def _meta_toks(m):
    return _toks(str(m.get("entity") or "") + " " + " ".join(str(x) for x in (m.get("small_tags") or [])))


def relation_spec(q, keys):
    """关系门用的词表（全是数据里长的，没有手写 SYN）：
      1) 题面关系词本身
      2) 标签里和关系词同现的伴词（count>=2；merchandise → order/college/collection…）
      3) 「正文含关系词」的记录，其元数据（entity/small_tags）里 lift>=6 且 count>=2 的词
         （accommodation → hotel/reservation/stay/room…）
    判断时看**值所在记录的元数据**有没有这些词：比看正文稳，不会被『Hilton 的 taxi 收据』骗。
    """
    _ensure_loaded()
    ck = (q, tuple(keys))
    if ck in _SPEC_CACHE:
        return _SPEC_CACHE[ck]
    ents = entities_of(q)
    rels = relation_words(q, ents)
    qwords = set(w.lower() for w in re.findall(r"[A-Za-z]+", q))
    kl = set()
    for k in keys:
        kl |= _toks(k)
    vocab = set(rels)
    for w in rels:
        for t, ids in STATE["tag_docs"].items():
            if (w in t.split()) or w == t:
                if len(ids) < 2:
                    continue
                for x in t.split():
                    if x != w and x not in STOP and len(x) > 2 and x not in kl and x not in qwords:
                        vocab.add(x)
    N = len(MEMLIST) or 1
    for w in rels:
        rdocs = [m for m in MEMLIST if w in str(m.get("text") or "").lower()]
        n = len(rdocs)
        if not n:
            continue
        co = collections.Counter()
        for m in rdocs:
            for x in _meta_toks(m):
                co[x] += 1
        for x, c in co.items():
            if c < 2 or len(x) < 3 or x in STOP or x in kl or x in qwords:
                continue
            df = len(STATE["meta_docs"].get(x, ())) or 1
            lift = (c / n) / (df / N)
            if lift >= 6:
                vocab.add(x)
    _SPEC_CACHE[ck] = {"hard": vocab}
    return _SPEC_CACHE[ck]


def relation_match(rec, sent, spec):
    """值所在记录的元数据/标签里，有没有关系词表里的词"""
    mtok = _meta_toks(rec)
    return bool(spec["hard"] & mtok)


def pick_answers(hits, slot, years, q, keys, spec):
    _ensure_loaded()
    found = []
    ktoks = set()
    for k in keys:
        ktoks |= _toks(k)
    for h in hits:
        m = DB.get(h["id"])
        if not m:
            continue
        ts = str(m.get("timestamp") or m.get("ts") or "")
        if years and ts[:4] not in years:
            continue
        lowdoc = str(m.get("text", "")).lower()
        dtoks = _toks(lowdoc)
        if ktoks and not (ktoks & dtoks):
            continue
        for val, sent in extract_values(m.get("text", ""), slot):
            if not relation_match(m, sent, spec):
                continue
            low = sent.lower()
            if slot == "money" and not re.search(r"cost|price|paid|pay|total|rate|order|£|gbp|fee|charge|spent|元|块|人民币|费用|价格|花了|花费", low):
                continue
            role = "amount"
            if re.search(r"\brates?\s+vary", low):
                role = "range"
            elif "per night" in low:
                role = "per_night"
            found.append({"id": h["id"], "ts": ts, "val": val, "sent": sent[:150],
                          "role": role, "status": "active"})
    return found


# ── 桥 ─────────────────────────────────────────────────────────────
def bridge_candidates(hits, q, topn=5):
    """从 top-n 里挑专名短语（题面没有的）；只认那些和题面实体出现在同一篇里的段"""
    _ensure_loaded()
    ents = [e.lower() for e in entities_of(q)]
    cnt = {}
    for r, h in enumerate(hits[:topn]):
        m = DB.get(h["id"])
        if not m:
            continue
        txt = str(m.get("text", ""))
        low = txt.lower()
        if ents and not any(e.split()[0] in low for e in ents):
            continue
        for mm in PROPER.finditer(txt):
            p = mm.group(0).strip()
            if p in GENERIC or len(p) < 4 or p.lower() in q.lower():
                continue
            cnt[p] = cnt.get(p, 0) + 1.0 / (r + 1)
    return [w for w, _ in sorted(cnt.items(), key=lambda x: -x[1])]


# ── 邻条：同一件事的相邻记录 ──────────────────────────────────────
def _rec_epoch(m):
    """能拿到秒级时间就返回 epoch；只有日期的（LoCoMo）返回 None"""
    ts = str(m.get("timestamp") or m.get("ts") or "")
    mm = re.match(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?", ts)
    if mm:
        y, mo, d, hh, mi, ss = (int(x or 0) for x in mm.groups())
        try:
            return datetime.datetime(y, mo, d, hh, mi, ss).timestamp()
        except ValueError:
            return None
    mm = re.search(r"_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})", str(m.get("id") or ""))
    if mm:
        y, mo, d, hh, mi, ss = (int(x) for x in mm.groups())
        try:
            return datetime.datetime(y, mo, d, hh, mi, ss).timestamp()
        except ValueError:
            return None
    return None


def _neigh_index():
    """按需建一次索引：带秒的按时间排；Dn:m 的按会话分组"""
    _ensure_loaded()
    if _NEIGH.get("epochs") or _NEIGH.get("groups"):
        return _NEIGH
    epochs = []
    groups = collections.defaultdict(list)
    for m in MEMLIST:
        mid = str(m.get("id") or "")
        mm = re.match(r"^D(\d+):(\d+)$", mid)
        if mm:
            groups[mm.group(1)].append((int(mm.group(2)), mid))
            continue
        e = _rec_epoch(m)
        if e is not None:
            epochs.append((e, mid))
    epochs.sort()
    for k in groups:
        groups[k].sort()
    _NEIGH["epochs"] = epochs
    _NEIGH["groups"] = groups
    return _NEIGH


def neighbors_of(hits, years=None, radius=120, span=2, max_per_hit=4, max_extra=10):
    """把命中记录前后挨着的记录也拉进来。
    秒级库：同一时间窗（默认 ±120 秒）内最近的几条；对话库：同一会话里前后各 span 条。
    LoCoMo 的日期是 'Dn:m' 对话轮，邻条就是同一段对话里相邻的轮次。"""
    _ensure_loaded()
    idx = _neigh_index()
    direct = {str(h["id"]) for h in hits}
    extra = []
    for h in hits:
        mid = str(h["id"])
        m = DB.get(mid)
        if not m:
            continue
        cands = []
        mm = re.match(r"^D(\d+):(\d+)$", mid)
        if mm:
            grp = idx["groups"].get(mm.group(1), [])
            me = int(mm.group(2))
            for n, nid in grp:
                if n != me and abs(n - me) <= span:
                    cands.append((abs(n - me), nid))
        else:
            e = _rec_epoch(m)
            if e is not None:
                eps = idx["epochs"]
                lo = bisect.bisect_left(eps, (e - radius, ""))
                hi = bisect.bisect_right(eps, (e + radius, "\uffff"))
                for ee, nid in eps[lo:hi]:
                    if nid != mid:
                        cands.append((abs(ee - e), nid))
        cands.sort(key=lambda x: x[0])
        got = 0
        for dist, nid in cands:
            if got >= max_per_hit:
                break
            if nid in direct or any(x[1] == nid for x in extra):
                continue
            nm = DB.get(nid)
            if not nm:
                continue
            if years and str(nm.get("timestamp") or nm.get("ts") or "")[:4] not in years:
                continue
            extra.append((dist, nid))
            got += 1
    extra.sort(key=lambda x: x[0])
    out = list(hits)
    for _, nid in extra[:max_extra]:
        nm = DB.get(nid)
        out.append({"id": nid, "ts": nm.get("timestamp") or nm.get("ts") or "",
                    "text": nm.get("text") or "", "neighbor": True})
    return out


def search(q, years, strict=None, only=None, with_neighbors=False):
    _ensure_loaded()
    kw = {"query": q, "limit": 10}
    if strict is not None:
        kw["strict"] = strict
    if only:
        kw["only"] = list(only)
    if years:
        kw["start"] = f"{years[0]}-01-01"
        kw["end"] = f"{years[-1]}-12-31"
    r, n = mem.search_curated(kw)
    if with_neighbors:
        r = neighbors_of(r, years=years)
    return r, n


def _answer_pack(q, hits, keys, slot, years, show=False, tag="第 2 跳", spec=None):
    """从一组命中里挑值 + 贴状态；能答就返回 (ans, notes)"""
    if spec is None:
        spec = relation_spec(q, keys)
    ans = pick_answers(hits, slot, years, q, keys, spec)
    if not ans:
        return [], []
    notes = attach_status(ans, keys, years)
    if show:
        for a in ans[:8]:
            extra = ""
            if a["status"] == "cancelled":
                extra = f"  ⚠已取消(见 {a['note_id']})"
            print(f"   {a['val']}  [{a['id']}]  role={a['role']}  «{a['sent'][:100]}»{extra}")
        for nt in notes:
            print(f"   [note:{nt['kind']}] {nt['id']}  {nt['text'][:110]}")
    return ans, notes


def key_candidates(q, hits, ents=None, limit=5):
    """候选键：题面锚点（专名/通用锚点）优先，再桥，再关系词；大小写去重。"""
    ents = entities_of(q) if ents is None else ents
    rels = relation_words(q, ents)
    gen = generic_anchors(q, hits)
    if ents:
        rl = {w.lower() for w in rels}
        el = [e.lower() for e in ents]
        gen = [g for g in gen if g.lower() not in rl
               and not any(g.lower() in e or e in g.lower() for e in el)]
    bridge = [] if HAN_RE.search(q) else bridge_candidates(hits, q)[:2]
    out, seen = [], set()
    for w in ents + gen[:2] + bridge + rels[:2]:
        wl = w.lower()
        if wl in seen:
            continue
        seen.add(wl)
        out.append(w)
        if len(out) >= limit:
            break
    return out


def run(q, show=True, max_hops=2, query_budget=24):
    _ensure_loaded()
    years = years_of(q)
    slot = slot_type(q)
    if show:
        print("\n" + "=" * 72)
        print("题：", q)
        print("槽位：", slot, " 年份：", years or "-", " 题面实体：", entities_of(q))
    ents = entities_of(q)
    r, n = search(q, years, with_neighbors=True)
    if show:
        print(f"\n第 1 跳：原题 → {n} 条")
        for x in r[:5]:
            print("   ", x["id"], str(x.get("ts", ""))[:10], str(x["text"])[:70].replace("\n", " "))
    spec1 = relation_spec(q, ents)
    ans, notes = _answer_pack(q, r, ents, slot, years, show=show, spec=spec1)
    if ans:
        if show:
            print("→ 第 1 跳就能答：")
        return {"q": q, "hop": 1, "found": ans, "notes": notes, "queries": [q],
                "evidence": [{"id": x["id"], "ts": x.get("ts", ""), "text": str(x.get("text", ""))[:400]}
                             for x in r[:8]]}

    if show:
        print("→ 第 1 跳不能答，找桥/换问法")
    keys = key_candidates(q, r, ents=ents)
    if show:
        print("   候选键：", keys)
    tried = []
    # 先让每个候选键都试裸键，再按候选顺序逐个展开：裸键便宜，先全试一遍
    # 每个键最多展开 6 个扩展词：别让一个键/一个桥吃光整题预算
    qlists = [(k, next_queries(k, q)[:7]) for k in keys]
    ordered = [(k, qs[0]) for k, qs in qlists]
    for k, qs in qlists:
        for nq in qs[1:]:
            ordered.append((k, nq))
    evid, evid_seen = [], set()
    def _add_ev(rows, k=4):
        pick = list(rows[:k]) + [x for x in rows[k:] if x.get("neighbor")]
        for x in pick:
            if x["id"] in evid_seen:
                continue
            evid_seen.add(x["id"])
            evid.append({"id": x["id"], "ts": x.get("ts", ""),
                         "text": str(x.get("text", ""))[:400]})
    _add_ev(r, 4)
    for k, nq in ordered:
        if len(tried) >= query_budget - 1:
            break
        spec2 = relation_spec(q, [k])
        only = _key_docs(k)
        tried.append(nq)
        r2, n2 = search(nq, years, only=only, with_neighbors=True)
        _add_ev(r2, 2)
        a2, nts = _answer_pack(q, r2, [k], slot, years, show=show, tag="第 2 跳", spec=spec2)
        if a2:
            if show:
                print(f"\n第 2 跳：{nq!r} → {n2} 条  ✓ 能答")
                for x in r2[:5]:
                    print("   ", x["id"], str(x.get("ts", ""))[:10], str(x["text"])[:70].replace("\n", " "))
                print("   找到值：")
                _answer_pack(q, r2, [k], slot, years, show=True, spec=spec2)
            return {"q": q, "hop": 2, "found": a2, "notes": nts, "queries": tried,
                    "evidence": evid[:12]}
    if show:
        print(f"\n第 2 跳 {len(tried)} 个问法都没填上：")
        print("   ", tried)
        print("结果：没填上")
    return {"q": q, "hop": 2, "found": [], "notes": [], "queries": tried,
            "evidence": evid[:12]}


# ── 小工具：把一行结果打出来（外部脚本复用） ───────────────────────
def brief(res):
    return {"q": res["q"], "hop": res.get("hop"), "queries": res.get("queries", []),
            "found": [{"id": a["id"], "val": a["val"], "status": a.get("status"),
                       "role": a.get("role"), "note_id": a.get("note_id")} for a in res.get("found", [])],
            "notes": [{"id": nt["id"], "kind": nt["kind"], "matched": nt["matched"]} for nt in res.get("notes", [])]}


if __name__ == "__main__":
    if len(sys.argv) > 1:
        load_db(DEFAULT_DB)
        run(" ".join(sys.argv[1:]))
    else:
        print("拆问链：由 memory.py 的 recall(deep=true) 调用；也可独立运行：")
        print("  DSH_MEMORY_DB=你的库 python3 拆问链.py 你的问题")
