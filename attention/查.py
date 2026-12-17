#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""词表向量库 · 查询层

用法（模块）：
    import 查
    q = 查.库()
    q.余弦("稀疏", "注意力")
    q.近("注意力", k=10)              # 词表里离它最近的词
    q.倾斜(["注意力","稀疏"], 词表)    # 给一批词打分：cos/√df

用法（命令行）：
    python3 查.py 余弦 稀疏 注意力
    python3 查.py 近 注意力 12
    python3 查.py 倾斜 注意力 稀疏
"""
import os
import sys
import json
import math
import struct

BASE = os.path.dirname(os.path.abspath(__file__))
GGUF = "/root/llm/models/Qwen3-0.6B-Q4_K_M.gguf"

VSIZE = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


def rstr(f):
    n = struct.unpack('<Q', f.read(8))[0]
    return f.read(n).decode('utf-8', 'ignore')


def rval(f, t):
    if t in VSIZE:
        b = f.read(VSIZE[t])
        if t == 6:
            return struct.unpack('<f', b)[0]
        if t == 4:
            return struct.unpack('<I', b)[0]
        if t == 5:
            return struct.unpack('<i', b)[0]
        if t == 10:
            return struct.unpack('<Q', b)[0]
        if t == 11:
            return struct.unpack('<q', b)[0]
        return b
    if t == 8:
        return rstr(f)
    if t == 9:
        et = struct.unpack('<I', f.read(4))[0]
        n = struct.unpack('<Q', f.read(8))[0]
        return [rval(f, et) for _ in range(n)]
    raise ValueError(t)


def bytes_to_unicode():
    bs = list(range(ord("!"), ord("~") + 1)) + \
         list(range(ord("¡"), ord("¬") + 1)) + \
         list(range(ord("®"), ord("ÿ") + 1))
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return dict(zip(bs, [chr(c) for c in cs]))


B2U = bytes_to_unicode()


def deq_q6_K(bs):
    ql = bs[0:128]
    qh = bs[128:192]
    sc = [struct.unpack('<b', bs[192 + i:193 + i])[0] for i in range(16)]
    d = struct.unpack('<e', bs[208:210])[0]
    out = [0.0] * 256
    qlp = qhp = isp = 0
    for j in range(2):
        for l in range(32):
            q1 = ((ql[qlp + l] & 0xF) | (((qh[qhp + l] >> 0) & 3) << 4)) - 32
            q2 = ((ql[qlp + l + 32] & 0xF) | (((qh[qhp + l] >> 2) & 3) << 4)) - 32
            q3 = ((ql[qlp + l] >> 4) | (((qh[qhp + l] >> 4) & 3) << 4)) - 32
            q4 = ((ql[qlp + l + 32] >> 4) | (((qh[qhp + l] >> 6) & 3) << 4)) - 32
            b = j * 128
            out[b + l] = d * sc[isp] * q1
            out[b + l + 32] = d * sc[isp + 2] * q2
            out[b + l + 64] = d * sc[isp + 4] * q3
            out[b + l + 96] = d * sc[isp + 6] * q4
        qlp += 64
        qhp += 32
        isp += 8
    return out


class 库:
    def __init__(self):
        self.words = json.load(open(os.path.join(BASE, "词.json"), encoding="utf-8"))
        meta = json.load(open(os.path.join(BASE, "元.json"), encoding="utf-8"))
        self.dim = meta["dim"]
        self.scale = meta["scale"]
        self.df = meta["df"]
        self.idx = {w: i for i, w in enumerate(self.words)}
        self.buf = open(os.path.join(BASE, "向量.i8"), 'rb').read()
        self.scale128 = meta.get("scale128")
        self.dim128 = meta.get("dim128")
        self.proj_seed = meta.get("proj_seed")
        self._buf128 = None
        self._loaded = False

    # ── 惰性加载 GGUF（只有查表外的词才需要）─────────────
    def _load_gguf(self):
        if self._loaded:
            return
        f = open(GGUF, 'rb')
        assert f.read(4) == b'GGUF'
        struct.unpack('<I', f.read(4))[0]
        nt = struct.unpack('<Q', f.read(8))[0]
        nkv = struct.unpack('<Q', f.read(8))[0]
        meta = {}
        for _ in range(nkv):
            k = rstr(f)
            t = struct.unpack('<I', f.read(4))[0]
            meta[k] = rval(f, t)
        tensors = []
        for _ in range(nt):
            name = rstr(f)
            nd = struct.unpack('<I', f.read(4))[0]
            dims = [struct.unpack('<Q', f.read(8))[0] for _ in range(nd)]
            tt = struct.unpack('<I', f.read(4))[0]
            off = struct.unpack('<Q', f.read(8))[0]
            tensors.append((name, dims, tt, off))
        pos = f.tell()
        align = meta.get("general.alignment", 32)
        self._data_start = (pos + align - 1) // align * align
        toks = meta["tokenizer.ggml.tokens"]
        self.tok_id = {}
        for i, s in enumerate(toks):
            if s not in self.tok_id:
                self.tok_id[s] = i
        self.rank = {}
        for i, m in enumerate(meta["tokenizer.ggml.merges"]):
            a, b = m.split(' ')
            self.rank[(a, b)] = i
        name, dims, tt, toff = [x for x in tensors if x[0] == "token_embd.weight"][0]
        self._toff = toff
        self._rowbytes = (dims[0] // 256) * 210
        self._f = f
        self._cache = {}
        self._loaded = True

    def bpe(self, word):
        self._load_gguf()
        sym = [B2U[b] for b in word.encode('utf-8')]
        while len(sym) > 1:
            best, bi = None, -1
            for i in range(len(sym) - 1):
                r = self.rank.get((sym[i], sym[i + 1]))
                if r is not None and (best is None or r < best):
                    best, bi = r, i
            if bi < 0:
                break
            sym[bi:bi + 2] = [sym[bi] + sym[bi + 1]]
        return [self.tok_id[s] for s in sym if s in self.tok_id]

    def _row(self, tid):
        v = self._cache.get(tid)
        if v is not None:
            return v
        self._f.seek(self._data_start + self._toff + tid * self._rowbytes)
        raw = self._f.read(self._rowbytes)
        v = []
        for b in range(self._rowbytes // 210):
            v.extend(deq_q6_K(raw[b * 210:(b + 1) * 210]))
        self._cache[tid] = v
        return v

    # ── 取一个词的向量 ─────────────────────────────────────
    def 向量(self, w, i8=False):
        """词在库里 → 直接读；不在 → 现算（这样查询词不用预先登记）"""
        i = self.idx.get(w)
        if i is not None:
            b = self.buf[i * self.dim:(i + 1) * self.dim]
            s = self.scale[i]
            if i8:
                return b, s
            return [(x - 128) * s for x in b], 1.0
        tids = self.bpe(w)
        if not tids:
            return None, 1.0
        acc = [0.0] * self.dim
        for t in tids:
            v = self._row(t)
            for k in range(self.dim):
                acc[k] += v[k]
        n = math.sqrt(sum(x * x for x in acc)) or 1.0
        acc = [x / n for x in acc]
        return acc, 1.0

    def 余弦(self, a, b):
        va, _ = self.向量(a)
        vb, _ = self.向量(b)
        if va is None or vb is None:
            return None
        return sum(x * y for x, y in zip(va, vb))

    def 近(self, w, k=10):
        v, _ = self.向量(w)
        if v is None:
            return []
        s = [sum(x * (y - 128) for x, y in zip(v, self.buf[i * self.dim:(i + 1) * self.dim])) * self.scale[i]
             for i in range(len(self.words))]
        order = sorted(range(len(s)), key=lambda i: -s[i])[:k]
        return [(self.words[i], round(s[i], 3)) for i in order]

    def _rows(self):
        """粗排层的 ±1 投影行（种子固定，和建库时同一份）"""
        if not hasattr(self, "_ROWS"):
            import random
            r = random.Random(self.proj_seed)
            self._ROWS = [bytes(1 if r.getrandbits(1) else 0 for _ in range(self.dim))
                          for _ in range(self.dim128)]
        return self._ROWS

    def _proj(self, v):
        rows = self._rows()
        tot = sum(v)
        out = []
        for row in rows:
            pos = sum(x for x, s in zip(v, row) if s)
            out.append(2 * pos - tot)
        n = math.sqrt(sum(x * x for x in out)) or 1.0
        return [x / n for x in out]

    def 倾斜两级(self, labels, words=None, keep=300, idf=True):
        """128 维粗排取前 keep → 1024 维精排。质量与全维一致，成本 1/3。"""
        if self._buf128 is None:
            self._buf128 = open(os.path.join(BASE, "向量128.i8"), "rb").read()
        qs = [self._proj(self.向量(l)[0]) for l in labels if self.向量(l)[0] is not None]
        src = words if words is not None else self.words
        cand = []
        for w in src:
            i = self.idx.get(w)
            if i is None:
                v = self._proj(self.向量(w)[0])
                s = max((sum(x * y for x, y in zip(q, v)) for q in qs), default=0.0)
            else:
                seg = self._buf128[i * self.dim128:(i + 1) * self.dim128]
                sc = self.scale128[i]
                s = max((sum(x * (y - 128) for x, y in zip(q, seg)) * sc for q in qs), default=0.0)
            cand.append((s, w))
        cand.sort(reverse=True)
        pool = [w for _, w in cand[:keep]]
        return self.倾斜(labels, pool, idf=idf)

    def 粗分(self, labels, words=None):
        """128 维粗排分（全库用）。只拿来排序，不拿来当结论。"""
        if self._buf128 is None:
            self._buf128 = open(os.path.join(BASE, "向量128.i8"), "rb").read()
        qs = [self._proj(self.向量(l)[0]) for l in labels]
        src = words if words is not None else self.words
        out = {}
        for w in src:
            i = self.idx.get(w)
            if i is None:
                v = self._proj(self.向量(w)[0])
                out[w] = max((sum(x * y for x, y in zip(q, v)) for q in qs), default=0.0)
            else:
                seg = self._buf128[i * self.dim128:(i + 1) * self.dim128]
                sc = self.scale128[i]
                out[w] = max((sum(x * (y - 128) for x, y in zip(q, seg)) * sc for q in qs), default=0.0)
        return out

    def 倾斜(self, labels, words=None, idf=True):
        """给一批词打分：max(cos) / √df。这就是「显著性图」的一列。"""
        qs = [self.向量(l)[0] for l in labels]
        qs = [q for q in qs if q is not None]
        out = {}
        src = words if words is not None else self.words
        for w in src:
            i = self.idx.get(w)
            if i is None:
                v, _ = self.向量(w)
                s = max((sum(x * y for x, y in zip(q, v)) for q in qs), default=0.0)
            else:
                seg = self.buf[i * self.dim:(i + 1) * self.dim]
                sc = self.scale[i]
                s = max((sum(x * (y - 128) for x, y in zip(q, seg)) * sc for q in qs), default=0.0)
            if idf:
                s = s / math.sqrt(max(1, self.df.get(w, 0)))
            out[w] = s
        return out


def _缺(*名字):
    """这一包只带脚本；数据要自己建。缺东西时说清缺哪个，别抛一堆栈。"""
    miss = [n for n in 名字 if not os.path.exists(os.path.join(BASE, n))]
    if miss:
        print("缺数据：%s" % " ".join(miss))
        print("这一包只带脚本。数据怎么建，看同目录的《要改的地方.md》。")
        return miss
    return []


def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        return 2
    if _缺("词.json", "元.json", "向量.i8", "向量128.i8"):
        return 3
    q = 库()
    if a[0] == "余弦" and len(a) == 3:
        print(q.余弦(a[1], a[2]))
    elif a[0] == "近":
        k = int(a[2]) if len(a) > 2 else 10
        for w, s in q.近(a[1], k):
            print(f"{s:+.3f}  {w}  (df={q.df.get(w,0)})")
    elif a[0] == "倾斜":
        d = q.倾斜(a[1:])
        for w, s in sorted(d.items(), key=lambda x: -x[1])[:25]:
            print(f"{s:+.4f}  {w}  (df={q.df.get(w,0)})")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
