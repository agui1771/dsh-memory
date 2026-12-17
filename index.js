// dsh-memory —— 把「长期记忆」做成 DSH 原生工具 + 自动召回钩子。
//
// 设计要点（和 V15 的 Flask 版相比）：
//   · 不起 HTTP 服务：每次调用 spawn 一个 python3 进程，跑完就退出。
//     没有端口、没有守护、没有 0.0.0.0，也就不用担心并发写覆盖。
//   · 不做"理解"：抽词/归一化由模型在调用工具时给出，
//     插件这一侧只负责搬运 JSON —— 读取路径上零模型调用。
//   · 自动召回只在长对话触发，每次最多 2 条，同一会话不重复注入。
//
// 记忆库放在 /sdcard/dsh/memory/memory_db.json（人和 App 都能看）。
//
// 多人场景（QQ 群、客服、家庭共享）：每条记忆可以带 owner，
// 检索时给了 owner 就只看属于他的。不填则全局可见（兼容老数据）。

import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawn, spawnSync } from 'node:child_process'
import { defineTool } from '@deepseek-ai/dsh-tools'

export const name = 'memory'
export const inject = ['tools', 'systemPrompt']

const SELF_DIR = path.dirname(fileURLToPath(import.meta.url))

/** 先找用户可编辑的那份，再退回插件自带的那份。 */
function resolveCli() {
  const cands = [
    process.env.DSH_MEMORY_CLI,
    '/sdcard/dsh/memory/memory.py',
    path.join(SELF_DIR, 'memory.py'),
  ].filter(Boolean)
  for (const p of cands) {
    try { if (fs.existsSync(p)) return p } catch (e) { /* 下一个 */ }
  }
  return path.join(SELF_DIR, 'memory.py')
}
const CLI = resolveCli()

/** 自检文件：Android 上沿用 .dsh-phone，其它平台落 ~/.dsh/memory。 */
function resolveHud() {
  const cands = ['/sdcard/.dsh-phone', path.join(os.homedir(), '.dsh', 'memory')]
  for (const p of cands) {
    try { if (fs.existsSync(p)) return p } catch (e) { /* 下一个 */ }
  }
  return path.join(os.homedir(), '.dsh', 'memory')
}
const HUD = resolveHud()

// 自动召回的开关与阈值（环境变量可临时关掉，排查问题时不至于没法停）
const AUTO = process.env.DSH_MEMORY_AUTO !== '0'
// 自动召回只在「这个会话被压缩过」之后才启用。
// 1M 窗口下，历史本来就都在，提前召回是净增；
// 真正需要它的是压缩之后——细节被摘要吃掉，记忆来补。
const AUTO_ON_UNCOMPACTED = process.env.DSH_MEMORY_FORCE_AUTO === '1'
const AUTO_LIMIT = 2
// 两笔账，别混在一个池子里：
//   AUTO_MAX_CHARS 是「每条主件」的正文额度（原话、细节，python 侧也按 chars 截）
//   AUTO_NEAR_CHARS 是「邻居钩子」的额度，单独一笔，不从正文里扣
const AUTO_MAX_CHARS = 400
const AUTO_NEAR_CHARS = 240
// 兜底：整段的硬上限，防止满库都是同伙时把消息撑爆
const AUTO_HARD_CHARS = 2000

/** 调一次 CLI：stdin 送 JSON，stdout 收 JSON。失败抛异常（会变成模型可见的 isError）。 */
function cli(cmd, payload = {}, timeoutMs = 10000) {
  if (!fs.existsSync(CLI)) {
    throw new Error('找不到记忆 CLI：' + CLI + '（插件安装时应该把它拷过去）')
  }
  const r = spawnSync('python3', [CLI, cmd], {
    input: JSON.stringify(payload),
    encoding: 'utf8',
    timeout: timeoutMs,
    maxBuffer: 8 * 1024 * 1024,
  })
  if (r.error) throw new Error('调用 python3 失败：' + r.error.message)
  const out = (r.stdout || '').trim()
  if (!out) {
    throw new Error('记忆 CLI 没有输出（stderr: ' + (r.stderr || '').slice(0, 300) + '）')
  }
  let data
  try {
    data = JSON.parse(out)
  } catch (e) {
    throw new Error('记忆 CLI 输出不是 JSON：' + out.slice(0, 200))
  }
  if (data.ok === false) throw new Error(data.error || '记忆 CLI 返回失败')
  return data
}

