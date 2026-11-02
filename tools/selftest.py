#!/usr/bin/env python3
"""记忆系统的回归测试：每次改完 memory.py 跑一遍。

设计原则：
1. **绝不碰真库**——全程在临时目录里跑，用 DSH_MEMORY_DB 指过去；
2. 每条只测一件小事，挂了能一眼看出坏在哪；
3. 有失败就退出码非 0，方便以后挂到启动检查里。

用法：
    python3 selftest.py            # 全跑
    python3 selftest.py tone miss  # 只跑名字里含这些词的
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.join(os.path.dirname(HERE), "memory.py")
if not os.path.exists(CLI):
    CLI = os.path.join(HERE, "memory.py")

_tmp = tempfile.mkdtemp(prefix="memtest-")
ENV = dict(os.environ, DSH_MEMORY_DB=os.path.join(_tmp, "db.json"), DSH_MEMORY_TZ="8")


def run(cmd, payload=None):
    p = subprocess.run([sys.executable, CLI, cmd],
                       input=json.dumps(payload or {}, ensure_ascii=False),
                       capture_output=True, text=True, env=ENV)
    if not p.stdout.strip():
        raise AssertionError("没有输出；stderr=%s" % (p.stderr[:300],))
    d = json.loads(p.stdout)
    if not d.get("ok", True):
        raise AssertionError("命令失败：%s" % (d.get("error"),))
    return d


def save(text, **kw):
    ev = {"text": text, "entity": kw.pop("entity", "测试对象"),
          "tags": kw.pop("tags", ["测试"]), "big_tag": kw.pop("big_tag", "生活"),
          "timestamp": kw.pop("timestamp", "2026-10-28 00:00:00")}
    ev.update(kw)
    return run("save", {"events": [ev]})


def case_time_parse():
    """宽松时间解析：带分不带秒也要认得（踩过两次的坑）"""
    r = run("context", {"ts": "2026-10-28 04:25"})
    assert "error" not in r, r


def case_time_norm():
    r = run("save", {"events": [{"text": "只给日期的条目应当被体检抓出来",
                                 "entity": "x", "tags": ["测试"],
                                 "big_tag": "生活", "timestamp": "2026-10-20"}]})
    assert any("只到日期" in w for w in r.get("warnings", [])), r


def case_save_recall():
    save("老王把车送修了，花了八百", entity="老王", tags=["维修"])
    d = run("recall", {"entities": ["老王"], "limit": 5})
    assert d["curated"] >= 1, d
    assert any("送修" in m["text"] for m in d["memories"]), d


def case_whole_word():
    """「事件2」不能被「事件20」抢走"""
    save("第20号事件的处理结果", entity="事件20", tags=["测试"])
    save("第2号事件的处理结果", entity="事件2", tags=["测试"])
    d = run("recall", {"entities": ["事件2"], "limit": 5})
    top = d["memories"][0] if d["memories"] else {}
    assert top.get("text", "").startswith("第2号"), d


def case_tone():
    save("她说再给你一次机会，语气是心疼", entity="主人", tags=["承诺"],
         big_tag="AI人设", timestamp="2026-10-28 05:40:00",
         tone={"stance": "心疼", "scene": "深夜", "intensity": 0.8,
               "quote": "再给你一次机会"})
    d = run("recall", {"tone": "心疼", "limit": 5})
    assert d["curated"] >= 1, d
    assert (d["memories"][0].get("tone") or {}).get("stance") == "心疼", d


def case_tone_vocab():
    r = save("语气词不在词表里要报警", entity="x", tags=["测试"],
             tone={"stance": "生气", "scene": "吵架", "quote": "算了"})
    assert any("不在词表" in w for w in r.get("warnings", [])), r


def case_handoff():
    for i in range(5):
        run("handoff", {"action": "set", "doing": "第%d件事" % i, "mood": "平静"})
    d = run("handoff", {"action": "get"})
    assert len(d["items"]) == 3, d
    assert "第4件事" in d["items"][0]["text"], d


def case_miss_dedupe():
    run("miss", {"query": "同一个问题", "why": "empty"})
    again = run("miss", {"query": "同一个问题", "why": "empty"})
    assert again.get("skipped") is True, again


def case_triage_need_time():
    d = run("triage", {"query": "完全不存在的词组合"})
    assert d["verdict"] == "?", d


def case_triage_curated():
    d = run("triage", {"query": "老王"})
    assert d["verdict"] == "C", d


def case_clip_offset():
    long_text = "很长的一段话" * 60
    save(long_text, entity="长文", tags=["测试"])
    d = run("recall", {"entities": ["长文"], "chars": 50})
    t = d["memories"][0]["text"]
    assert t.endswith("chars=0") or "offset=" in t, t
    d2 = run("recall", {"entities": ["长文"], "chars": 50, "offset": 50})
    assert "第 51~" in d2["memories"][0]["text"], d2


def case_explain():
    save("解释得分用的条目", entity="解释", tags=["测试"])
    d = run("recall", {"entities": ["解释"], "explain": True})
    m = d["memories"][0]
    assert "score" in m and isinstance(m["why"], list) and m["why"], m
    assert any("实体" in w for w in m["why"]), m


def case_persona():
    """设定库：能加、能读，且**不污染普通检索**"""
    run("persona", {"action": "add", "category": "说话", "sub": "腔调样本",
                    "text": "（尾巴一甩）这句是腔调", "source": "测试"})
    d = run("persona", {"action": "read"})
    assert d["count"] >= 1, d
    assert any("腔调" in it["text"] for cat in d["groups"].values()
               for arr in cat.values() for it in arr), d
    r = run("recall", {"query": "这句是腔调", "limit": 5})
    assert r["curated"] == 0, r


def case_strict():
    d = run("recall", {"query": "天气怎么样", "limit": 5})
    for m in d["memories"]:
        assert m.get("src") == "curated", m


def case_audit_clean():
    d = run("audit", {})
    assert isinstance(d["date_only"], list) and isinstance(d["missing_fields"], list), d


def case_forget():
    r = save("这条待会要删掉", entity="临时", tags=["测试"])
    mid = r["ids"][0]
    run("forget", {"id": mid})
    d = run("recall", {"entities": ["临时"], "limit": 5})
    assert not any(m["id"] == mid for m in d["memories"]), d


CASES = [(name[5:], fn) for name, fn in sorted(globals().items())
         if name.startswith("case_")]


def main():
    want = sys.argv[1:]
    failed, skipped = [], 0
    for name, fn in CASES:
        if want and not any(w in name for w in want):
            skipped += 1
            continue
        try:
            fn()
            print("  ok   %s" % name)
        except AssertionError as e:
            failed.append((name, str(e)[:200]))
            print("  FAIL %s\n       %s" % (name, str(e)[:200]))
    print("\n%d 个用例，%d 通过，%d 失败，%d 跳过"
          % (len(CASES), len(CASES) - len(failed) - skipped, len(failed), skipped))
    shutil.rmtree(_tmp, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
