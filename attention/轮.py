#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轮.py — 一轮一条命令，把三样东西摆到我手边

    境   魄 + 志（偏置：我这会儿是什么状态，该往哪边歪）
    链   十个词 · 每个词的分 · 事件 id · 它周围那句话   → 我顺着写 150 字
    铺   800 词分四档落文件                              → 我读一遍再回想

三样各管一半，不许互相替代：
    链管结构（从哪走到哪），铺管意外（读出来的不是我挑的），境管偏置（有魄/没魄分开挑）。

用法：
    python3 轮.py 注意力 稀疏            # 三样都出；铺落 铺.md，不刷屏
    python3 轮.py --铺 注意力 稀疏       # 铺也直接打出来
"""
import os
import sys
import subprocess

# 这一包不是主检索。主的是不做注意力这一层的常规检索，这一套只是补它给不出的东西：
# 一条走过来的线（链），和一片让我自己看见的意外（铺）。
# 所以配额限死：占一轮正向标签的 20%~25%，最多 30%，看问题类型；
# 不需要注意力的问题，这条通道直接关到 0。剩下的 70%~80% 归主检索。
配额 = 0.25
配额上限 = 0.30

BASE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable


def 跑(脚本, 参, 显示=True):
    r = subprocess.run([PY, os.path.join(BASE, 脚本)] + 参,
                       capture_output=True, text=True, encoding="utf-8")
    out = (r.stdout or "") + (r.stderr or "")
    if 显示:
        print(out.rstrip())
    return r.returncode, out


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    要铺 = "--铺" in sys.argv
    if not args:
        print(__doc__)
        return 1

    # 池子会不会长大：每轮扫一眼。数据里有、候选池里没有的词，报一句。
    # （不加 --自动加 就只报不写——加词要人点头，但"有没有新词"不该靠人记得问）
    if os.path.exists(os.path.join(BASE, "加词.py")):
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("加词", os.path.join(BASE, "加词.py"))
            加词 = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(加词)
            new = 加词.新词(打印=False)
            hard = [w for w, df, _ in new if df >= 3]
            if hard:
                print(f"池外新词 {len(new)} 个 · df≥3 的 {len(hard)}：" + "、".join(hard[:10]))
                if "--自动加" in sys.argv:
                    加词.追加(hard, 写=True)
                    print("（已追加，下一轮起可被挑）")
            else:
                print(f"池外新词 {len(new)} 个，df 都不够，不加。")
        except Exception as e:
            print(f"（新词检测跳过：{e}）")

    print("═" * 62)
    print("境")
    print("─" * 62)
    if os.path.exists(os.path.join(BASE, "境.py")):
        rc, out = 跑("境.py", [])
        if rc != 0:
            print("（境跑不通，跳过）")
    else:
        print("（这一包里没带境）")

    print()
    print("═" * 62)
    print("链 · 十个词")
    print("─" * 62)
    跑("链.py", args)

    print()
    print("═" * 62)
    print("铺 · 800 词")
    print("─" * 62)
    _, out = 跑("铺.py", ["--file"] + args, 显示=要铺)
    if not 要铺:
        尾 = [l for l in out.splitlines() if l.startswith("落盘") or l.startswith("共 ")]
        print("\n".join(尾) or out.strip()[-200:])

    print()
    print("─" * 62)
    print("接下来：150 字顺着写，不构造连接。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
