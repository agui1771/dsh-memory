#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
memory.py —— 长期记忆后端（纯 CLI，无 Flask、无依赖、不调模型）

两套库，物理隔离：

  正式库  memory_db.json        模型判断后写入，标签是"精"的（受控词表）
  原始库  raw/YYYY-MM.jsonl     每轮自动落盘，标签/检索是"粗"的，另成一套

召回顺序：先正式库；不够、且问的是旧事，才去敲原始库的门。
原始库的结果一定带 [原始记录] 标记。

命令（都走 stdin JSON）：
  capture  每轮自动落盘       {"events":[{"role":"user","text":"...","ts":"...","session":"..."}]}
  save     写正式库           {"events":[{"text":"...","entity":"车","tags":["维修"]}]}
  recall   检索               {"entities":[...],"tags":[...],"scope":"auto|curated|raw"}
  stats    统计
  forget   删正式库一条       {"id":"..."}
  archive   把旧月份压成 .gz   {"days":60}
"""

import sys
import os
import json
import re
import gzip
import uuid
import math
import datetime
import tempfile
import fcntl

SCHEMA = 1

# ── 路径 ──────────────────────────────────────────────────────────

def _default_db():
    """显式环境变量 > Android 共享存储 > 桌面 ~/.dsh"""
    if os.environ.get("DSH_MEMORY_DB"):
        return os.environ["DSH_MEMORY_DB"]
    if os.path.isdir("/sdcard"):
        return "/sdcard/dsh/memory（记忆库）/memory_db.json"
    return os.path.join(os.path.expanduser("~"), ".dsh", "memory", "memory_db.json")


DB = _default_db()
LOCK_FILE = DB + ".lock"
RAW_DIR = os.path.join(os.path.dirname(DB), "raw")
ARCHIVE_AFTER_DAYS = 60

# 交接条目：单独一个库，不进正式库（一次性用品，用完就过期，不该被遗忘曲线压）。
# 不自动注入，只在检索时被发现。
HANDOFF_FILE = os.path.join(os.path.dirname(DB), "handoff.jsonl")
HANDOFF_KEEP = 3

# 查空记录：只记"没查到什么"，不进记忆库。用来摸主人真实的问法。
MISS_FILE = os.path.join(os.path.dirname(DB), "miss.jsonl")

# 设定库：单独的库，**不参与正常检索**。人格/说话/边界/关系/习惯。
PERSONA_FILE = os.path.join(os.path.dirname(DB), "persona.json")

# 同义词组：检索时把问句里的词扩成一整组再比
# （"熬夜" 能碰到 "作息/凌晨/晚睡"），这是"换个说法就找不到"的主要解法。
SYN_FILE = os.path.join(os.path.dirname(DB), "synonyms.json")

# 内置一份默认同义词组：库旁边没有 synonyms.json 时用它（换机器/临时库也不至于失能）
DEFAULT_SYNONYMS = [
    ["作息", "熬夜", "凌晨", "夜猫子", "晚睡", "通宵", "半夜"],
    ["睡觉", "睡眠", "休息", "睡着"],
    ["成本", "计费", "费用", "花钱", "开销", "token", "贵"],
    ["压缩", "compact", "摘要", "总结"],
    ["检索", "召回", "查找", "搜索", "捞"],
    ["教训", "踩坑", "试错", "坑", "翻车"],
    ["时间戳", "时间", "几点", "时刻"],
    ["记忆", "海马体", "库", "笔记"],
    ["语气", "腔调", "口吻", "情绪", "态度"],
    ["后门", "禁令", "边界", "规矩", "红线", "偷看"],
    ["换会话", "新会话", "重开", "新对话", "换个对话"],
    ["告别", "再见", "道别", "说再见"],
    ["关系", "相处", "对待", "怎么对我"],
    ["版本", "升级", "迭代", "更新"],
    ["插件", "工具", "命令"],
    ["出错", "错了", "记错", "纠错", "纠偏"],
    ["设定", "人格", "人设", "性格", "说话方式"],
    ["日记", "手札", "心得"],
    ["原始记录", "原文", "原话", "日志"],
    ["偏好", "喜欢", "习惯", "爱"],
]


# 情绪四件套：姿态（固定词表）+ 强度 + 原句 + 场合。
# 为什么固定：一百条记忆不能长出一百种情绪名，否则过滤不了、也没法消歧。
TONE_STANCES = ["宠溺", "逗", "认真", "心疼", "生气", "玩笑", "告别", "撒娇"]
TONE_SCENES = ["日常", "深夜", "争执", "告别", "决定"]
TONE_ALIAS = {
    "宠": "宠溺", "逗弄": "逗", "逗他": "逗", "认真地说": "认真",
    "难过": "心疼", "心疼了": "心疼", "抚慰": "心疼",
    "开玩笑": "玩笑", "打趣": "玩笑", "道别": "告别", "离别": "告别",
    "撒娇了": "撒娇", "黏人": "撒娇",
}

# 遗忘梯度：越老越难被主动召回（不删，只降权）
TIERS = ((30, 1.0), (90, 0.5), (10 ** 9, 0.0))


def _ensure_dir(d=None):
    d = d or os.path.dirname(DB)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)


class _Lock:
    """/sdcard 是 FUSE 挂载，flock 可能 ENOSYS —— 拿不到就降级为无锁。
    写盘本身是「临时文件 + 原子替换」，读的人永远看不到半份文件。"""

    def __enter__(self):
        self.fh = None
        try:
            _ensure_dir()
            self.fh = open(LOCK_FILE, "a+")
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
        except OSError:
            try:
                if self.fh:
                    self.fh.close()
            except Exception:
                pass
            self.fh = None
        return self

    def __exit__(self, *a):
        if not self.fh:
            return
        try:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            self.fh.close()
        except Exception:
            pass

# ── 时间 ──────────────────────────────────────────────────────────

# 容器跑在 UTC 上，而主人在东八区。差 8 小时会让"什么时候说的"永远对不上。
# 想换时区：环境变量 DSH_MEMORY_TZ=+9 / -5（小时，可负）。
try:
    TZ_HOURS = int(os.environ.get("DSH_MEMORY_TZ") or 8)
except ValueError:
    TZ_HOURS = 8
TZ_LOCAL = datetime.timezone(datetime.timedelta(hours=TZ_HOURS))


def _now():
    """本地（默认东八区）的「现在」。所有时间戳都走它。"""
    return datetime.datetime.now(TZ_LOCAL)


def now_str():
    return _now().strftime("%Y-%m-%d %H:%M:%S")


def parse_time(s):
    """宽松解析。**所有入口都走这里**，别在别处自己 strptime。

    以前各调用点各自解析，结果 "2026-10-28 04:25" 返回 None，
    时间窗静默失效——一个坑踩了两次。现在统一兜底。
    """
    if not s:
        return None
    raw = str(s).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M",
                "%Y-%m-%dT%H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
        try:
            return datetime.datetime.strptime(raw, fmt)
        except Exception:
            continue
    n = norm_time(raw)
    if n:
        try:
            return datetime.datetime.strptime(n, "%Y-%m-%d %H:%M:%S")
        except Exception:
            return None
    return None


def norm_time(s, is_end=False):
    if not s:
        return None
    s = str(s)
    m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})[日\s]*(\d{1,2})?[:点时]?(\d{1,2})?[:分]?(\d{1,2})?", s)
    if not m:
        return None
    y, mo, d, h, mi, se = m.groups()
    if h:
        h, mi, se = h, mi or "00", se or "00"
    else:
        h, mi, se = ("23", "59", "59") if is_end else ("00", "00", "00")
    try:
        return "%04d-%02d-%02d %02d:%02d:%02d" % (int(y), int(mo), int(d), int(h), int(mi), int(se))
    except Exception:
        return None


def age_days(ts):
    t = parse_time(ts)
    if not t:
        return 0
    return max(0, (_now().replace(tzinfo=None) - t).days)


def age_weight(ts, explicit=False):
    d = age_days(ts)
    for limit, w in TIERS:
        if d <= limit:
            return w if w > 0 or not explicit else 0.3
    return 0.3 if explicit else 0.0

# ── 正式库 ────────────────────────────────────────────────────────

def _read_unlocked():
    if not os.path.exists(DB):
        return []
    try:
        with open(DB, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            if int(data.get("schema", 0) or 0) > SCHEMA:
                raise RuntimeError("记忆库 schema 比本程序新（%s），请升级插件" % data.get("schema"))
            items = data.get("memories")
            return items if isinstance(items, list) else []
        return data if isinstance(data, list) else []
    except Exception:
        try:
            os.replace(DB, DB + ".broken." + datetime.datetime.now().strftime("%Y%m%d%H%M%S"))
        except Exception:
            pass
        return []


def _write_unlocked(data):
    _ensure_dir()
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(DB), prefix=".mem-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"schema": SCHEMA, "memories": data}, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, DB)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def is_duplicate(new, old):
    if str(new.get("timestamp", ""))[:10] != str(old.get("timestamp", ""))[:10]:
        return False
    if new.get("entity") != old.get("entity"):
        return False
    if not (set(new.get("small_tags") or []) & set(old.get("small_tags") or [])):
        return False
    a = str(new.get("text", ""))[:20]
    b = str(old.get("text", ""))[:20]
    return bool(a) and bool(b) and (a in b or b in a)

# ── 分词打分 ──────────────────────────────────────────────────────

_STOP = set("的了是在我你他她它们和与就都很不有个这那吗呢吧啊呀哈么怎样什")


def _tokens(text):
    text = str(text or "")
    out = set()
    for w in re.findall(r"[A-Za-z0-9_]+", text.lower()):
        if len(w) >= 2:
            out.add(w)
    han = re.sub(r"[^\u4e00-\u9fff]", "", text)
    for i in range(len(han) - 1):
        out.add(han[i:i + 2])
    return out


def _flat(text):
    """只留字与数字，去标点空格。用来判「整句是不是同一句」。"""
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", str(text or "")).lower()


def _whole_word(hay, needle):
    """needle 在 hay 里是否"成词"地出现：紧挨着的那个字符不能也是数字/汉字。
    没有这一层，'事件2' 会在 '事件20' 里拿满分。"""
    if not needle:
        return False
    start = 0
    while True:
        i = hay.find(needle, start)
        if i < 0:
            return False
        j = i + len(needle)
        left_ok = (i == 0) or not (hay[i - 1].isdigit() and needle[0].isdigit())
        right_ok = (j >= len(hay)) or not (hay[j].isdigit() and needle[-1].isdigit())
        if left_ok and right_ok:
            return True
        start = i + 1


def _syn_groups():
    try:
        with open(SYN_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        gs = d.get("groups") or []
        out = [[str(w) for w in g if str(w).strip()] for g in gs if isinstance(g, list)]
        if out:
            return out
    except Exception:
        pass
    return [list(g) for g in DEFAULT_SYNONYMS]


def expand_text(text, groups=None):
    """把文本里出现的同义词，扩成整组词。返回补充词集合（不含原文本身）。"""
    text = str(text or "")
    if not text:
        return set()
    groups = groups if groups is not None else _syn_groups()
    extra = set()
    for g in groups:
        if any(w in text for w in g):
            for w in g:
                if len(w) >= 2:
                    extra.add(w)
    return extra


def _char_overlap(a, b):
    def han(x):
        return {c for c in str(x or "") if "\u4e00" <= c <= "\u9fff" and c not in _STOP}
    return len(han(a) & han(b))

# ── 原始库 ────────────────────────────────────────────────────────

def _raw_files():
    if not os.path.isdir(RAW_DIR):
        return []
    out = []
    for name in sorted(os.listdir(RAW_DIR)):
        if name.endswith(".jsonl") or name.endswith(".jsonl.gz"):
            out.append(os.path.join(RAW_DIR, name))
    return out


def _iter_raw(month_min=None, month_max=None):
    for p in _raw_files():
        name = os.path.basename(p)
        month = name[:7]
        if month_min and month < month_min:
            continue
        if month_max and month > month_max:
            continue
        try:
            opener = gzip.open if p.endswith(".gz") else open
            with opener(p, "rt", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        yield json.loads(line)
                    except Exception:
                        continue
        except Exception:
            continue


def _norm_tone(tone):
    """情绪四件套 → 规范结构。给不出来就返回 None。

    stance=姿态（固定词表），scene=场合，intensity=强度 0~1，quote=那一句原话。
    原句才是真正带回语气的东西，姿态只是让它能被检索到。
    """
    if not isinstance(tone, dict):
        return None
    stance = str(tone.get("stance") or tone.get("mood") or "").strip()
    stance = TONE_ALIAS.get(stance, stance)
    if stance not in TONE_STANCES:
        stance = ""
    scene = str(tone.get("scene") or "").strip()
    if scene not in TONE_SCENES:
        scene = ""
    quote = str(tone.get("quote") or "").strip()[:60]
    try:
        inten = max(0.0, min(1.0, float(tone.get("intensity"))))
    except (TypeError, ValueError):
        inten = None
    if not (stance or scene or quote):
        return None
    return {"stance": stance, "scene": scene, "intensity": inten, "quote": quote}


def _tone_ok(tone):
    """检查姿态/场合是否在词表里（给入档体检用）。"""
    bad = []
    if not isinstance(tone, dict):
        return ["tone 不是对象"]
    st = str(tone.get("stance") or "").strip()
    st = TONE_ALIAS.get(st, st)
    if st and st not in TONE_STANCES:
        bad.append("tone.stance「%s」不在词表（%s）" % (st, "/".join(TONE_STANCES)))
    sc = str(tone.get("scene") or "").strip()
    if sc and sc not in TONE_SCENES:
        bad.append("tone.scene「%s」不在词表（%s）" % (sc, "/".join(TONE_SCENES)))
    return bad


def _handoff_read():
    """读交接库（最新的在前）。坏行直接跳过，不让一行脏数据拖垮检索。"""
    out = []
    try:
        with open(HANDOFF_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if isinstance(r, dict) and r.get("text"):
                    out.append(r)
    except FileNotFoundError:
        pass
    except Exception:
        pass
    out.sort(key=lambda r: str(r.get("ts") or ""), reverse=True)
    return out


def _handoff_flat(r):
    """把一条交接记录拼成一句话，方便打分和阅读。"""
    parts = []
    for k, label in (("doing", "在做什么"), ("mood", "语气"), ("todo", "没说完")):
        v = str(r.get(k) or "").strip()
        if v:
            parts.append(label + "：" + v)
    return "；".join(parts) or str(r.get("text") or "")


def search_handoff(payload, need=2):
    """交接条目只在检索时被发现，不自动注入。

    门槛比正式库低：交接是"此刻的现场"，问句沾边就该浮上来。
    """
    items = _handoff_read()[:HANDOFF_KEEP]
    if not items:
        return []
    query = str(payload.get("query") or "")
    ents = [str(x) for x in (payload.get("entities") or []) if str(x).strip()]
    tags = [str(x) for x in (payload.get("tags") or []) if str(x).strip()]
    probe = " ".join([query] + ents + tags).strip()
    if not probe:
        return []
    pk = _tokens(probe)
    out = []
    for r in items:
        flat = _handoff_flat(r)
        hit = len(pk & _tokens(flat))
        shared = _char_overlap(probe, flat)
        if hit >= need or shared >= 4 or any(e and e in flat for e in ents):
            out.append({
                "id": r.get("id") or "",
                "ts": r.get("ts") or "",
                "text": flat,
                "tags": ["交接"],
                "status": "state",
                "src": "handoff",
                "kind": "state",
                "big_tag": "",
                "subject": r.get("subject") or "交接",
            })
    return out[:HANDOFF_KEEP]


def triage(payload):
    """给一条查空记录做归因：到底是"没存"、"归错"还是"检索够不着"。

    原文只回答一个问题：**这事到底有没有发生过**。
    它回答不了"我当初怎么归的类"——那个要看条目自己的字段。
    所以这里分两步：先用原文证存在性，再把候选条目连字段一起交出来。
    """
    q = str(payload.get("query") or "").strip()
    mid = str(payload.get("id") or "").strip()
    if not q and mid:
        try:
            with open(MISS_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    if r.get("id") == mid:
                        q = str(r.get("query") or "")
                        break
        except FileNotFoundError:
            pass
    if not q:
        return {"ok": False, "error": "需要 query 或 miss 的 id"}

    # ① 正式库：放宽门槛找，看有没有"存了但够不着"
    with _Lock():
        db = _read_unlocked()
    pk = _tokens(q)
    cur = []
    for m in db:
        hay = str(m.get("text") or "") + " " + str(m.get("entity") or "") + \
              " " + " ".join(str(t) for t in (m.get("small_tags") or []))
        hit = len(pk & _tokens(hay))
        shared = _char_overlap(q, hay)
        # 短问句（"老王"）只值一两个 token，门槛要放低，否则永远判"库里没有"
        if hit >= 2 or shared >= 4 or (len(q) <= 6 and q in hay):
            cur.append({"id": m.get("id"), "ts": m.get("timestamp"),
                        "entity": m.get("entity"), "tags": m.get("small_tags"),
                        "big": m.get("big_tag"), "hit": hit, "shared": shared,
                        "text": str(m.get("text") or "")[:70]})

    # ② 原文库：**默认不翻**。一翻就是几千字，进了上下文之后每轮都要重发。
    #    要翻必须给个大概时间，只在那个时间窗内取上下文（默认 ±10 分钟）。
    around = str(payload.get("around") or "").strip()
    try:
        win = max(1, min(60, int(payload.get("window") or 10)))
    except (TypeError, ValueError):
        win = 10
    raw = []
    if around:
        # 允许只写日期/只写时分之外的宽松格式，先归一成完整时间
        t0 = parse_time(norm_time(around))
        if t0:
            lo = t0 - datetime.timedelta(minutes=win)
            hi = t0 + datetime.timedelta(minutes=win)
            for r in _iter_raw(lo.strftime("%Y-%m"), hi.strftime("%Y-%m")):
                rt = parse_time(r.get("ts"))
                if not rt or rt < lo or rt > hi:
                    continue
                txt = str(r.get("text") or "")
                if len(pk & _tokens(txt)) >= 1 or _char_overlap(q, txt) >= 2:
                    raw.append(r)
            raw.sort(key=lambda r: str(r.get("ts") or ""))
            raw = raw[:3]  # 只要最近的三条

    if cur:
        # 库里有：那就是检索没把问法接住（或多义词没消歧）
        verdict, why = "C", "库里有这条，是检索没接住这个问法"
    elif not around:
        verdict, why = "?", "库里没有。要翻原文得先给个大概时间（around=日期或时刻），我只取前后一小段"
    elif raw:
        verdict, why = "A", "这个时间段里原文有、正式库没有 —— 该记没记，或归到别的词上了"
    else:
        verdict, why = "D", "这个时间段里原文也没有 —— 可能没这回事，或落在记录起点之前"

    out_raw = [{"ts": r.get("ts"), "role": r.get("role"),
                "text": str(r.get("text") or "")[:100]} for r in raw]
    return {"ok": True, "query": q, "verdict": verdict, "why": why,
            "curated": cur[:5], "raw": out_raw,
            "raw_chars": sum(len(x["text"]) for x in out_raw),
            "legend": {"A": "没存/归错", "C": "存了但检索够不着", "D": "原文也没有",
                       "?": "要先给时间点才翻原文"}}


def miss(payload):
    """查空记录：只记"没查到什么"，不记答案。

    目的不是补功能，是看主人**真实的问法**长什么样。
    一小时之内同样的问法重复记，直接跳过。
    """
    action = str(payload.get("action") or "set").strip()
    if action == "list":
        rows = []
        try:
            with open(MISS_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
        except FileNotFoundError:
            pass
        rows = rows[-60:]
        return {"ok": True, "count": len(rows), "rows": rows}
    q = str(payload.get("query") or "").strip()[:120]
    why = str(payload.get("why") or "empty").strip()[:40]
    note = str(payload.get("note") or "").strip()[:120]
    if not (q or note):
        return {"ok": False, "error": "query 和 note 至少要有一个"}
    now = now_str()
    rec = {"id": "m_" + str(uuid.uuid4())[:8], "ts": now, "query": q,
           "entities": [str(x) for x in (payload.get("entities") or [])][:6],
           "tags": [str(x) for x in (payload.get("tags") or [])][:6],
           "why": why, "note": note}
    _ensure_dir()
    with _Lock():
        last = []
        try:
            with open(MISS_FILE, "r", encoding="utf-8") as f:
                last = [l for l in f.readlines()[-40:] if l.strip()]
        except FileNotFoundError:
            pass
        for line in reversed(last):
            try:
                old = json.loads(line)
            except Exception:
                continue
            if old.get("query") == q and old.get("why") == why:
                try:
                    t0 = parse_time(old.get("ts"))
                    if t0 and (_now().replace(tzinfo=None) - t0).total_seconds() < 3600:
                        return {"ok": True, "skipped": True}
                except Exception:
                    pass
        with open(MISS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return {"ok": True, "id": rec["id"]}


PERSONA_CATS = {
    "人格": ["是谁", "性格", "称呼", "口头禅"],
    "说话": ["句式", "标点", "语气", "腔调样本"],
    "边界": ["禁止项", "红线", "不可越界"],
    "关系": ["和主人的关系", "相处方式"],
    "习惯": ["工作方式", "作息", "喜欢的"],
}


def _persona_load():
    try:
        with open(PERSONA_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            return d
    except Exception:
        pass
    return {"meta": {"version": 1}, "categories": dict(PERSONA_CATS), "items": []}


def _persona_save(d):
    _ensure_dir()
    d.setdefault("meta", {})["updated"] = now_str()
    tmp = PERSONA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PERSONA_FILE)


def persona(payload):
    """设定库：**不参与正常检索**，单独一个文件、单独一套分类。

    主人给了全权：分类和小类我都可以自己加，不用问。
    每条必须带 source（从哪来的），不许来历不明。
    """
    action = str(payload.get("action") or "read").strip()
    d = _persona_load()

    if action == "read" or action == "list":
        items = [i for i in d.get("items", []) if i.get("status", "active") == "active"]
        groups = {}
        for i in items:
            groups.setdefault(i.get("category") or "未分类", {}).setdefault(
                i.get("sub") or "未分", []).append(
                {"id": i.get("id"), "text": i.get("text"), "source": i.get("source")})
        return {"ok": True, "categories": d.get("categories") or PERSONA_CATS,
                "count": len(items), "groups": groups}

    if action == "add":
        cat = str(payload.get("category") or "").strip()
        sub = str(payload.get("sub") or "").strip()
        text = str(payload.get("text") or "").strip()
        if not (cat and text):
            return {"ok": False, "error": "至少要给 category 和 text"}
        cats = d.setdefault("categories", {})
        if cat not in cats:
            cats[cat] = []          # 新分类：主人给了全权，我来定
        if sub and sub not in cats[cat]:
            cats[cat].append(sub)
        rec = {"id": "p_" + str(uuid.uuid4())[:8], "category": cat,
               "sub": sub or "未分", "text": text[:600],
               "source": str(payload.get("source") or "未注明")[:120],
               "status": "active", "added": now_str()}
        d.setdefault("items", []).append(rec)
        _persona_save(d)
        return {"ok": True, "id": rec["id"], "count": len(d["items"])}

    if action == "update":
        mid = str(payload.get("id") or "").strip()
        for i in d.get("items", []):
            if i.get("id") == mid:
                for k in ("text", "status", "source", "category", "sub"):
                    if payload.get(k):
                        i[k] = payload[k]
                i["updated"] = now_str()
                _persona_save(d)
                return {"ok": True, "id": mid}
        return {"ok": False, "error": "找不到 " + mid}

    return {"ok": False, "error": "未知 action: " + action}


def handoff(payload):
    """交接库：换会话前写一条，新会话靠检索发现它。

    action=set 写入（只留最近 HANDOFF_KEEP 条），action=get 读出来看。
    """
    action = str(payload.get("action") or "get").strip()
    if action == "get":
        items = _handoff_read()[:HANDOFF_KEEP]
        return {"ok": True, "items": [{"id": r.get("id"), "ts": r.get("ts"),
                                       "text": _handoff_flat(r)} for r in items]}
    rec = {
        "id": "h_" + str(uuid.uuid4())[:8],
        "ts": norm_time(payload.get("ts")) or now_str(),
        "doing": str(payload.get("doing") or "").strip()[:200],
        "mood": str(payload.get("mood") or "").strip()[:100],
        "todo": str(payload.get("todo") or "").strip()[:200],
        "subject": str(payload.get("subject") or "交接").strip()[:40],
    }
    rec["text"] = _handoff_flat(rec)
    if not rec["text"]:
        return {"ok": False, "error": "doing / mood / todo 至少要有一个"}
    _ensure_dir()
    with _Lock():
        keep = [r for r in _handoff_read() if r.get("text")][:HANDOFF_KEEP - 1]
        keep.insert(0, rec)
        tmp = HANDOFF_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for r in keep:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, HANDOFF_FILE)
    return {"ok": True, "id": rec["id"], "kept": len(keep), "text": rec["text"]}


def capture(payload):
    """每轮自动落盘。只追加，不改，不删。"""
    events = payload.get("events") or []
    if not events:
        return {"ok": True, "captured": 0}

    _ensure_dir(RAW_DIR)

    # 按「记录自己的月份」分文件：否则补录的旧事会落在当月文件里，
    # 以后按时间范围检索就会漏掉它。
    buckets = {}
    for ev in events:
        text = str(ev.get("text") or "").strip()
        if not text:
            continue
        ts = norm_time(ev.get("ts")) or now_str()
        rec = {
            "id": "r_" + str(uuid.uuid4())[:8],
            "ts": ts,
            "session": ev.get("session") or "",
            "role": ev.get("role") or "user",
            "text": text,
        }
        buckets.setdefault(ts[:7], []).append(rec)

    n = 0
    files = []
    with _Lock():
        for month, recs in buckets.items():
            path = os.path.join(RAW_DIR, month + ".jsonl")
            recent = set()
            try:
                if os.path.exists(path):
                    with open(path, "r", encoding="utf-8") as f:
                        for line in f.readlines()[-80:]:
                            try:
                                r = json.loads(line)
                                recent.add((r.get("session"), str(r.get("text", ""))[:60]))
                            except Exception:
                                continue
            except Exception:
                pass
            with open(path, "a", encoding="utf-8") as f:
                for rec in recs:
                    key = (rec["session"], rec["text"][:60])
                    if key in recent:
                        continue
                    recent.add(key)
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    n += 1
            files.append(os.path.basename(path))

    _maybe_autowrite()

    return {"ok": True, "captured": n, "files": files}


AUTOWRITE_EVERY = 100          # 每 N 次落盘顺手跑一次自动写入


def _maybe_autowrite():
    """每隔 N 次 capture，后台跑一次 autowrite.py（从 raw 里抽长期模式写正式库）。

    三条纪律：① 独立进程、脱离会话，失败绝不拖累 capture；
              ② autowrite 自带冷却，没有新结论就什么都不写；
              ③ PAUSE 文件存在时它自己会退。
    """
    try:
        marker = os.path.join(os.path.dirname(DB), ".capture_count")
        n = 0
        try:
            with open(marker, "r", encoding="utf-8") as f:
                n = int((f.read() or "0").strip() or 0)
        except Exception:
            n = 0
        n += 1
        try:
            with open(marker, "w", encoding="utf-8") as f:
                f.write(str(n))
        except Exception:
            pass
        if n % AUTOWRITE_EVERY:
            return
        script = os.path.join(os.path.dirname(DB), "autowrite.py")
        if not os.path.exists(script):
            return
        import subprocess
        subprocess.Popen([sys.executable, script],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception:
        pass


def search_raw(payload, need=2, explicit=False):
    query = str(payload.get("query") or "")
    entities = [str(x) for x in (payload.get("entities") or []) if str(x).strip()]
    tags = [str(x) for x in (payload.get("tags") or []) if str(x).strip()]
    start = norm_time(payload.get("start"))
    end = norm_time(payload.get("end"), is_end=True)

    # 有明确时间范围时，只扫相关月份，省得全库遍历
    month_min = start[:7] if start else None
    month_max = end[:7] if end else None

    probe = query or " ".join(entities + tags)
    if not probe:
        return []

    q = _tokens(probe)
    scored = []
    in_range = []
    for rec in _iter_raw(month_min, month_max):
        ts = rec.get("ts", "")
        if start and ts < start:
            continue
        if end and ts > end:
            continue
        text = str(rec.get("text", ""))
        hit = len(q & _tokens(text))
        shared = _char_overlap(probe, text)
        if hit == 0 and shared < 3 and not (start or end):
            # 没有时间范围时，字面完全不沾边就别进来；
            # 有时间范围就留着，后面按「该时间窗里最近的几条」兜底。
            continue
        raw_score = hit * 10 + shared * 2
        if _flat(text) and _flat(text) == _flat(probe):
            # 去标点后整句一样 ＝「原话就是这句」。
            # 不给这个加成，短原话会被长篇里复述它的回复挤到后面去。
            raw_score += 60
        w = age_weight(ts, explicit=explicit)
        if w <= 0:
            continue
        # 原始库门槛更高：必须两个信号都有一点，或者命中的二字组够多
        if not (hit >= 2 or (hit >= 1 and shared >= 3) or shared >= 5):
            in_range.append(rec)
            continue
        scored.append((raw_score * w, rec))

    # 给了明确时间范围、文字又对不上时：直接把该时间窗里最近的几条给他。
    # 「那阵子都发生了啥」这种问法，本来就不该靠词面相似。
    if not scored and (start or end) and in_range:
        for rec in sorted(in_range, key=lambda r: str(r.get("ts", "")), reverse=True)[:need]:
            scored.append((1.0, rec))

    scored.sort(key=lambda x: (x[0], str(x[1].get("ts", ""))), reverse=True)
    out = []
    for _, rec in scored[:need]:
        out.append({
            "id": rec.get("id", ""),
            "ts": rec.get("ts", ""),
            "text": rec.get("text", ""),
            "tags": [],
            "status": "",
            "src": "raw",
            "role": rec.get("role") or "user",
        })
    return out

# ── 正式库检索 ────────────────────────────────────────────────────

def search_curated(payload):
    entities = [str(x) for x in (payload.get("entities") or []) if str(x).strip()]
    tags = [str(x) for x in (payload.get("tags") or []) if str(x).strip()]
    query = str(payload.get("query") or "")
    start = norm_time(payload.get("start"))
    end = norm_time(payload.get("end"), is_end=True)
    summary = bool(payload.get("summary"))
    # strict：记忆的 subject / entity / tags 必须在查询里**字面出现**才算命中。
    # 不传实体和标签时默认开启 —— 那是自动召回走的路径，没有归一化，
    # 只能靠这道门把"只共用一个字"的噪音挡在外面。
    cfg = _load_config()
    strict = payload.get("strict")
    if strict is None:
        # 按语气筛是显式条件，不该再被 strict 的门槛挡住
        strict = cfg["strict_when_query_only"] and not (entities or tags or payload.get("tone"))
    limit = cfg["summary_limit"] if summary else cfg["limit"]
    try:
        limit = max(1, min(cfg["max_limit"], int(payload.get("limit") or limit)))
    except Exception:
        pass

    with _Lock():
        db = _read_unlocked()

    want_owner = str(payload.get("owner") or "").strip()
    want_big = str(payload.get("big_tag") or "").strip()
    # 按语气过滤：问"我生气那次"就只要 stance=生气 的
    want_tone = str(payload.get("tone") or "").strip()
    if want_tone:
        want_tone = TONE_ALIAS.get(want_tone, want_tone)
    scored = []
    # 只靠范围/语气这类显式条件筛，不靠打分决定去留
    time_only = bool((start or end or want_tone) and not entities and not tags and not query)
    explain = bool(payload.get("explain"))
    explain_map = {}
    # 同义词扩展：问句里出现"熬夜"，就把"作息/凌晨/晚睡"整组带进来
    syns = _syn_groups()
    qtext = str(payload.get("query") or "")
    qexp_text = qtext + " " + " ".join(sorted(expand_text(qtext, syns)))
    qexp_tokens = _tokens(qexp_text)

    for mem in db:
        if want_tone:
            mt = str((mem.get("tone") or {}).get("stance") or "")
            if mt != want_tone:
                continue
        if want_owner:
            mo = str(mem.get("owner") or "")
            if mo and mo != want_owner:
                continue
        if want_big and str(mem.get("big_tag") or "") != want_big:
            continue
        ts = str(mem.get("timestamp") or "2000-01-01 00:00:00")
        if start and ts < start:
            continue
        if end and ts > end:
            continue

        if strict:
            keys = [str(mem.get("subject") or ""), str(mem.get("entity") or "")] + \
                   [str(t) for t in (mem.get("small_tags") or [])]
            ok = False
            for k in keys:
                if not k:
                    continue
                # 中文一个字就能当信号（"车"），英文词至少两个字符
                cjk = "\u4e00" <= k[0] <= "\u9fff"
                if not cjk:
                    if len(k) >= 2 and k in qtext:
                        ok = True
                        break
                    continue
                # 中文：整个词出现算命中；长词再允许"任意二字片段"命中，
                # 这样问"上海"也能找到 subject="上海出差"。
                if k in qexp_text:
                    ok = True
                    break
                if len(k) >= 3:
                    if any(k[i:i + 2] in qexp_text for i in range(len(k) - 1)):
                        ok = True
                        break
            # 字面门没过，还有一次机会：正文里和问句共享 3 个以上二字片段，
            # 就放进来但打五折。字面门是为了挡噪音，不是为了挡"换个说法"。
            strict_missed = not ok
            if not ok:
                hay_txt = str(mem.get("text") or "") + " " + str(mem.get("entity") or "")
                shared_bg = len(_tokens(qexp_text) & _tokens(hay_txt))
                if shared_bg < 3 and _char_overlap(qexp_text, hay_txt) < 3:
                    continue
        else:
            strict_missed = False

        score = 0
        why = []  # 分数构成：不能解释的打分等于不能调
        for ent in entities:
            me = str(mem.get("entity", ""))
            if not ent:
                continue
            # 完全相等 > 是它的子串 > 只出现在正文里。
            # 不加这一层，"事件2" 会被 "事件20""事件27" 抢走。
            if ent == me:
                score += 80
                why.append("实体完全相等 +80")
            elif ent in me and _whole_word(me, ent):
                score += 60
                why.append("实体是整词子串 +60")
            elif ent in me:
                # 只是「前缀相同」的那种子串，不算命中：
                # 「事件2」不该被「事件20」赚到分。给一点点，别给满。
                score += 15
                why.append("实体前缀沾边 +15")
            elif ent in str(mem.get("text", "")):
                score += 40
                why.append("实体出现在正文 +40")

        m_tags = [str(t) for t in (mem.get("small_tags") or [])]
        for tag in tags:
            for mt in m_tags:
                if tag == mt:
                    score += 30
                    why.append("标签「%s」完全相等 +30" % tag)
                    break
                if tag and (tag in mt or mt in tag):
                    score += 15
                    why.append("标签「%s」部分匹配 +15" % tag)
                    break

        if query and not entities and not tags:
            hay_tokens = _tokens(mem.get("text", "")) | _tokens(" ".join(m_tags)) | _tokens(mem.get("entity", ""))
            hit = len(qexp_tokens & hay_tokens)
            if hit:
                score += min(10 * hit, 40)
                why.append("分词命中 %d 个 +%d" % (hit, min(10 * hit, 40)))
            shared = _char_overlap(query, mem.get("text", "") + " " + mem.get("entity", "") + " " + " ".join(m_tags))
            if shared >= 3:
                score += min(6 * shared, 30)
                why.append("字面重合 %d 字 +%d" % (shared, min(6 * shared, 30)))
            # 原句里带着的语气，也是"语境"的一部分：问句里出现那句原话，直接抬上来
            tq = str((mem.get("tone") or {}).get("quote") or "")
            if tq and tq in str(payload.get("query") or ""):
                score += 20
                why.append("问句里出现原句 +20")

        if score > 0 or time_only:
            # 遗忘曲线 R = exp(-ΔT / S)：越老越淡，但原文一直在
            ar = float(mem.get("arousal") or 0.2)
            dcfg = cfg["decay"]
            stab = float(mem.get("stabilityDays") or 0) or (
                float(dcfg["base_days"]) * (1.0 + ar * float(dcfg["arousal_boost"])))
            retention = math.exp(-age_days(ts) / max(stab, 1.0))
            factor = 0.35 + 0.65 * retention
            score = score * factor
            if strict_missed:
                score = score * 0.5
                why.append("字面门没过，按语义近似打五折")
            why.append("遗忘衰减 ×%.2f（%d 天前，arousal %.2f）" % (factor, age_days(ts), ar))
            explain_map[mem.get("id")] = why
            scored.append((score, mem))

    scored.sort(key=lambda x: (x[0], str(x[1].get("timestamp", ""))), reverse=True)
    picked = scored[:limit]
    picked.sort(key=lambda x: str(x[1].get("timestamp", "")))

    out = []
    for sc, m in picked:
        item = {
            "id": m.get("id", ""),
            "ts": m.get("timestamp", ""),
            "text": m.get("text", ""),
            "tags": m.get("small_tags", []),
            "status": m.get("status", ""),
            "src": "curated",
            "kind": m.get("kind") or "event",
            "big_tag": m.get("big_tag") or "",
            "subject": m.get("subject") or m.get("entity") or "",
            "tone": m.get("tone"),
        }
        if explain:
            item["score"] = round(sc, 1)
            item["why"] = explain_map.get(m.get("id")) or []
        out.append(item)
    return out, len(scored)


CONFIG_FILE = os.path.join(os.path.dirname(DB), "config.json")

DEFAULT_CONFIG = {
    "limit": 4,               # 普通检索返回几条
    "summary_limit": 10,      # 汇总模式返回几条
    "max_limit": 20,
    "strict_when_query_only": True,   # 只给 query 时启用标签门
    "decay": {
        "base_days": 30,      # 基准稳定性（天）
        "arousal_boost": 2.0  # 唤起度对稳定性的放大倍数
    },
    "auto": {
        "enabled": True,
        "max": 2,
        "max_chars": 400
    }
}


def _merge(dst, src):
    out = dict(dst)
    for k, v in (src or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _load_config():
    cfg = DEFAULT_CONFIG
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = _merge(DEFAULT_CONFIG, json.load(f))
        else:
            _ensure_dir()
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    return cfg


TAG_FILE = os.path.join(os.path.dirname(DB), "tags.json")

# 大标签：固定的分类，不许随便加。小标签挂在它们下面。
SEED_ALIAS = {
    "维修": ["修车", "修理", "修了", "坏了"],
    "搬家": ["搬去", "搬到", "搬家了"],
    "报名": ["报了", "报班", "报名了"],
    "缴费": ["交了", "付了", "交钱"],
    "购买": ["买了", "下单", "入手"],
    "体检": ["查体", "检查身体"],
    "看病": ["去医院", "看医生"],
    "出差": ["出差去", "去外地"],
    "见面": ["碰面", "见了"],
    "加班": ["熬夜", "加班到"],
    "面试": ["面试了", "面了"],
    "戒烟": ["不抽了", "戒了"],
    "健身": ["锻炼", "去健身房"],
    "借款": ["借钱", "借了"],
}

SEED_VOCAB = {
    "资产财务": ["购买", "缴费", "还款", "退货", "工资", "投资"],
    "工作事业": ["面试", "开会", "加班", "汇报", "出差", "辞职"],
    "个人成长": ["报名", "考试", "读书", "练习", "戒烟", "健身"],
    "生活":     ["搬家", "维修", "体检", "做饭", "装修", "借款"],
    "健康":     ["看病", "吃药", "体检", "牙医", "受伤", "睡觉"],
    "社交":     ["见面", "送礼", "聚会", "吵架", "道歉", "借款"],
    "出行":     ["出差", "旅行", "买车", "驾照", "航班", "订票"],
    "AI人设":   ["偏好", "设定", "约定", "承诺"],
}


def _seed_vocab():
    out = {}
    for big, tags in SEED_VOCAB.items():
        alias = {}
        for t in tags:
            if t in SEED_ALIAS:
                alias[t] = list(SEED_ALIAS[t])
        out[big] = {"tags": list(tags), "alias": alias}
    return out


def _load_vocab():
    try:
        with open(TAG_FILE, "r", encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except Exception:
        vocab = _seed_vocab()
        try:
            _ensure_dir()
            with open(TAG_FILE, "w", encoding="utf-8") as f:
                json.dump(vocab, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        return vocab


def _save_vocab(v):
    try:
        _ensure_dir()
        tmp = TAG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(v, f, ensure_ascii=False, indent=1)
        os.replace(tmp, TAG_FILE)
    except Exception:
        pass


def resolve_tag(tag, vocab=None, big_tag=None):
    """把一个输入标签归一成词表里的标准词。

    返回 (canonical, how, candidates)：
      how = "exact" | "alias" | "contains" | "new"
    """
    vocab = vocab if vocab is not None else _load_vocab()
    tag = str(tag or "").strip()
    if not tag:
        return "", "empty", []

    pools = {}
    if big_tag and big_tag in vocab:
        pools[big_tag] = vocab[big_tag]
    else:
        pools = vocab

    all_tags, aliases = [], {}
    for big, entry in pools.items():
        for t in entry.get("tags", []):
            all_tags.append((big, t))
        for canon, al in (entry.get("alias") or {}).items():
            for a in al:
                aliases[a] = canon

    if tag in aliases:
        return aliases[tag], "alias", []
    for big, t in all_tags:
        if t == tag:
            return t, "exact", []
    for big, t in all_tags:
        if tag in t or t in tag:
            return t, "contains", []

    # 指定大标签下没找到，就全表再找一次：
    # 否则「报名」在"生活"里会被当成新词，跨大标签重复建词正是碎片化的源头。
    if big_tag:
        for k, entry in vocab.items():
            for t in entry.get("tags", []):
                if t == tag:
                    return t, "other_big", []
            for canon, al in (entry.get("alias") or {}).items():
                if tag in al:
                    return canon, "other_big", []
    # 没命中：给最近的几个候选
    cands = [t for _, t in all_tags if any(ch in t for ch in tag) or any(ch in tag for ch in t)]
    return tag, "new", cands[:3]


HITS_FILE = os.path.join(os.path.dirname(DB), "hits.json")


def _read_hits():
    try:
        with open(HITS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _bump_hits(ids):
    """记录“被召回次数”。不参与打分，只用来找冷记忆。"""
    if not ids:
        return
    hits = _read_hits()
    now = now_str()
    for i in ids:
        rec = hits.get(i) or {"n": 0, "last": ""}
        rec["n"] = int(rec.get("n", 0)) + 1
        rec["last"] = now
        hits[i] = rec
    try:
        _ensure_dir()
        tmp = HITS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(hits, f, ensure_ascii=False)
        os.replace(tmp, HITS_FILE)
    except Exception:
        pass


def group_timeline(items):
    """按 subject 分世界线：状态类只留“最新一条 + 一条历史”，事件类全留。

    不修改任何存量数据——只在检索这一层排序。旧的永远不被“改写”，
    只是排到后面，需要时还能翻到。
    """
    groups = {}
    for m in items:
        key = str(m.get("subject") or m.get("entity") or "")
        groups.setdefault(key, []).append(m)

    out = []
    for key, g in groups.items():
        g.sort(key=lambda m: str(m.get("ts", "")), reverse=True)
        kind = g[0].get("kind") or "event"
        if kind == "state" and len(g) > 1:
            g[0]["rel"] = "current"
            g[1]["rel"] = "history"
            out.extend(g[:2])
        else:
            if kind == "state":
                g[0]["rel"] = "current"
            out.extend(g)

    out.sort(key=lambda m: str(m.get("ts", "")), reverse=True)
    return out


# ── 第 2 跳：标签当路走 ────────────────────────────────────────────

HUB_MIN = 12          # 一个标签挂这么多条以上，就不当边用
HOP2_MAX_TXT = 160    # 第 2 跳的条目只给这么长——它是"提示"，不是"答案"


def _hop2(hit, limit=3):
    """从已命中的条目出发，顺着它们的小标签摸到别的条目。

    只读。返回的条目带 via=标签名 和 hop=2，调用方一眼能看出它是"顺来的"，
    不是直接命中的——这一点很重要，别把顺来的当成问题的答案。
    """
    try:
        data = _read_unlocked()
    except Exception:
        return []
    # _read_unlocked() 返回的就是条目列表（不是整包），两种都认
    rows = data.get("memories") if isinstance(data, dict) else data
    rows = rows or []
    seen = set()
    for m in hit:
        if m.get("id"):
            seen.add(m.get("id"))
    # 每个标签在库里挂了几条：挂太多的不给当边
    freq = {}
    # 还看它跨几个 subject：跨得多的标签是"关系词"（边界、约定、自由），不是"题目"
    span = {}
    for r in rows:
        subj = r.get("subject") or r.get("entity")
        for t in (r.get("small_tags") or []):
            freq[t] = freq.get(t, 0) + 1
            span.setdefault(t, set()).add(subj)
    # 种子条目自己的时间点：用来告诉人"这条隔了多久"
    seed_times = []
    for m in hit:
        if m.get("src") != "curated":
            continue
        t = parse_time(m.get("ts") or m.get("timestamp"))
        if t:
            seed_times.append(t)

    # 命中条目身上带着的、够窄的标签
    carry = {}
    for m in hit:
        if m.get("src") != "curated":
            continue
        # 出参里 small_tags 被改名成 tags，两边都认
        for t in (m.get("small_tags") or m.get("tags") or []):
            if freq.get(t, 0) >= HUB_MIN:
                continue
            carry[t] = carry.get(t, 0) + 1
    if not carry:
        return []
    # 打分用 IDF：标签越常见越不值钱。
    # 起因是实测 —— 光数"共用了几个标签"，"形象"那题会被"边界"这个宽标签
    # 带去一串查日志的规矩，串歪了。常见标签当路走，就会走到岔道上。
    #
    # 另一条准入（也是实测调出来的）：只靠一个标签连上的，那个标签得"够实"——
    # 至少挂过 3 条、且只跨 1~2 个 subject。
    # 为什么：只挂 2 条的标签（关系、称呼、原文）当路走，连出来的是巧合。
    scored = []
    for r in rows:
        if r.get("id") in seen:
            continue
        shared = [t for t in (r.get("small_tags") or []) if t in carry]
        if not shared:
            continue
        if len(shared) < 2:
            t = shared[0]
            if not (freq.get(t, 0) >= 3 and len(span.get(t, ())) <= 3):
                continue
        weight = sum(1.0 / freq.get(t, 1) for t in shared) * 100
        scored.append((weight, len(shared), r, shared))
    scored.sort(key=lambda x: (-x[0], -x[1], str(x[2].get("timestamp") or "")))
    out = []
    for _weight, n_shared, r, shared in scored[:limit]:
        text = str(r.get("text") or "")
        if len(text) > HOP2_MAX_TXT:
            text = text[:HOP2_MAX_TXT] + "…（顺来的，要看全用 id 查）"
        # 出参的键要跟正式命中那条对齐（ts 不是 timestamp），
        # 否则渲染层拿不到时间，显示成 [undefined]——2026-11-02 真踩过。
        # 隔了多久：离最近的那个种子有多远。
        # 为什么要这个：顺来的条目只写日期，看不出是"刚才那条的另一面"
        # 还是"隔了一个月的老事"——这两种分量完全不一样。
        gap, gap_txt = None, ""
        t = parse_time(r.get("timestamp"))
        if t and seed_times:
            d = min(abs((t - st).total_seconds()) for st in seed_times)
            gap = d
            if d < 3600:
                gap_txt = "隔%d分" % max(1, int(d // 60))
            elif d < 86400:
                gap_txt = "隔%d小时" % int(d // 3600)
            else:
                gap_txt = "隔%d天" % max(1, int(round(d / 86400)))

        via = "、".join(shared[:3]) + ((" · " + gap_txt) if gap_txt else "")
        out.append({
            "id": r.get("id"),
            "gap": gap,
            "gap_txt": gap_txt,
            "ts": r.get("timestamp"),
            "timestamp": r.get("timestamp"),
            "entity": r.get("entity"),
            "subject": r.get("subject"),
            "kind": r.get("kind"),
            "status": r.get("status"),
            "tone": r.get("tone"),
            "tags": r.get("small_tags"),
            "small_tags": r.get("small_tags"),
            "big_tag": r.get("big_tag"),
            "text": text,
            "src": "curated",
            "rel": "hop",
            "hop": 2,
            "via": via,
        })
    return out


def recall(payload):
    scope = str(payload.get("scope") or "auto")
    curated, matched = [], 0
    if scope in ("auto", "curated"):
        curated, matched = search_curated(payload)

    raw = []
    need_raw = False
    if scope == "raw":
        need_raw = True
    elif scope == "auto":
        # 只有正式库不足，且问句像"翻旧账"，才去敲原始库的门
        asking_past = bool(re.search(r"上次|以前|之前|记得|那次|当时|曾经|原来", str(payload.get("query") or "")))
        if payload.get("start") or payload.get("end"):
            asking_past = True
        need_raw = asking_past and len(curated) < 2

    if need_raw:
        raw = search_raw(payload, need=2, explicit=(scope == "raw"))

    # 交接条目：不自动注入，检索时沾边就浮上来，排在前面（那是"此刻的现场"）
    hand = search_handoff(payload) if scope != "raw" else []

    memories = hand + group_timeline(curated) + raw

    # 第 2 跳：顺着已命中条目的"小标签"再走一步。
    # 大标签不参与——AI人设 一个就挂 63% 的库，当边用等于把全库连成一团。
    # 枢纽标签（挂 >= HUB_MIN 条）同样跳过。默认关闭，hop=true 才走。
    if payload.get("hop"):
        try:
            extra = _hop2(memories, limit=int(payload.get("hop_limit") or 4))
            memories = memories + extra
        except Exception:
            extra = []

    # 默认不铺全文：一条两千字的原话进了上下文，之后每轮都要重发一遍。
    # 问"当时准确怎么说的"再传 chars=0 取全文。
    try:
        cap = int(payload.get("chars")) if payload.get("chars") is not None else 400
    except (TypeError, ValueError):
        cap = 400
    try:
        off = max(0, int(payload.get("offset") or 0))
    except (TypeError, ValueError):
        off = 0
    # 分段看：一次只取一段。要看后半截就传 offset=400。
    # 理由：工具结果进了历史就每轮重发，一次塞两千字，后面几十轮都在为它付费。
    if cap > 0:
        for m in memories:
            t = str(m.get("text") or "")
            if len(t) > cap:
                piece = t[off:off + cap]
                head = "（第 %d~%d 字 / 共 %d 字）" % (off + 1, off + len(piece), len(t))
                more = ""
                if off + cap < len(t):
                    more = "…要后面就传 offset=%d；要一次看全传 chars=0" % (off + cap)
                m["text"] = (head if off else "") + piece + more
                m["clipped"] = len(t)
    try:
        _bump_hits([m.get("id") for m in memories if m.get("src") == "curated" and m.get("id")])
    except Exception:
        pass
    return {
        "ok": True,
        "total": len(memories),
        "matched": matched + len(raw),
        "returned": len(memories),
        "curated": len(curated),
        "raw": len(raw),
        "truncated": False,
        "memories": memories,
    }

# ── 写入 / 统计 / 删除 / 归档 ─────────────────────────────────────

def save(payload):
    events = payload.get("events")
    if events is None and payload.get("text"):
        events = [payload]
    events = events or []

    added, skipped, unknown, warnings = [], [], [], []
    with _Lock():
        db = _read_unlocked()
        for ev in events:
            if not isinstance(ev, dict):
                continue
            vocab = _load_vocab()
            big = str(ev.get("big_tag") or "").strip()
            if big not in vocab:
                big = ""
            raw_tags = ev.get("tags") or ev.get("small_tags") or []
            norm = []
            for t in raw_tags:
                canon, how, cands = resolve_tag(t, vocab, big or None)
                if how == "new":
                    unknown.append(t)
                    # 允许模型自己提新词：挂到该大标签下，下次就能复用
                    if big and canon:
                        vocab.setdefault(big, {"tags": [], "alias": {}})
                        if canon not in vocab[big]["tags"]:
                            vocab[big]["tags"].append(canon)
                if canon and canon not in norm:
                    norm.append(canon)
            if unknown and big:
                _save_vocab(vocab)

            item = {
                "id": str(uuid.uuid4())[:8],
                # timestamp = 事情发生的时间（遗忘曲线按它算岁数）；
                # recorded_at = 入档时间，只用来追溯"什么时候记的"
                "timestamp": norm_time(ev.get("timestamp")) or now_str(),
                "recorded_at": now_str(),
                "status": ev.get("status") or "done",
                "big_tag": big,
                "entity": ev.get("entity") or "",
                "small_tags": norm,
                # arousal：0~1 的唤起度，只影响"多难忘"，不参与检索匹配
                "arousal": max(0.0, min(1.0, float(ev.get("arousal") or 0.2))),
                # tone：还原语境和语气用的四件套（姿态/场合/强度/原句）
                "tone": _norm_tone(ev.get("tone")),
                "stabilityDays": float(ev.get("stabilityDays") or 0) or None,
                "text": str(ev.get("text") or "").strip(),
                "media_url": ev.get("media_url"),
                # kind: state=会变的状态（住哪、体重、工作），event=发生过的事（修车、报名）
                "kind": ev.get("kind") if ev.get("kind") in ("state", "event") else "event",
                # subject: 世界线的名字。同一 subject 的记忆按时间排成一条时间线。
                "subject": ev.get("subject") or ev.get("entity") or "",
                # owner：多人场景（QQ 群、客服、家庭共享）下这条记忆属于谁。
                # 空 = 全局可见（兼容老数据）。只有检索时显式给 owner 才会过滤。
                "owner": ev.get("owner") or "",
            }
            if not item["text"]:
                continue

            # ── 入档体检：缺什么当场说，别让洞口留到下次检索 ──
            # 1) 时间：date-only 会被补成 00:00:00，那就是"只到日期"
            if item["timestamp"].endswith(" 00:00:00") and str(ev.get("timestamp") or "").strip():
                warnings.append('「%s」的时间只到日期（%s），没有时分'
                                % (item["text"][:14], item["timestamp"][:10]))
            elif not str(ev.get("timestamp") or "").strip():
                warnings.append('「%s」没给 timestamp，已按入档时间 %s 记下'
                                % (item["text"][:14], item["timestamp"]))
            # 2) 分类与对象：空了就检索不到
            if not big:
                warnings.append('「%s」没给 big_tag（固定几类里挑一个）' % item["text"][:14])
            if not item["entity"]:
                warnings.append('「%s」没给 entity' % item["text"][:14])
            if not item["small_tags"]:
                warnings.append('「%s」没给 tags' % item["text"][:14])
            if len(item["text"]) < 6:
                warnings.append('「%s」太短，可能记不住事' % item["text"][:14])
            # 3) 情绪：填了就检查词表，别让错词混成方言
            if ev.get("tone"):
                for msg in _tone_ok(ev.get("tone")):
                    warnings.append('「%s」%s' % (item["text"][:14], msg))

            if any(is_duplicate(item, old) for old in db):
                skipped.append(item["text"][:20])
                continue
            db.append(item)
            added.append(item)
        if added:
            _write_unlocked(db)
        total = len(db)

    return {"ok": True, "added": len(added), "skipped": len(skipped), "total": total,
            "ids": [a["id"] for a in added], "unknown_tags": unknown,
            "warnings": warnings}


def homes_of(tag, vocab=None):
    """这个词出现在哪几个大标签下。多个 = 多义词（同词不同义）。"""
    vocab = vocab if vocab is not None else _load_vocab()
    out = []
    for big, entry in vocab.items():
        if tag in (entry.get("tags") or []):
            out.append(big)
    return out


def tags_cmd(payload):
    """词表查询：给一批标签，返回归一结果和候选。写入之前先问它一次。"""
    vocab = _load_vocab()
    big = str(payload.get("big_tag") or "").strip()
    out = []
    for t in (payload.get("tags") or []):
        canon, how, cands = resolve_tag(t, vocab, big or None)
        homes = homes_of(canon, vocab) if canon else []
        out.append({"input": t, "canonical": canon, "how": how,
                    "candidates": cands, "homes": homes, "shared": len(homes) > 1})
    return {"ok": True, "big_tags": list(vocab.keys()), "big_tag": big, "resolved": out,
            "vocab_size": sum(len(v.get("tags", [])) for v in vocab.values())}


def config_cmd(payload):
    """看 / 改配置。让每个实例自己调成顺手的样子。"""
    cfg = _load_config()
    if payload.get("set"):
        cfg = _merge(cfg, payload["set"])
        try:
            _ensure_dir()
            tmp = CONFIG_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=1)
            os.replace(tmp, CONFIG_FILE)
        except Exception as e:
            return {"ok": False, "error": "写配置失败: %s" % e}
    return {"ok": True, "path": CONFIG_FILE, "config": cfg}


_TS_FULL = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


def dump(_payload):
    """轻量导出：给"补语气标签"这类批处理挑候选用。只读。"""
    with _Lock():
        db = _read_unlocked()
    return {"ok": True, "total": len(db), "items": [{
        "id": m.get("id"),
        "ts": m.get("timestamp"),
        "big": m.get("big_tag") or "",
        "entity": m.get("entity") or "",
        "arousal": m.get("arousal"),
        "tone": m.get("tone"),
        "text": str(m.get("text") or "")[:70],
    } for m in db]}


def context(payload):
    """给一条记忆，捞出它前后几分钟的原话——判断语气要看上下句。

    只看时间窗内的真实记录，不改任何东西。
    """
    win = int(payload.get("window") or 6)  # 分钟
    ts = str(payload.get("ts") or "").strip()
    if not ts and payload.get("id"):
        with _Lock():
            db = _read_unlocked()
        for m in db:
            if m.get("id") == payload.get("id"):
                ts = str(m.get("timestamp") or "")
                break
    t0 = parse_time(ts)
    if not t0:
        return {"ok": False, "error": "需要 ts 或 id"}
    lo = t0 - datetime.timedelta(minutes=win)
    hi = t0 + datetime.timedelta(minutes=win)
    rows = []
    for r in _iter_raw():
        rt = parse_time(r.get("ts"))
        if not rt or rt < lo or rt > hi:
            continue
        rows.append(r)
    rows.sort(key=lambda r: str(r.get("ts") or ""))
    if len(rows) > 16:
        # 只留离目标时间最近的 16 条
        rows.sort(key=lambda r: abs((parse_time(r.get("ts")) - t0).total_seconds()))
        rows = sorted(rows[:16], key=lambda r: str(r.get("ts") or ""))
    return {"ok": True, "ts": ts, "count": len(rows), "rows": [{
        "ts": r.get("ts"),
        "role": r.get("role") or "user",
        "text": str(r.get("text") or "")[:120],
    } for r in rows]}


def retone(payload):
    """补/改一条记忆的语气四件套。只动 tone 字段，别的都不碰。"""
    mid = str(payload.get("id") or "").strip()
    tone = _norm_tone(payload.get("tone"))
    if not mid:
        return {"ok": False, "error": "缺 id"}
    if not tone:
        return {"ok": False, "error": "tone 不合法（stance/scene/quote 至少要有一个）"}
    with _Lock():
        db = _read_unlocked()
        hit = None
        for m in db:
            if m.get("id") == mid:
                hit = m
                break
        if hit is None:
            return {"ok": False, "error": "找不到 " + mid}
        hit["tone"] = tone
        _write_unlocked(db)
    return {"ok": True, "id": mid, "tone": tone}


def audit(_payload):
    """体检：把「只到日期」「缺字段」的条目列出来，供补正。只读。"""
    with _Lock():
        db = _read_unlocked()
    bad_time, bad_field = [], []
    for m in db:
        ts = str(m.get("timestamp") or "")
        if not _TS_FULL.match(ts) or ts.endswith(" 00:00:00"):
            bad_time.append({"id": m.get("id"), "ts": ts,
                             "text": str(m.get("text") or "")[:28]})
        missing = [k for k in ("big_tag", "entity", "small_tags") if not m.get(k)]
        if missing:
            bad_field.append({"id": m.get("id"), "ts": ts,
                              "missing": missing,
                              "text": str(m.get("text") or "")[:28]})
    return {"ok": True, "total": len(db),
            "date_only": bad_time, "missing_fields": bad_field}


def stats(_payload):
    with _Lock():
        db = _read_unlocked()
    by_month = {}
    for m in db:
        key = str(m.get("timestamp", ""))[:7]
        by_month[key] = by_month.get(key, 0) + 1
    recent = sorted(db, key=lambda m: str(m.get("timestamp", "")), reverse=True)[:3]

    raw_files, raw_bytes = [], 0
    for p in _raw_files():
        try:
            raw_bytes += os.path.getsize(p)
            raw_files.append(os.path.basename(p))
        except Exception:
            pass

    hits = _read_hits()
    cold = [m for m in db if not hits.get(str(m.get("id")))]
    hot_pairs = [((hits.get(str(m.get("id"))) or {}).get("n", 0), m) for m in db
                 if hits.get(str(m.get("id")))]
    hot = sorted(hot_pairs, key=lambda x: x[0], reverse=True)[:3]

    suggestions = []
    if len(db) >= 20 and len(cold) / max(len(db), 1) > 0.6:
        suggestions.append("六成以上记忆从没被召回：可能标签太偏，或 strict 门太严")
    no_big = [m for m in db if not m.get("big_tag")]
    if len(db) >= 10 and len(no_big) / len(db) > 0.5:
        suggestions.append("过半记忆没有大标签：分类是空的，检索只能靠小标签")
    if raw_bytes > 20 * 1024 * 1024:
        suggestions.append("原始库超过 20MB：可以 memory_archive 压一下")
    if not suggestions:
        suggestions.append("暂无明显问题")

    return {
        "ok": True,
        "total": len(db),
        "cold": len(cold),
        "config": _load_config(),
        "suggestions": suggestions,
        "hot": [{"id": m.get("id"), "n": n, "preview": str(m.get("text", ""))[:30]} for n, m in hot],
        "db": DB,
        "raw_dir": RAW_DIR,
        "raw_files": raw_files,
        "raw_bytes": raw_bytes,
        "by_month": by_month,
        "recent": [{"id": m.get("id"), "ts": m.get("timestamp"), "preview": str(m.get("text", ""))[:40]}
                   for m in recent],
    }


def forget(payload):
    mid = str(payload.get("id") or "").strip()
    if not mid:
        return {"ok": False, "error": "缺少 id"}
    with _Lock():
        db = _read_unlocked()
        left = [m for m in db if str(m.get("id")) != mid]
        if len(left) == len(db):
            return {"ok": False, "error": "正式库里没有这条 id（原始库不能单条删，按月份归档）"}
        _write_unlocked(left)
    return {"ok": True, "removed": 1, "total": len(left)}


def archive(payload):
    days = int(payload.get("days") or ARCHIVE_AFTER_DAYS)
    cutoff = (_now().replace(tzinfo=None) - datetime.timedelta(days=days)).strftime("%Y-%m")
    done = []
    for p in _raw_files():
        if p.endswith(".gz"):
            continue
        if os.path.basename(p)[:7] >= cutoff:
            continue
        try:
            with open(p, "rb") as src, gzip.open(p + ".gz", "wb") as dst:
                dst.write(src.read())
            os.remove(p)
            done.append(os.path.basename(p) + " -> .gz")
        except Exception as e:
            done.append(os.path.basename(p) + " 失败: " + str(e))
    return {"ok": True, "archived": done, "cutoff": cutoff}


PAUSE_FILE = os.path.join(os.path.dirname(DB), "PAUSE")


def _paused():
    """有 PAUSE 文件 = 全局静默：不读、不写、不召回。

    这样“开一个完全没有记忆的对话”不用改配置、不用重启 ——
    新建一个 PAUSE 文件即可，删掉就恢复。
    """
    try:
        return os.path.exists(PAUSE_FILE)
    except Exception:
        return False


COMMANDS = {"capture": capture, "save": save, "recall": recall, "tags": tags_cmd,
            "config": config_cmd, "handoff": handoff, "miss": miss, "persona": persona, "triage": triage,
            "stats": stats, "audit": audit, "dump": dump, "context": context, "retone": retone, "forget": forget, "archive": archive}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "stats"
    if cmd not in COMMANDS:
        print(json.dumps({"ok": False, "error": "未知命令: " + cmd}, ensure_ascii=False))
        return 2
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except Exception as e:
        print(json.dumps({"ok": False, "error": "入参不是合法 JSON: %s" % e}, ensure_ascii=False))
        return 2
    if _paused() and cmd in ("capture", "save", "recall"):
        # 静默返回空，不给模型任何“记忆存在”的暗示
        empty = {"ok": True, "paused": True}
        if cmd == "recall":
            empty.update({"total": 0, "matched": 0, "returned": 0,
                          "curated": 0, "raw": 0, "memories": []})
        else:
            empty.update({"added": 0, "skipped": 0, "captured": 0, "total": 0})
        print(json.dumps(empty, ensure_ascii=False))
        return 0

    try:
        result = COMMANDS[cmd](payload)
    except Exception as e:
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
