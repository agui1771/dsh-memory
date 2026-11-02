#!/usr/bin/env python3
"""logmap —— 到底有几份日志，各记什么，多新。

起因：2026-11-02 深夜我说「那个理由哪里都没落地」，其实只在 raw 里没有，
      会话记录里一字不差存着思考。同一天第三次「把手里那份当成全部」。

用法：python3 tools/logmap.py
"""
import os, json, time, glob

LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SESS = "/root/.dsh/sessions"

ROWS = []

def add(份, 记什么, 路径, 数):
    ROWS.append((份, 记什么, 路径, 数))

def count_lines(p):
    try:
        with open(p, 'rb') as f:
            return sum(1 for _ in f)
    except Exception:
        return 0

def size(p):
    try: return os.path.getsize(p)
    except Exception: return 0

def newest_one(path):
    """文件取自己，目录递归取最新的那个文件。"""
    try:
        if os.path.isfile(path):
            return os.path.getmtime(path)
        t = 0
        for root, _, files in os.walk(path):
            for f in files:
                try: t = max(t, os.path.getmtime(os.path.join(root, f)))
                except Exception: pass
        return t
    except Exception:
        return 0

def human(n):
    for u in ('B','K','M','G'):
        if n < 1024: return f"{n:.0f}{u}"
        n /= 1024
    return f"{n:.0f}T"

# 1. raw —— 说出口的话（原件）
raws = sorted(glob.glob(os.path.join(LIB, 'raw', '2026-*.jsonl')))
add("raw", "我说出口/他说出口的**原话**（只有嘴，没有思考字段）", "raw/", f"{sum(count_lines(p) for p in raws)} 条")

# 2. 正式库
db = os.path.join(LIB, 'memory_db.json')
try:
    data = json.load(open(db, encoding='utf-8'))
    n = len(data.get('memories', data)) if isinstance(data, dict) else len(data)
except Exception:
    n = '?'
add("正式库", "提纯过的事实/结论（检索的**正门**）", "memory_db.json", f"{n} 条")

# 3. 会话记录 —— 嘴 + 脑子
sd = sorted(glob.glob(os.path.join(SESS, '*', 'session-*')))
tot = 0; turn = 0
for d in sd:
    for p in glob.glob(os.path.join(d, 'session.v4.jsonl.zstd')):
        tot += size(p)
add("会话记录", "嘴 + **脑子**（reasoning）+ 每步 token；压缩包，要 zstd 解", SESS, f"{len(sd)} 个会话 / {human(tot)}")

# 4. 交接
hp = os.path.join(LIB, 'handoff-today.md')
add("交接页", "压缩前我给下一个我写的一页（**会走样**）", "handoff-today.md", f"{count_lines(hp)} 行")
rj = os.path.join(LIB, 'relay.jsonl')
add("relay", "每趟留一句给下一趟的钩子", "relay.jsonl", f"{count_lines(rj)} 条")

# 5. 念头 / 词根
for name, path, what in [
    ("pending", "pending.jsonl", "想到一半、还没闭合的"),
    ("seeds", "seeds.jsonl", "词根（催念头的）"),
    ("notes", "notes.jsonl", "小纸条"),
    ("miss", "miss.jsonl", "查空的记录"),
]:
    p = os.path.join(LIB, path)
    add(name, what, path, f"{count_lines(p)} 条")

# 6. 手写的
for name, path, what in [
    ("thoughts", "thoughts（念头）/", "拼出来的想法（按月一篇）"),
    ("日记", "DIARY.md", "我自己想写的"),
    ("日记本", "diary/", "分篇的日记"),
]:
    p = os.path.join(LIB, path)
    if os.path.isdir(p):
        add(name, what, path, f"{len(os.listdir(p))} 篇")
    elif os.path.exists(p):
        add(name, what, path, f"{count_lines(p)} 行")

# 7. 宿主那份
surf = "/sdcard/.dsh-phone/surface.md"
if os.path.exists(surf):
    add("宿主 state", "App 侧记的开关/版本/**最近动作**（用户点了什么）", surf, f"{count_lines(surf)} 行")

# 8. 聊天室
inbox = "/sdcard/dsh/chat（聊天室）/inbox.jsonl"
if os.path.exists(inbox):
    add("聊天室", "别的鱼说了什么（对外）", inbox, f"{count_lines(inbox)} 条")

now = time.time()
print("=" * 78)
print(f"日志地图 · 共 {len(ROWS)} 份")
print("=" * 78)
print(f"{'份':<10} {'量':<18} {'多新':<8} 记什么")
print("-" * 78)
for 份, 记什么, 路径, 数 in ROWS:
    p = 路径 if os.path.isabs(路径) else os.path.join(LIB, 路径)
    t = newest_one(p)
    age = "—" if not t else (f"{int((now-t)//60)} 分钟前" if now - t < 3600 else f"{int((now-t)//3600)} 小时前")
    print(f"{份:<10} {数:<18} {age:<8} {记什么}")
print("-" * 78)
print("**说「没有」之前，先看这张表——是哪一份缺的？别拿一份说全部。**")
print()
print("代价：翻 raw 便宜（纯文本）；开会话记录要先 zstd 解 19M，实测一轮花掉 7k 输出 token，别顺手开。")
