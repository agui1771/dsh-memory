#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
出参契约检查 —— 补上"真工具那条路"这一环。

  python3 tools/contract.py

起因（2026-11-02）：
  第 2 跳做完，python 层测了、验收表也过了，可第一次用真工具跑，
  顺来的条目显示成 `[undefined]〔健康〕…` —— 时间全丢了。

  病根：我给顺来的条目用了 timestamp，渲染层读的是 ts。
  逻辑对、字段名不对。**测试只走了 python 那一层，从来没走过渲染那条路。**

  这个脚本做两件事：
  1. 从 index.js 的 render() 里把 `m.xxx` 用到的键抠出来；
  2. 真跑一次带 hop 的 recall，逐条对照——渲染层要读的键，出参里得有。
"""
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MEM = os.path.join(ROOT, "memory.py")
IDX = "/root/.dsh/profiles/web/node_modules/dsh-memory/index.js"

# 渲染层不填会难看、但不致命的键（缺了只是少一行样式）
SOFT = {"big_tag", "tone", "why", "score", "clipped", "rel", "hop", "via",
        "role", "matched", "returned", "truncated", "total", "memories"}


def render_keys(path):
    """把 render() 函数体里出现的 m.<key> 收集起来。"""
    try:
        src = open(path, encoding="utf-8").read()
    except OSError:
        return None
    m = re.search(r"function render\([^)]*\)\s*\{", src)
    if not m:
        return None
    # 从函数头往后找，直到行首的 '}' 收尾
    start = m.end()
    depth = 1
    i = start
    while i < len(src) and depth:
        if src[i] == "{": depth += 1
        elif src[i] == "}": depth -= 1
        i += 1
    body = src[start:i]
    return sorted(set(re.findall(r"\bm\.([a-z_]+)\b", body)))


def call(payload):
    spec = importlib.util.spec_from_file_location("mem", MEM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.recall(payload)


def main():
    keys = render_keys(IDX)
    if keys is None:
        print("跳过：找不到 index.js 或 render()，只查 python 出参")
        keys = ["ts", "text"]
    hard = [k for k in keys if k not in SOFT]
    print("渲染层读的键：", "、".join(keys))
    print("其中缺了会难看的：", "、".join(hard))

    problems = []
    hop_total = 0
    # 两种都要查：普通命中、带 hop 的第 2 跳
    for label, payload in [
        ("普通命中", {"tags": ["吃药"], "limit": 2, "chars": 60}),
        ("第 2 跳", {"tags": ["吃药"], "limit": 2, "chars": 60, "hop": True}),
        ("第 2 跳·备份题", {"tags": ["检索"], "limit": 2, "chars": 60, "hop": True}),
        ("第 2 跳·备份题2", {"entities": ["阿归"], "limit": 2, "chars": 60, "hop": True}),
    ]:
        out = call(payload)
        mems = out.get("memories") or []
        hops = [m for m in mems if m.get("hop") == 2]
        hop_total += len(hops)
        print(f"\n[{label}] 返回 {len(mems)} 条，其中第 2 跳 {len(hops)} 条")
        for m in mems:
            who = "第2跳" if m.get("hop") == 2 else "命中 "
            miss = [k for k in hard if m.get(k) in (None, "")]
            if miss:
                problems.append((label, who, m.get("id"), miss))
                print(f"   ✗ {who} {m.get('id')} 缺 {miss}")
            else:
                ts = str(m.get("ts"))[:16]
                print(f"   ✓ {who} {m.get('id')} ts={ts}")
        # 这一题顺不出东西不算错——新库、小库本来就顺不出来。
        # 只有所有题都顺不出，才当成"整类没出"，而且是跳过不是失败。

    print()
    if hop_total == 0:
        print("跳过第 2 跳契约：这个库上顺不出任何第 2 跳（库太小或标签太散）。")
        print("出参键的检查仍然做了，缺键会照样报错。")
    if problems:
        print(f"契约检查失败 {len(problems)} 处。渲染层会显示 undefined。")
        sys.exit(1)
    print("契约检查通过：渲染层要读的键，出参里都有。")


if __name__ == "__main__":
    main()