/** 每轮把用户原话异步写进原始库。不阻塞、失败不吵。 */
function captureAsync(text, sessionId, role) {
  if (!text) return
  try {
    const p = spawn('python3', [CLI, 'capture'], { stdio: ['pipe', 'ignore', 'ignore'] })
    p.on('error', () => { /* 静默：原始库写不进去不该影响对话 */ })
    p.stdin.on('error', () => {})
    p.stdin.end(JSON.stringify({ events: [{ role: role || 'user', text: text, session: sessionId || '' }] }))
    p.unref()
  } catch (e) { /* 同上 */ }
}

function sessionKey(session) {
  try {
    return String(session.id || session.sessionId || session.key || '')
  } catch (e) {
    return ''
  }
}

/** 近邻行：同一件事旁边的几条，缩进挂在下面。
 *  只给钩子（十几个字）+ 标签 + id，不给正文——想看哪条按 id 点开。
 *  手动召回（render）和自动召回都用这一份，别再各写一份。 */
function nearLines(m) {
  const out = (m.near || []).map(
    (n) => '　↳ [' + String(n.ts || '').slice(5, 16) + '] '
      + ((n.tags && n.tags.length) ? '〔' + n.tags.join('·') + '〕 ' : '')
      + (n.hook || n.text || '')
      + (n.id ? '　<' + n.id + '>' : '')
  )
  if (m.near_more) out.push('　↳ …还有 ' + m.near_more + ' 条同伙（要用就按实体再问一次）')
  return out
}

/** 深挖结果：只呈证据和候选，不替模型下结论。 */
function renderDeep(d) {
  if (!d) return ''
  if (d.ok === false) return '\n\n【深挖失败】' + String(d.error || '未知错误').slice(0, 300)
  const lines = ['', '【深挖 · mode=deep】第 ' + (d.hop === 1 ? 1 : 2) + ' 跳，'
    + (d.queries || 0) + ' 次查询']
  const cand = d.answer_candidates || []
  if (cand.length) {
    lines.push('候选值（要模型自己判断，不是结论）：')
    for (const c of cand) {
      lines.push('- ' + c.val + (c.status === 'cancelled' ? '  ⚠已取消（见 ' + (c.id || '') + '）' : '')
        + '  [' + c.id + ']' + (c.sent ? ' «' + String(c.sent).slice(0, 100) + '»' : ''))
    }
  }
  const ev = d.evidence || []
  if (ev.length) {
    lines.push('证据（原文片段）：')
    for (const x of ev.slice(0, 6)) {
      lines.push('- [' + String(x.ts || '').slice(0, 16) + '] (' + x.id + ') '
        + String(x.text || '').replace(/\s+/g, ' ').slice(0, 180))
    }
  }
  for (const n of (d.notes || [])) {
    lines.push('- [信·' + (n.kind || 'note') + '] (' + n.id + ') ' + String(n.text || '').slice(0, 120))
  }
  return lines.join('\n')
}

/** 把检索结果渲染成一段文本。 */
function render(data) {
  if (!data.memories || data.memories.length === 0) {
    const head = '没有命中任何记忆。' + (data.total ? '（库共 ' + data.total + ' 条）' : '（库是空的）')
    return head + renderDeep(data.deep)
  }
  const lines = data.memories.map((m) => {
    let tag = ''
    if (m.src === 'raw') tag = (m.role === 'assistant' ? '[我说的·未整理] ' : '[原始记录·未整理] ')
    else if (m.rel === 'current') tag = '[当前] '
    else if (m.rel === 'history') tag = '[历史] '
    const big = m.big_tag ? '〔' + m.big_tag + '〕' : ''
    const near = nearLines(m)
    return tag + '[' + String(m.ts).slice(0, 10) + ']' + big + ' ' + m.text
      + (near.length ? '\n' + near.join('\n') : '')
  })
  const tail = data.truncated
    ? '\n（命中 ' + data.matched + ' 条，只取最相关/最新的 ' + data.returned + ' 条）'
    : ''
  return lines.join('\n') + tail + renderDeep(data.deep)
}

