#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从零跑一遍第 2 跳 —— 给别人的鱼看的演示。

不需要你的库。造十条假记忆，自己起一个空库，看着它顺过去。

  python3 tools/demo_hop.py

全程只读+临时库，不碰你的 memory_db.json。
"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
# 脚本放在 tools/ 下时 memory.py 在上一层；平铺时就在同一层
MEM = os.path.join(os.path.dirname(HERE), "memory.py")
if not os.path.exists(MEM):
    MEM = os.path.join(HERE, "memory.py")

ENTRIES = [
    # (实体, 正文, 大标签, 小标签, 时间)
    ("小张", "小张说他明天要去医院复查", "健康", ["复查", "去医院"], "2026-10-01 09:00:00"),
    ("小张", "复查结果没事，医生说三个月后再来", "健康", ["复查"], "2026-10-02 15:00:00"),
    ("小张", "小张换了工作，去了城东那家", "工作事业", ["换工作"], "2026-10-03 10:00:00"),
    ("老王", "老王说他也想去那家医院看看", "健康", ["去医院"], "2026-10-05 11:00:00"),
    ("老王", "老王搬到了城南", "生活", ["搬家"], "2026-10-08 14:00:00"),
    ("我", "我答应小张复查完告诉他一声", "社交", ["答应", "复查"], "2026-10-01 20:00:00"),
    ("我", "我忘了告诉他，他主动问的", "社交", ["答应", "道歉"], "2026-10-09 21:00:00"),
    ("我", "今天天气不错", "生活", ["天气"], "2026-10-10 08:00:00"),
    ("猫", "猫今天不吃饭", "生活", ["猫", "生病"], "2026-10-11 09:00:00"),
    ("猫", "带猫去看了兽医，说是吃多了", "生活", ["猫", "去医院"], "2026-10-12 16:00:00"),
]


def run(cmd, payload):
    p = subprocess.run([sys.executable, MEM, cmd], input=json.dumps(payload, ensure_ascii=False),
                       capture_output=True, text=True)
    if not p.stdout.strip():
        print("CLI 没输出，stderr：", p.stderr[:400])
        sys.exit(1)
    return json.loads(p.stdout)


def main():
    tmp = os.path.join(tempfile.gettempdir(), "hop_demo_db.json")
    if os.path.exists(tmp):
        os.unlink(tmp)
    os.environ["DSH_MEMORY_DB"] = tmp

    print("=" * 60)
    print("1. 造十条假记忆（临时库：" + tmp + "）")
    print("=" * 60)
    events = [{"entity": e, "text": t, "big_tag": b, "tags": tags, "timestamp": ts}
              for (e, t, b, tags, ts) in ENTRIES]
    r = run("save", {"events": events})
    print("写入", r.get("added"), "条，跳过", r.get("skipped"), "条")

    for q, label in [
        ({"entities": ["小张"], "limit": 2, "chars": 60}, "问「小张」"),
        ({"tags": ["复查"], "limit": 2, "chars": 60}, "问「复查」"),
        ({"query": "答应过谁什么", "limit": 2, "chars": 60}, "问「答应过谁什么」"),
    ]:
        print()
        print("=" * 60)
        print("2. " + label)
        print("=" * 60)
        plain = run("recall", dict(q))
        hop = run("recall", dict(q, hop=True))
        print("-- 不开 hop：%d 条" % plain["total"])
        for m in plain["memories"]:
            print("   [%s] %s" % (str(m.get("ts"))[:16], str(m.get("text"))[:46].replace("\n", " ")))
        print("-- 开 hop：%d 条（多出 %d 条顺来的）" % (hop["total"], hop["total"] - plain["total"]))
        for m in hop["memories"]:
            if m.get("hop") == 2:
                print("   [顺·%s] %s  %s" % (m.get("via"), str(m.get("ts"))[:16],
                                              str(m.get("text"))[:42].replace("\n", " ")))

    print()
    print("=" * 60)
    print("3. 想自己试：改 ENTRIES 再跑一遍")
    print("=" * 60)
    print("要点：")
    print("  · 顺来的条目永远带 [顺·标签] 和隔了多久，它不是答案，是提示")
    print("  · 大标签（健康/生活/工作事业…）不当边——它们一挂就是一大片")
    print("  · 只挂一条的标签连不到任何东西，那是你自己词表要归一的地方")


if __name__ == "__main__":
    main()
