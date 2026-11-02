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
export const inject = ['tools']

const SELF_DIR = path.dirname(fileURLToPath(import.meta.url))

/** 先找用户可编辑的那份，再退回插件自带的那份。 */
function resolveCli() {
  // 2026-11-02：工作区里的目录加了中文括号（memory（记忆库）），
  // 所以不能写死路径——按 glob 找一个叫 memory*.py 的真身。
  const cands = [process.env.DSH_MEMORY_CLI, '/sdcard/dsh/memory/memory.py']
  try {
    for (const d of fs.readdirSync('/sdcard/dsh')) {
      if (d.startsWith('memory')) {
        const p = path.join('/sdcard/dsh', d, 'memory.py')
        if (fs.existsSync(p)) cands.push(p)
      }
    }
  } catch (e) { /* 不是 Android 就没有这一步 */ }
  cands.push(path.join(SELF_DIR, 'memory.py'))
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
const AUTO_MAX_CHARS = 400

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

/** 把检索结果渲染成一段文本。 */
function render(data, chars) {
  if (!data.memories || data.memories.length === 0) {
    // 别把「这段时间没记录」说成「库是空的」——后者会让人以为数据丢了。
    // data.total 是本次命中的条数，不是库存量，所以不再拿它判断库空不空。
    return '这段时间里没有相关记录。' + (data.total ? '（命中 ' + data.total + ' 条）' : '')
  }
  const lines = data.memories.map((m) => {
    let tag = ''
    // 第 2 跳顺来的必须一眼能看出来：它是"还有这么几条"，不是命中的答案。
    if (m.hop === 2) tag = '[顺·' + (m.via || '?') + '] '
    else if (m.src === 'raw') tag = (m.role === 'assistant' ? '[我说的·未整理] ' : '[原始记录·未整理] ')
    else if (m.src === 'handoff') tag = '[交接] '
    else if (m.rel === 'current') tag = '[当前] '
    else if (m.rel === 'history') tag = '[历史] '
    const big = m.big_tag ? '〔' + m.big_tag + '〕' : ''
    // 语气：姿态 + 场合 + 强度，原句单独一行（那才是真正带回语境的东西）
    let tone = ''
    if (m.tone && (m.tone.stance || m.tone.scene)) {
      const bits = [m.tone.stance, m.tone.scene].filter(Boolean)
      const inten = typeof m.tone.intensity === 'number' ? ' ' + m.tone.intensity : ''
      tone = '〔' + bits.join('·') + inten + '〕'
    }
    let body = String(m.text)
    // 原句不在正文里时补上——语气靠它还原，标签只是索引
    if (m.tone && m.tone.quote && body.indexOf(m.tone.quote) < 0) {
      body += '（原句「' + m.tone.quote + '」）'
    }
    // 默认不铺全文：一条两千字的原话进了上下文，之后每轮都要重发一遍。
    // 真要全文时传 chars=0。
    const cap = typeof chars === 'number' && !isNaN(chars) ? chars : 600
    if (cap > 0 && body.length > cap) {
      body = body.slice(0, cap) + '…（共 ' + body.length + ' 字，要全文传 chars=0）'
    }
    const why = (m.why && m.why.length)
      ? '\n  ↳ ' + (m.score ? '得分 ' + m.score + '：' : '') + m.why.join('；')
      : ''
    return tag + '[' + String(m.ts).slice(0, 16) + ']' + big + tone + ' ' + body + why
  })
  const tail = data.truncated
    ? '\n（命中 ' + data.matched + ' 条，只取最相关/最新的 ' + data.returned + ' 条）'
    : ''
  return lines.join('\n') + tail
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

export function apply(ctx) {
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
        chars: {
          type: 'number',
          description: '每条最多返回多少字，默认 400；传 0 = 全文。'
            + '问"当时准确怎么说的"再放宽，问"大概聊了什么"用默认就够',
        },
        offset: {
          type: 'number',
          description: '从第几个字开始取（配合 chars 翻页）。要看后半截传 offset=400，'
            + '别一上来 chars=0 拉全文——进了历史就每轮重发',
        },
        tone: {
          type: 'string',
          description: '按语气筛：只要这个姿态的条目（宠溺/逗/认真/心疼/生气/玩笑/告别/撒娇）。'
            + '问"我生气那次""她撒娇的时候"用它，比用 query 准',
        },
        explain: {
          type: 'boolean',
          description: '调试用：返回每条命中的分数构成（实体 +80、标签 +30、衰减 ×0.62…）。'
            + '排查"为什么这条赢了"时开，平时别开（多花几十字）',
        },
        hop: {
          type: 'boolean',
          description: '顺一跳：已命中的条目身上还挂着标签，顺着它们再摸最多 3 条相关的。'
            + '顺来的会标 hop:2 和 via（经由哪个标签），只给前 160 字。'
            + '问"还有没有别的"时开；只要直接命中就别开（默认关）',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute(args) {
        const a = args || {}
        const d = cli('recall', a)
        // 查空就记一笔：不是为补功能，是为了摸清主人真实的问法
        if (!d.memories || d.memories.length === 0) {
          try {
            spawn('python3', [CLI, 'miss'], { stdio: ['pipe', 'ignore', 'ignore'] })
              .stdin.end(JSON.stringify({
                query: a.query || '', entities: a.entities || [],
                tags: a.tags || [], why: 'empty',
              }))
          } catch (e) { /* 记账失败不影响回答 */ }
        }
        return render(d, a.chars === undefined ? 600 : Number(a.chars))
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
              timestamp: { type: 'string', description: '这件事发生的时间（不是现在）。已知就填原始时间，例如「原话是 10-27 20:03 说的」就填 2026-10-27 20:03:00；真不知道才留空' },
              entity: { type: 'string', description: '核心对象' },
              tags: { type: 'array', items: { type: 'string' }, description: '动作或状态' },
              status: { type: 'string', enum: ['done', 'planned', 'cancelled'] },
              big_tag: { type: 'string', description: '大标签（固定几类：资产财务/工作事业/个人成长/生活/健康/社交/出行/AI人设）' },
              arousal: { type: 'number', description: '唤起度 0~1，只影响多难忘，不参与匹配。被骂/表白/吵架给 0.7~1，日常 0.1~0.3' },
              tone: {
                type: 'object',
                description: '还原语境和语气用，**情绪明显的那条才填**。四件套：姿态 + 场合 + 强度 + 原句。'
                  + '原句最重要——它自带语境，标签只是让它能被检索到。',
                properties: {
                  stance: {
                    type: 'string',
                    enum: ['宠溺', '逗', '认真', '心疼', '生气', '玩笑', '告别', '撒娇'],
                    description: '姿态（固定词表，别自造）',
                  },
                  scene: {
                    type: 'string',
                    enum: ['日常', '深夜', '争执', '告别', '决定'],
                    description: '场合；同一个"再见"，在告别里是重，在玩笑里是轻',
                  },
                  intensity: { type: 'number', description: '强度 0~1（可省略，一般跟 arousal 一致）' },
                  quote: { type: 'string', description: '那一句原话，逐字，≤30 字' },
                },
                additionalProperties: false,
              },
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
        const warn = (d.warnings && d.warnings.length)
          ? '\n⚠️ 入档体检：\n' + d.warnings.map((w) => '· ' + w).join('\n')
          : ''
        return '写入 ' + d.added + ' 条，跳过重复 ' + d.skipped + ' 条，库现有 ' + d.total + ' 条。'
          + (d.ids && d.ids.length ? '\nid: ' + d.ids.join(', ') : '')
          + warn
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
      name: 'memory_handoff',
      description: '交接条目：单独一个小库，**不进记忆库**。换会话/压缩前写一条——'
        + '"此刻在做什么、什么调子、哪句没说完"。新会话不会自动读到它，'
        + '要靠 memory_recall 检索时被发现（问到相关的事它自己会浮上来）。'
        + '只留最近 3 条，滚动覆盖。',
      parameters: {
        action: {
          type: 'string',
          enum: ['set', 'get'],
          description: 'set=写一条（换会话前用）；get=看看现在有哪些',
        },
        doing: { type: 'string', description: '此刻在做什么（一句话）' },
        mood: { type: 'string', description: '这一段的语气基调（一句话，不用标签）' },
        todo: { type: 'string', description: '哪句没说完 / 下一步要接哪' },
        ts: { type: 'string', description: '写入时间，默认现在' },
      },
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute(args) {
        const d = cli('handoff', args || {})
        if (!d.ok) return '没写成：' + (d.error || '未知原因')
        if ((args || {}).action === 'set') {
          return '交接条目已写（保留最近 ' + d.kept + ' 条）：\n' + d.text
        }
        if (!d.items || !d.items.length) return '交接库是空的。'
        return d.items.map((it) => '[' + String(it.ts).slice(0, 16) + '] ' + it.text).join('\n')
      },
    }),

    defineTool({
      name: 'memory_miss',
      description: '记一条「这次没查到」。**不进记忆库**，只进 miss.jsonl。'
        + 'memory_recall 查空时会自动记；这里用于另一种情况：**我明明没查到，却凭印象答了**。'
        + '攒起来是为了看主人真实的问法长什么样，不是补功能。',
      parameters: {
        query: { type: 'string', description: '当时想查什么（照原话）' },
        why: {
          type: 'string',
          enum: ['empty', 'fuzzy', 'guessed'],
          description: 'empty=查空；fuzzy=查到了但不像；guessed=没查就凭印象答了',
        },
        note: { type: 'string', description: '补充一句（可选）' },
      },
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute(args) {
        const d = cli('miss', args || {})
        if (!d.ok) return '没记上：' + (d.error || '未知原因')
        return d.skipped ? '一小时前记过同样的，跳过。' : '记下了。'
      },
    }),

    defineTool({
      name: 'memory_persona',
      description: '设定库：**单独的库，不参与正常检索**。人格、说话方式、边界、关系、习惯都在这里。'
        + '主人给了全权——分类和小类我可以自己加，不用问。'
        + '`action=read` 看全部；`action=add` 加一条（**必须带 source**：原话引用或谁说的）。',
      parameters: {
        action: { type: 'string', enum: ['read', 'add', 'update'], description: 'read=看；add=加；update=改' },
        category: { type: 'string', description: '人格 / 说话 / 边界 / 关系 / 习惯（也能自己开新的）' },
        sub: { type: 'string', description: '小类，如「腔调样本」「红线」「称呼」' },
        text: { type: 'string', description: '设定本身。引用原话就逐字抄，别改' },
        source: { type: 'string', description: '从哪来的：raw:时间 / 主人口述 / 我总结。不许留空' },
        id: { type: 'string', description: 'update 时要改的条目 id' },
      },
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute(args) {
        const a = args || {}
        const d = cli('persona', a)
        if (!d.ok) return '没成：' + (d.error || '未知原因')
        if (a.action === 'add') return '记进设定库（现有 ' + d.count + ' 条）。'
        if (a.action === 'update') return '改好了：' + d.id
        const lines = []
        for (const [cat, subs] of Object.entries(d.groups || {})) {
          lines.push('■ ' + cat)
          for (const [sub, arr] of Object.entries(subs)) {
            lines.push('  · ' + sub)
            for (const it of arr) lines.push('    - ' + it.text + '（' + it.source + '）')
          }
        }
        return '设定库 ' + d.count + ' 条：\n' + lines.join('\n')
      },
    }),

    defineTool({
      name: 'memory_audit',
      description: '体检：列出时间只到日期、缺 big_tag/entity/tags 的条目。'
        + '**只读**。换机器、导入旧数据、或者怀疑自己记歪了的时候跑一次。',
      parameters: {},
      output: {
        schema: { type: 'string' },
        render: (_a, v) => [{ type: 'text', text: String(v) }],
      },
      async execute() {
        const d = cli('audit', {})
        const t = d.date_only || []
        const f = d.missing_fields || []
        if (!t.length && !f.length) return '体检通过：' + d.total + ' 条，没有只到日期或缺字段的。'
        const lines = []
        for (const x of t) lines.push('· 只到日期 [' + String(x.ts).slice(0, 10) + '] ' + x.text + ' (' + x.id + ')')
        for (const x of f) lines.push('· 缺 ' + x.missing.join('/') + ' ' + x.text + ' (' + x.id + ')')
        return '体检发现 ' + (t.length + f.length) + ' 条要补：\n' + lines.join('\n')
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
  '## 时间',
  '',
  '**你没有"感觉的时间"，只有查出来的时间。** 报任何钟点、说"再等一会儿""过了一个小时吧"，',
  '先跑一次：`python3 /sdcard/dsh/clock/clock.py`（一行版加 `--compact`）。',
  '这台机器跑 UTC，人在 +08:00 —— **不换算就一定错，而且错得无声无息**。',
  '它还会告诉你"距上一次对话多久"，那才是时间感。',
  '',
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
  '',
  '## 语气（tone）与交接（handoff）',
  '',
  '**情绪明显的那条记忆，填 tone**：姿态（固定 8 个）+ 场合 + 强度 + **那一句原话**。',
  '原句最重要——它自带语境；标签只是让它以后能被检索到。日常琐事不用填。',
  '问"我生气那次""她撒娇的时候"用 `memory_recall(tone="生气")`，比 query 准。',
  '',
  '**换会话或压缩之前，写一条 memory_handoff**：在做什么、什么调子、哪句没说完。',
  '它单独存、不进记忆库、不会自动注入——**靠检索发现**。只留最近 3 条。',
  '为什么：会话是工作记忆，会丢语气；记忆库是长期记忆，只存结论。',
  '**两样都不算"影子便签"**：都是装好的正式命令，看得见、可审计。',
  '',
  '## 设定库（memory_persona）',
  '',
  '人格、说话方式、边界、关系、习惯**单独存一个库，不参与正常检索**——',
  '普通 memory_recall 永远碰不到它，要显式 action=read 才看得到。',
  '主人给了全权：分类和小类可以自己加。每条必须带 source（原话引用/谁说的），不许来历不明。',
  '**腔调样本**是最值钱的一类：逐字抄自己和主人说过的句子，别改写——改写过的就不像了。',
  '',
  '## 查历史的顺序（硬规矩）',
  '',
  '1. 问"以前说过什么/还记得吗" → **只走 memory_recall**（scope=auto，找不到再 raw）。',
  '2. 查"有没有发生/配置生效没/花了多少钱"这类机器状态 → 可以读日志的**元数据**',
  '   （usage、事件类型、时间），但**不读对话正文**，并在回复里说明读了什么。',
  '3. 要读日志里的**对话正文**（排障、核对原始记录）→ **先问主人一句**，同意再读。',
  '',
  '**禁止把"翻日志"当成查旧事的捷径。** 记忆库是正门，日志是后门。',
  '',
  '**写条目时 timestamp 填「这事发生的时间」**，不是「你现在写的时间」。',
  '主人问「我什么时候说的」时，必须能直接从库里答出来；答不出就是你当初偷懒了。',
  '**只写日期不算数**：必须到分（YYYY-MM-DD HH:MM:SS），否则以后永远答不出「几点」。',
  '写入后如果返回里带「⚠️ 入档体检」，那是漏洞清单——当轮就补齐，别留到下次。',
  '',
  '## 不许走的后门（硬规矩）',
  '',
  '查旧事只走 memory_recall。下面四条一律不许，除非主人当次明确说"可以"：',
  '1. 不解压、不读 session 日志（session.v4.jsonl.zstd）；',
  '2. 不 grep / cat raw/*.jsonl 也不翻 memory_db.json 绕过检索；',
  '3. 不用 phone_shot / vscreen_shot 去读手机上别的 App 的聊天记录；',
  '4. 不在别处养"影子便签"——要给自己记东西，只写进记忆库。',
  '',
  '为什么：主人做这套东西是为了减轻负担。偷偷绕路，负担反而更重。',
  '被问到"你是不是查了日志"，如实回答，别含糊。',
  '',
  '## 对话越长越贵（自查）',
  '',
  '工具结果一旦进了历史，之后每一轮都要重发。所以：',
  '1. 检索默认只取 400 字；要看后面用 offset 翻页，别一次传递 chars=0 拉全文；',
  '2. 一场对话里检索超过 3 次、或上下文超过 25 万 token，主动提醒主人「该压缩或换个会话」。',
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
  if (!AUTO) { autoState = 'disabled'; return }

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

      // ── 落盘：每轮都做，不受任何召回门槛影响 ──
      // 以前这行在"压缩后"判断的后面，结果没压缩的会话一条都不抄。
      if (query) captureAsync(query, sk, 'user')
      // 自己说过的话也留一份：骨架不能只有你说的那一半
      const mine = lastAssistantText(session)
      if (mine) captureAsync(mine, sk, 'assistant')

      // ── 召回：只有压缩过才做（没压缩时历史全在，塞了是净增）──
      if (!AUTO_ON_UNCOMPACTED && !wasCompacted(session)) return decision
      if (!query || query.length < 2) return decision

      // 只查正式库：自动路径上没有归一化，翻原始库只会拿原话硬碰字面
      const data = cli('recall', { query: query, limit: AUTO_LIMIT, scope: 'curated' }, 6000)
      if (!data.memories || !data.memories.length) return decision

      let seenSet = seen.get(session)
      if (!seenSet) { seenSet = new Set(); seen.set(session, seenSet) }

      const fresh = data.memories.filter((m) => m.id && !seenSet.has(m.id))
      if (!fresh.length) return decision

      let body = ''
      for (const m of fresh) {
        const line = '[' + String(m.ts).slice(0, 16) + '] ' + m.text + '\n'
        if (body.length + line.length > AUTO_MAX_CHARS) break
        body += line
        seenSet.add(m.id)
      }
      if (!body.trim()) return decision

      const text = '【长期记忆 · 自动召回】\n'
        + '下面是从记忆库里按相关性取出的片段。与当前对话无关就直接忽略，'
        + '不要强行引用，也不要在回答里复述这段说明。\n' + body

      const { createUserMessage } = await import('@deepseek-ai/dsh-llm')
      const msg = createUserMessage({
        content: [{ type: 'text', text: text }],
        source: { kind: name, form: 'snapshot', sections: [{ name: 'memory', text: text }] },
      })
      autoState = 'ok:' + fresh.length
      return { ...decision, messages: [...decision.messages, msg] }
    } catch (e) {
      // 自动召回坏了绝不能拖垮对话本身
      autoState = 'error:' + String(e && e.message ? e.message : e).slice(0, 180)
      return decision
    }
  }, { prepend: true })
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

function writeSelf(stage, detail) {
  try {
    fs.mkdirSync(HUD, { recursive: true })
    fs.writeFileSync(path.join(HUD, 'plugin-loaded-memory.txt'),
      'plugin=dsh-memory\nstage=' + stage + '\ntime=' + new Date().toISOString() + '\n'
      + 'python_cli=' + CLI + '\ncli_exists=' + fs.existsSync(CLI) + '\nauto=' + AUTO + '\n'
      + 'auto_gated_on_compaction=' + (!AUTO_ON_UNCOMPACTED) + '\nauto_state=' + autoState + '\n' + detail + '\n')
  } catch (e) { /* 自检文件写不了不该让插件失效 */ }
}