/** 探一次 python3，拿不到就把原因写进自检文件（工具调用时还会再报一次）。 */
function pythonVersion() {
  try {
    const r = spawnSync('python3', ['-V'], { encoding: 'utf8', timeout: 5000 })
    if (r.error) return { ok: false, why: r.error.message }
    if (r.status !== 0) return { ok: false, why: (r.stderr || '').trim() || ('exit ' + r.status) }
    return { ok: true, why: ((r.stdout || '') + (r.stderr || '')).trim() }
  } catch (err) {
    return { ok: false, why: String(err && err.message ? err.message : err) }
  }
}

/** 异步跑一次 python3（不阻塞事件循环）：退出码 0 返回 stdout，否则 null。 */
function runPy(args, timeoutMs, maxOut = 4 * 1024 * 1024) {
  return new Promise((resolve) => {
    let out = ''
    let over = false
    let done = false
    let killer = null
    const finish = (v) => {
      if (done) return
      done = true
      if (killer) clearTimeout(killer)
      resolve(v)
    }
    let p
    try { p = spawn('python3', args, { stdio: ['ignore', 'pipe', 'ignore'] }) } catch (e) { finish(null); return }
    killer = setTimeout(() => { try { p.kill('SIGKILL') } catch (e) {} finish(null) }, timeoutMs)
    p.stdout.setEncoding('utf8')
    p.stdout.on('data', (d) => {
      if (over) return
      out += d
      if (out.length > maxOut) { over = true; out = '' }
    })
    p.on('error', () => finish(null))
    p.on('close', (code) => finish(code === 0 && !over ? out : null))
  })
}

export function apply(ctx) {
  selfStages.clear()
  const py = pythonVersion()
  writeSelf('loaded', 'python=' + (py.ok ? py.why : 'MISSING: ' + py.why))
  try {
    installTools(ctx)
  } catch (e) {
    writeSelf('tools-failed', String(e && e.message ? e.message : e))
  }
  try {
    installPolicy(ctx)
  } catch (e) {
    writeSelf('policy-failed', String(e && e.message ? e.message : e))
  }
  try {
    installAutoRecall(ctx)
  } catch (e) {
    writeSelf('auto-failed', String(e && e.message ? e.message : e))
  }
}

