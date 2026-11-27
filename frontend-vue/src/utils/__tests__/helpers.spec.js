import { describe, it, expect } from 'vitest'
import { md, sanitizeHtml, scoreColor100, toScore100 } from '../helpers'

describe('统一评分量纲（方案 C2）', () => {
  it('scoreColor100 使用 100 分制阈值', () => {
    expect(scoreColor100(90)).toBe('var(--green)')
    expect(scoreColor100(70)).toBe('var(--yellow)')
    expect(scoreColor100(40)).toBe('var(--red)')
    expect(scoreColor100('bad')).toBe('var(--text2)')
  })

  it('toScore100 按来源量纲归一化', () => {
    expect(toScore100(8, '0-10')).toBe(80)
    expect(toScore100(85, '0-100')).toBe(85)
    expect(toScore100(150, '0-100')).toBe(100)
    expect(toScore100(null, '0-10')).toBeNull()
  })
})

describe('Markdown XSS 消毒', () => {
  it('保留安全的 markdown 标签', () => {
    const html = md('**加粗** 和 `代码`')
    expect(html).toContain('<strong>')
    expect(html).toContain('<code>')
  })

  it('移除 script 标签及其内容', () => {
    const out = sanitizeHtml('<p>安全</p><script>alert(1)</script>')
    expect(out).not.toContain('<script')
    expect(out).not.toContain('alert')
    expect(out).toContain('安全')
  })

  it('移除事件处理器属性', () => {
    const out = sanitizeHtml('<img src="x.png" onerror="alert(1)">')
    expect(out).not.toContain('onerror')
  })

  it('移除 javascript: 伪协议链接', () => {
    const out = sanitizeHtml('<a href="javascript:alert(1)">点击</a>')
    expect(out).not.toContain('javascript:')
    expect(out).toContain('点击')
  })

  it('合法 http 链接保留并加 noopener', () => {
    const out = sanitizeHtml('<a href="https://example.com">链接</a>')
    expect(out).toContain('https://example.com')
    expect(out).toContain('noopener')
  })

  it('markdown 中夹带的 HTML 注入被消毒', () => {
    const out = md('正常文本\n\n<img src=x onerror="window.hacked=1">')
    expect(out).not.toContain('onerror')
    expect(out).toContain('正常文本')
  })
})
