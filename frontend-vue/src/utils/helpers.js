import { marked } from 'marked'

/* ---------- localStorage（统一 mockmate_ 前缀） ---------- */
export const ls = {
  get(key, fallback = null) {
    try {
      const raw = localStorage.getItem('mockmate_' + key)
      return raw === null ? fallback : raw
    } catch {
      return fallback
    }
  },
  set(key, value) {
    try {
      localStorage.setItem('mockmate_' + key, String(value))
    } catch { /* ignore */ }
  },
  remove(key) {
    try {
      localStorage.removeItem('mockmate_' + key)
    } catch { /* ignore */ }
  },
  getJSON(key, fallback = null) {
    try {
      const raw = localStorage.getItem('mockmate_' + key)
      return raw === null ? fallback : JSON.parse(raw)
    } catch {
      return fallback
    }
  },
  setJSON(key, value) {
    try {
      localStorage.setItem('mockmate_' + key, JSON.stringify(value))
    } catch { /* ignore */ }
  },
}

/* ---------- XSS 转义 ---------- */
export function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

/* ---------- Markdown 渲染（含 XSS 消毒） ---------- */
marked.setOptions({ breaks: true, gfm: true })

// 允许保留的标签白名单（markdown 常见内联/块级元素）
const MD_ALLOWED_TAGS = new Set([
  'P', 'BR', 'HR', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6',
  'STRONG', 'B', 'EM', 'I', 'U', 'S', 'DEL', 'MARK',
  'UL', 'OL', 'LI', 'BLOCKQUOTE', 'PRE', 'CODE',
  'A', 'SPAN', 'DIV', 'TABLE', 'THEAD', 'TBODY', 'TR', 'TH', 'TD',
  'SUP', 'SUB',
])
// 标签上允许保留的属性白名单
const MD_ALLOWED_ATTRS = {
  A: ['href', 'title'],
  CODE: ['class'],
}
// 一律移除的危险标签（含内容）
const MD_DROP_TAGS = new Set([
  'SCRIPT', 'STYLE', 'IFRAME', 'OBJECT', 'EMBED', 'LINK', 'META',
  'FORM', 'INPUT', 'BUTTON', 'TEXTAREA', 'SELECT', 'SVG', 'MATH',
  'BASE', 'NOSCRIPT', 'TEMPLATE', 'AUDIO', 'VIDEO', 'SOURCE',
])

function isSafeUrl(value) {
  const v = String(value ?? '').trim().replace(/[\u0000-\u001F\u007F]/g, '')
  // 仅允许相对路径、锚点、http(s)、mailto；拒绝 javascript:/data:/vbscript: 等
  return /^(https?:\/\/|mailto:|\/|\.\/|\.\.\/|#|[^\s:]+(?:[?#]|$))/.test(v)
}

/**
 * 用浏览器 DOMParser 对 HTML 做白名单消毒，零第三方依赖。
 * 校验环境不可用时（如 SSR）退化为纯文本转义。
 */
export function sanitizeHtml(html) {
  if (typeof DOMParser === 'undefined') return esc(String(html).replace(/<[^>]*>/g, ''))
  try {
    const doc = new DOMParser().parseFromString(`<div id="__root">${html}</div>`, 'text/html')
    const root = doc.getElementById('__root')
    if (!root) return ''
    const walk = (node) => {
      for (const child of Array.from(node.childNodes)) {
        if (child.nodeType === 3) continue // 文本节点原样保留
        if (child.nodeType !== 1) { child.remove(); continue }
        const tag = child.tagName
        if (MD_DROP_TAGS.has(tag)) { child.remove(); continue }
        if (!MD_ALLOWED_TAGS.has(tag)) { child.replaceWith(...Array.from(child.childNodes)); walk(node); continue }
        for (const attr of Array.from(child.attributes)) {
          const name = attr.name.toLowerCase()
          const allowed = MD_ALLOWED_ATTRS[tag] || []
          if (!allowed.includes(name)) { child.removeAttribute(attr.name); continue }
          if ((name === 'href' || name === 'src') && !isSafeUrl(attr.value)) {
            child.removeAttribute(attr.name)
            continue
          }
          if (name === 'href') {
            child.setAttribute('rel', 'noopener noreferrer nofollow')
            child.setAttribute('target', '_blank')
          }
        }
        walk(child)
      }
    }
    walk(root)
    return root.innerHTML
  } catch {
    return esc(String(html).replace(/<[^>]*>/g, ''))
  }
}

export function md(text) {
  try {
    return sanitizeHtml(marked.parse(String(text ?? '')))
  } catch {
    return esc(text)
  }
}

/* ---------- Toast 提示 ---------- */
let _toastTimer = null
export function toast(msg, type = 'info', duration = 2600) {
  let el = document.getElementById('global-toast')
  if (!el) {
    el = document.createElement('div')
    el.id = 'global-toast'
    el.className = 'toast'
    document.body.appendChild(el)
  }
  el.textContent = msg
  el.className = 'toast show toast-' + type
  clearTimeout(_toastTimer)
  _toastTimer = setTimeout(() => {
    el.className = 'toast'
  }, duration)
}

export function closeToast() {
  const el = document.getElementById('global-toast')
  if (el) el.className = 'toast'
}

/* ---------- 通用常量 ---------- */
export const ROUND_NAMES = {
  written: '笔试',
  tech_1: '技术一面',
  tech_2: '技术二面',
  comprehensive: '综合面',
  custom: '自定义练习',
}

export function diffLabel(difficulty) {
  const map = { easy: '简单', medium: '中等', hard: '困难' }
  return map[difficulty] || ''
}

export function formatDateTime(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (isNaN(d.getTime())) return String(iso)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export function formatDate(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (isNaN(d.getTime())) return String(iso)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

/* ---------- 评分颜色 ---------- */
// 10 分制（标准面试引擎）
export function scoreColor(score) {
  const s = Number(score)
  if (s >= 7) return 'var(--green)'
  if (s >= 4) return 'var(--yellow)'
  return 'var(--red)'
}

// 100 分制（拟真面试引擎）—— 修复此前误用 10 分制阈值导致恒定绿色的问题
export function scoreColor100(score) {
  const s = Number(score)
  if (!Number.isFinite(s)) return 'var(--text2)'
  if (s >= 85) return 'var(--green)'
  if (s >= 60) return 'var(--yellow)'
  return 'var(--red)'
}

// 统一量纲的分数归一化：把任意来源分数转成 0-100（供跨引擎对比/绘图）
export function toScore100(score, sourceScale = '0-10') {
  if (score === null || score === undefined || score === '') return null
  const s = Number(score)
  if (!Number.isFinite(s)) return null
  const v = sourceScale === '0-100' ? s : s * 10
  return Math.max(0, Math.min(100, Math.round(v * 10) / 10))
}

/* ---------- 文件下载 ---------- */
export function downloadText(filename, text) {
  const blob = new Blob([text], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}