function installTools(ctx) {
  const tools = [
    defineTool({
      name: 'memory_recall',
      description: '从长期记忆库检索。**先给实体和标签，比给查询词更准**：'
        + '实体是"谁/什么"（车、老王、英语培训班），标签是"干了什么"（维修、报名、送花）。'
        + '实在拆不出来时才用 query，让本地按二字切片兜底。'
        + '时间范围用 start/end（YYYY-MM-DD 或带时分秒都行）；'
        + '要汇总/统计时 summary=true（放宽到 10 条，按时间倒序）。'
        + '返回的是干净原文，不是摘要——直接引用即可，不要二次加工。'
        + '若某条带〔大标签〕且是同一个词的不同义项，按当前语境选一个。',
      parameters: {
        query: { type: 'string', description: '兜底用：自然语言查询（仅在给不出实体/标签时）' },
        ids: {
          type: 'array', items: { type: 'string' },
          description: '按 id 点开（近邻行末尾的 <id>）。给这个就只返回这几条全文，别的都不查',
        },
        entities: { type: 'array', items: { type: 'string' }, description: '核心对象，如 ["车","老王"]' },
        tags: { type: 'array', items: { type: 'string' }, description: '动作或状态，如 ["维修"]' },
        start: { type: 'string', description: '起始时间（含）' },
        end: { type: 'string', description: '结束时间（含，只给日期时自动补到 23:59:59）' },
        summary: { type: 'boolean', description: '汇总模式：放宽到 10 条并按时间倒序' },
        limit: { type: 'number', description: '返回条数，默认 4（汇总 10），上限 20' },
        owner: {
          type: 'string',
          description: '多人场景下只看属于谁的记忆（QQ 群/客服/家庭共享）。不填 = 看全部',
        },
        big_tag: { type: 'string', description: '只在这一个大标签里查（粗筛，先缩小范围）' },
        scope: {
          type: 'string',
          enum: ['auto', 'curated', 'raw'],
          description: 'auto=默认（正式库优先，问旧事且正式库不足时才翻原始库）；'
            + 'curated=只查正式库；raw=强制翻原始库（含已归档的旧月份）',
        },
        deep: {
          type: 'boolean',
          description: '深挖：普通召回不够、或题目需要沿着线索找好几跳时传 true（必须同时给 query）。'
            + '会跑两跳检索、时间/对话邻条和关系门，最多约 24 次本地查询，慢一些。'
            + '默认 false；普通召回够用就别开。返回值会标 mode=deep，是证据不是结论。',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute(args) {
        const a = args || {}
        return render(cli('recall', a, a.deep ? 30000 : 10000))
      },
    }),

    defineTool({
      name: 'memory_tags',
      description: '写入之前先问一次词表：这些标签库里有没有？'
        + '返回「标准词」或「候选词」。**能在候选里挑到就复用，别新建**——'
        + '同义词各占一个坑，库越大越乱。',
      parameters: {
        tags: { type: 'array', items: { type: 'string' }, required: true, description: '你想用的标签，如 ["修车","报销"]' },
        big_tag: { type: 'string', description: '限定在某个大标签下查，如 "生活"' },
      },
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute(args) {
        const d = cli('tags', args || {})
        const lines = (d.resolved || []).map((r) => {
          if (r.how === 'exact' || r.how === 'alias' || r.how === 'contains') {
            const sh = r.shared ? '（多义：' + (r.homes || []).join(' / ') + '，写入时要指定大标签）' : ''
          return '- ' + r.input + ' → ' + r.canonical + '（已有，直接用）' + sh
          }
          const c = (r.candidates && r.candidates.length) ? r.candidates.join(' / ') : '无候选'
          return '- ' + r.input + ' → 新词，候选：' + c
        })
        return '大标签：' + (d.big_tags || []).join(' / ')
          + '（词表共 ' + (d.vocab_size || 0) + ' 个词）\n' + lines.join('\n')
      },
    }),

    defineTool({
      name: 'memory_save',
      description: '往长期记忆库写一条或多条。**标签由你给**，插件不替你抽词。'
        + 'entity 是核心对象，tags 是动作/状态数组，timestamp 不给就用当前时间。'
        + '只记"结论/事实/决定"，不要记过程、寒暄、测试数据。'
        + '**每轮回答前都应检查：这一轮有没有值得记的？有就写一条，没有就跳过。**'
        + '同一天同实体同标签且文本几乎相同的会被当成重复自动跳过。',
      parameters: {
        events: {
          type: 'array',
          description: '要写入的事件数组',
          items: {
            type: 'object',
            properties: {
              text: { type: 'string', description: '干净原文（一句话说清楚，别带语气词）' },
              timestamp: { type: 'string', description: '发生时间，YYYY-MM-DD HH:MM:SS' },
              entity: { type: 'string', description: '核心对象' },
              tags: { type: 'array', items: { type: 'string' }, description: '动作或状态' },
              status: { type: 'string', enum: ['done', 'planned', 'cancelled'] },
              big_tag: { type: 'string', description: '大标签（固定几类：资产财务/工作事业/个人成长/生活/健康/社交/出行/AI人设）' },
              arousal: { type: 'number', description: '唤起度 0~1，只影响多难忘，不参与匹配。被骂/表白/吵架给 0.7~1，日常 0.1~0.3' },
              kind: {
                type: 'string',
                enum: ['state', 'event'],
                description: 'state=会变的状态（住哪、工作、体重、感情），同一 subject 只保留最新一条为"当前"；'
                  + 'event=发生过的事（修车、报名、见面），全部保留。默认 event',
              },
              subject: {
                type: 'string',
                description: '世界线的名字，同一 subject 的记忆会按时间排成一条线。不填就用 entity',
              },
              owner: {
                type: 'string',
                description: '这条记忆属于谁（多人/群聊场景用）。不填 = 全局可见',
              },
              event: {
                type: 'string',
                description: '**这件事叫什么**（不是"关于谁"）。同一次谈话里的几段共享同一个事件名，'
                  + '检索时靠它认亲、把同一件事的碎片摊在一起。不同的事必须写不同的名字——'
                  + '写错会把两件事挂成一伙，宁可不填。例：「减刑游戏」「第一次拍脸」',
              },
            },
            additionalProperties: false,
          },
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute(args) {
        const d = cli('save', args || {})
        return '写入 ' + d.added + ' 条，跳过重复 ' + d.skipped + ' 条，库现有 ' + d.total + ' 条。'
          + (d.ids && d.ids.length ? '\nid: ' + d.ids.join(', ') : '')
      },
    }),

    defineTool({
      name: 'memory_stats',
      description: '看记忆库有多大、按月分布、最近 3 条是什么（只回前 40 字，不会把全文吐出来）。',
      parameters: {},
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute() {
        const d = cli('stats', {})
        const months = Object.entries(d.by_month || {}).sort().map(([k, v]) => k + ': ' + v).join('  ')
        const recent = (d.recent || []).map((r) => '- [' + r.ts + '] ' + r.preview + '… (' + r.id + ')').join('\n')
        const rawInfo = (d.raw_files && d.raw_files.length)
          ? d.raw_files.join(', ') + '（' + Math.round((d.raw_bytes || 0) / 1024) + ' KB）'
          : '（空）'
        const coldInfo = d.cold ? '冷记忆（从未被召回）：' + d.cold + ' 条' : '全部都被召回过大'
        return '正式库：' + d.total + ' 条\n文件：' + d.db + '\n按月：' + (months || '（空）')
          + '\n最近：\n' + (recent || '（空）')
          + '\n' + coldInfo + '\n\n原始库：' + rawInfo + '\n目录：' + d.raw_dir
      },
    }),

    defineTool({
      name: 'memory_forget',
      description: '按 id 删掉一条记忆。id 从 memory_recall / memory_stats 里拿。',
      parameters: { id: { type: 'string', required: true, description: '要删除的记忆 id' } },
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute(args) {
        const d = cli('forget', args || {})
        return '已删除，库现有 ' + d.total + ' 条。'
      },
    }),

    defineTool({
      name: 'memory_archive',
      description: '把超过 N 天的原始记录压成 .gz。无损压缩（解压后一字不差），'
        + '压完仍然能检索，只是文件变小。默认 60 天。'
        + '平时不用管；原始库太大、或想整理时再调。',
      parameters: { days: { type: 'number', description: '超过多少天就归档，默认 60' } },
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute(args) {
        const d = cli('archive', args || {}, 30000)
        const list = (d.archived || [])
        return list.length ? '已归档：\n' + list.join('\n') : '没有需要归档的文件（均未超过 ' + (args && args.days ? args.days : 60) + ' 天）。'
      },
    }),
  ]

  const ok = []
  const failed = []
  for (const t of tools) {
    try {
      ctx.tools.register(t)
      ok.push(t.name)
    } catch (e) {
      failed.push(t.name + ': ' + (e && e.message ? e.message : String(e)))
    }
  }
  writeSelf('tools', 'registered=' + ok.length + '/' + tools.length + '\nnames=' + ok.join(',')
    + '\nfailed=' + JSON.stringify(failed))
}

// ── 记忆使用规则 ───────────────────────────────────────────────────
//
// 为什么要塞进系统提示：AGENTS.md 在 App 启动时会被覆盖（实测），
// 靠写文件记规则会每次重启失效。系统提示段是随插件走的，不会丢。
// 代价是每轮多几十个 token —— 换来的是"该记的时候真的会记"。

const POLICY = [
  '## 长期记忆',
  '',
  '每轮回答之前，先看这一轮里有没有下面三类东西：',
  '1. 决定/结论（"就这么办"）；',
  '2. 长期有效的偏好（不吃什么、习惯、称呼、工作方式）；',
  '3. 具体事实（人名、时间、金额、路径、项目名）。',
  '',
  '**有 → 调 memory_save 写一条**：一句话干净原文 + entity + tags；',
  '状态类（住哪、工作、体重）用 kind="state"，事件类用 kind="event"。',
  '**没有 → 不写。** 禁止为了测试或演示写入。',
  '',
  '问到旧事（"上次""以前""还记得"）调 memory_recall；',
  '绝对不要写入密码、验证码、密钥、身份证号、银行卡号。',
].join('\n')

function installPolicy(ctx) {
  const sp = ctx && ctx.systemPrompt
  if (!sp || typeof sp.section !== 'function') {
    writeSelf('policy', 'systemPrompt 不可用，跳过（工具描述里仍有提示）')
    return
  }
  sp.section({ name: 'memory:policy', order: 900, text: POLICY, interpolate: false })
  writeSelf('policy', 'ok')
}

// ── 自动召回 ───────────────────────────────────────────────────────
//
// 只做一件事：长对话里，把"和这句话最像的 1~2 条旧记忆"塞进这一步的输入。
// 三条刹车：① 只在 step 1 注入；② 每会话每条只注入一次；
//          ③ 总长度硬上限，超了就截。

const seen = new WeakMap()
const compactState = new WeakMap()   // session -> { scanned, hit }
let autoState = 'pending'

/** 增量扫描会话事件，看有没有发生过压缩（compaction/end）。 */
function wasCompacted(session) {
  let st = compactState.get(session)
  if (!st) { st = { scanned: 0, hit: false }; compactState.set(session, st) }
  if (st.hit) return true
  try {
    const seq = Number(session.seq || 0)
    for (let i = Math.max(st.scanned, 0); i < seq; i++) {
      const ev = session.eventAt(i)
      if (ev && ev.type === 'compaction/end') { st.hit = true; break }
    }
    st.scanned = seq
  } catch (e) { /* 拿不到就当没压缩过 */ }
  return st.hit
}

function installAutoRecall(ctx) {
  if (!AUTO) autoState = 'disabled'

  // ── 注意力层（联想，链.py）────────────────────────────────────
  // 2026-12-15 用户说「注意力插件也接进检索吧」，随后纠正：
  //   这层不是主检索的补充（不是给得少才补位），是把注意力散开、让我有更宽的视野。
  // 所以它不跟主检索抢位置，也不等主检索空了才开：每轮只要词链过线就带上一份。
  // 12-07 曾接过一次（注入段【联想 · 不是证据】），后来插件被重装覆盖了；这次重接。
  // 它不是检索引擎，只是一条可能的路——十个词、每个词的分、记录 id；不能当事实证明。
  // 注意力脚本与数据目录：环境变量 > /sdcard/dsh/memory/attention > 包内 attention/。
  // 数据要自己建（见 attention/要改的地方.md）；没数据时这一块静默不注入。
  const ATT_BASE = (() => {
    const cands = [
      process.env.DSH_MEMORY_ATTENTION_DIR,
      '/sdcard/dsh/memory/attention',
      path.join(SELF_DIR, 'attention'),
    ].filter(Boolean)
    for (const p of cands) {
      try { if (fs.existsSync(path.join(p, '链.py'))) return p } catch (e) { /* 下一个 */ }
    }
    return path.join(SELF_DIR, 'attention')
  })()
  const ATT = process.env.DSH_MEMORY_ATTENTION !== '0'
  const attSeen = new WeakMap()
  const attentionBlock = async (query, session) => {
    if (!ATT || !query || query.length < 4) return ''
    const out = await runPy([path.join(ATT_BASE, '链.py'), '--json', query.slice(0, 120)], 15000)
    if (!out) return ''
    let d
    try { d = JSON.parse(out) } catch (e) { return '' }
    const words = (d['词'] || []).filter((w) => w && w['词'])
    if (!words.length) return ''
    if (Number(words[0]['分'] || 0) < 0.15) return ''
    let set = attSeen.get(session)
    if (!set) { set = new Set(); attSeen.set(session, set) }
    const sig = words.map((w) => w['词']).join('|')
    if (set.has(sig)) return ''
    set.add(sig)
    // 注入规格（打包/注入规格.md）：注意力层上下文成本 ~150 字。
    // 链照旧给十个词（起点+中间候选+终点），词是给我选的，不能砍；
    // 所以压的是格式：只留词和分数，不带 rid，整块 ≤150 字。
    const parts = []
    for (const w of words.slice(0, 10)) {
      const p = w['词'] + String(w['分'] ?? '')
      if (parts.length && (14 + parts.join(' → ').length + p.length + 2 > 132)) break
      parts.push(p)
    }
    return '【联想 · 不是证据】\n'
      + '词：' + parts.join(' → ') + '\n'
      + '不是证据；按断言放行不按词放行。'
  }

  // ── 铺 800 词：放视野，不是检索 ─────────────────────────────
  // 2026-12-15 用户指出：只接了链（收，十个词），少了铺（放，800 词四档）。
  // 铺每一轮都按这句话落一份 铺.md；800 词不原样塞进上下文（贵、空壳多），
  // 只给一行指针 + 怎么读。想宽的时候自己去 read，从头读到尾，中间不挑，读完再回想。
  const spreadBlock = async (query) => {
    if (!ATT || !query || query.length < 4) return ''
    const out = await runPy([path.join(ATT_BASE, '铺.py'), '--file', query.slice(0, 120)], 20000, 8 * 1024 * 1024)
    if (out === null) return ''
    return '【铺 · 800 词】\n'
      + '这一句已按四档铺好（800 词，第一档留 0~1、其余各留 0~3，上限 6）。\n'
      + '文件：' + path.join(ATT_BASE, '铺.md') + '\n'
      + '它不是证据，是放视野：想宽的时候用 read 把那个文件从头读到尾，中间不挑，读完再回想；不想看可以忽略。'
  }

  ctx.on('agent/pre-step', async (payload, next) => {
    const decision = await next()
    try {
      if (decision.kind === 'reject') return decision
      if (payload.signal && payload.signal.aborted) return decision
      if (payload.step !== 1) return decision

      const agent = payload.agent
      const session = agent && agent.session
      if (!session) return decision

      const query = lastUserText(payload.messages) || lastUserText(decision.messages)
      const sk = sessionKey(session)

      if (AUTO) {
        // ── 落盘：每轮都做，不受任何召回门槛影响 ──
        // 以前这行在"压缩后"判断的后面，结果没压缩的会话一条都不抄。
        if (query) captureAsync(query, sk, 'user')
        // 自己说过的话也留一份：骨架不能只有你说的那一半
        const mine = lastAssistantText(session)
        if (mine) captureAsync(mine, sk, 'assistant')
      }

      const extra = []

      // ── 召回：只有压缩过才做（没压缩时历史全在，塞了是净增）──
      if (AUTO && (AUTO_ON_UNCOMPACTED || wasCompacted(session)) && query && query.length >= 2) {
        // 只查正式库：自动路径上没有归一化，翻原始库只会拿原话硬碰字面
        const data = cli('recall', { query: query, limit: AUTO_LIMIT, scope: 'curated' }, 6000)
        if (data.memories && data.memories.length) {
          let seenSet = seen.get(session)
          if (!seenSet) { seenSet = new Set(); seen.set(session, seenSet) }
          const fresh = data.memories.filter((m) => m.id && !seenSet.has(m.id))
          if (fresh.length) {
            let body = ''
            let nearBudget = AUTO_NEAR_CHARS
            for (const m of fresh) {
              let text = String(m.text || '')
              if (text.length > AUTO_MAX_CHARS) text = text.slice(0, AUTO_MAX_CHARS) + '…'
              // 邻居行从自己那份额度里取，取完就停；正文一个字都不让给它
              let nearPart = ''
              for (const l of nearLines(m)) {
                if (nearPart.length + l.length > nearBudget) break
                nearPart += l + '\n'
                nearBudget -= l.length
              }
              const line = '[' + String(m.ts).slice(0, 10) + '] ' + text
                + (nearPart ? '\n' + nearPart.replace(/\n$/, '') : '') + '\n'
              if (body.length + line.length > AUTO_HARD_CHARS) break
              body += line
              seenSet.add(m.id)
            }
            if (body.trim()) {
              const text = '【长期记忆 · 自动召回】\n'
                + '下面是从记忆库里按相关性取出的片段。与当前对话无关就直接忽略，'
                + '不要强行引用，也不要在回答里复述这段说明。\n' + body
              extra.push({ kind: 'recall', text })
              autoState = 'ok:' + fresh.length
            }
          }
        }
      }

      // ── 注意力层：散开视野，不以主检索多少为前提 ──
      if (query) {
        const [att, spread] = await Promise.all([attentionBlock(query, session), spreadBlock(query)])
        if (att) extra.push({ kind: 'attention', text: att })
        if (spread) extra.push({ kind: 'spread', text: spread })
      }

      if (!extra.length) return decision
      const { createUserMessage } = await import('@deepseek-ai/dsh-llm')
      const msgs = extra.map((e) => createUserMessage({
        content: [{ type: 'text', text: e.text }],
        source: { kind: name, form: 'snapshot', sections: [{ name: 'memory:' + e.kind, text: e.text }] },
      }))
      return { ...decision, messages: [...decision.messages, ...msgs] }
    } catch (e) {
      // 自动召回坏了绝不能拖垮对话本身
      autoState = 'error:' + String(e && e.message ? e.message : e).slice(0, 180)
      return decision
    }
  }, { prepend: true })
  writeSelf('auto', 'ok')
}

/** 翻会话事件，取最近一条助手正文（只要 text 块，不要思考链）。 */
function lastAssistantText(session) {
  try {
    const seq = Number(session.seq || 0)
    for (let i = seq - 1; i >= 0 && i > seq - 300; i--) {
      const ev = session.eventAt(i)
      if (!ev || ev.type !== 'assistant/message') continue
      const msg = ev.data && ev.data.message
      if (!msg || !Array.isArray(msg.content)) continue
      const t = msg.content
        .filter((b) => b && b.type === 'text' && typeof b.text === 'string')
        .map((b) => b.text)
        .join('\n')
        .trim()
      if (t) return t.slice(0, 1200)
    }
  } catch (e) { /* 拿不到就算了 */ }
  return ''
}

/** 从消息数组里取最后一条用户文本。 */
function lastUserText(messages) {
  if (!Array.isArray(messages)) return ''
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]
    if (!m || !Array.isArray(m.content)) continue
    const t = m.content
      .filter((b) => b && b.type === 'text' && typeof b.text === 'string')
      .map((b) => b.text)
      .join('\n')
      .trim()
    if (t) return t
  }
  return ''
}

// 每块状态分开记：以前这个文件只留最后一次 writeSelf 的内容，
// 哪块失败会被后写的一行盖掉（12-15 就因为只看着最后一行，
// 差点以为插件是好的——失败写的是 policy-failed，但没被当回事）。
const selfStages = new Map()

function writeSelf(stage, detail) {
  selfStages.set(stage, String(detail ?? ''))
  try {
    fs.mkdirSync(HUD, { recursive: true })
    const stageLines = [...selfStages].map(([k, v]) => k + ': ' + v.replace(/\s*\n\s*/g, ' | '))
    fs.writeFileSync(path.join(HUD, 'plugin-loaded-memory.txt'),
      'plugin=dsh-memory\ntime=' + new Date().toISOString() + '\n'
      + 'python_cli=' + CLI + '\ncli_exists=' + fs.existsSync(CLI) + '\nauto=' + AUTO + '\n'
      + 'auto_gated_on_compaction=' + (!AUTO_ON_UNCOMPACTED) + '\nauto_state=' + autoState + '\n'
      + stageLines.join('\n') + '\n')
  } catch (e) { /* 自检文件写不了不该让插件失效 */ }
}
