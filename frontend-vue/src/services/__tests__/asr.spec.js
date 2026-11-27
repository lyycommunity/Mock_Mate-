import { describe, it, expect } from 'vitest'
import {
  VoiceState,
  voiceStateTransition,
  asrReducer,
  shouldProcessMessage,
  shouldHandleTKey,
} from '../asr'

describe('ASR 状态机', () => {
  it('任何活跃状态都能通过 cancel 收敛（修复 stop 卡死 bug）', () => {
    expect(voiceStateTransition(VoiceState.REQUESTING_PERMISSION, 'cancel')).toBe(VoiceState.STOPPING)
    expect(voiceStateTransition(VoiceState.CONNECTING, 'cancel')).toBe(VoiceState.STOPPING)
    expect(voiceStateTransition(VoiceState.RECORDING, 'cancel')).toBe(VoiceState.STOPPING)
  })

  it('停止态与错误态可通过 cancel/cleanup_done 回到 IDLE', () => {
    expect(voiceStateTransition(VoiceState.STOPPING, 'cleanup_done')).toBe(VoiceState.IDLE)
    expect(voiceStateTransition(VoiceState.STOPPING, 'cancel')).toBe(VoiceState.IDLE)
    expect(voiceStateTransition(VoiceState.ERROR, 'reset')).toBe(VoiceState.IDLE)
  })

  it('IDLE 不会接受 press_t 以外的事件', () => {
    expect(voiceStateTransition(VoiceState.IDLE, 'press_t')).toBe(VoiceState.REQUESTING_PERMISSION)
    expect(voiceStateTransition(VoiceState.IDLE, 'cancel')).toBe(null)
  })

  it('未知事件返回 null 而非崩溃', () => {
    expect(voiceStateTransition(VoiceState.RECORDING, 'bogus')).toBe(null)
  })
})

describe('ASR Reducer', () => {
  it('partial/final/speech_end/reset 正确聚合文本', () => {
    let s = { finalText: '', partialText: '', awaitingFinal: false }
    s = asrReducer(s, { type: 'partial', text: '你好' })
    expect(s.partialText).toBe('你好')
    s = asrReducer(s, { type: 'speech_end' })
    expect(s.awaitingFinal).toBe(true)
    s = asrReducer(s, { type: 'final', text: '你好' })
    expect(s.finalText).toBe('你好 ')
    expect(s.partialText).toBe('')
    s = asrReducer(s, { type: 'reset' })
    expect(s.finalText).toBe('')
  })
})

describe('消息与快捷键过滤', () => {
  it('丢弃其他会话的消息', () => {
    expect(shouldProcessMessage({ sessionId: 'other', type: 'final' }, 'mine', VoiceState.RECORDING)).toBe(false)
  })
  it('IDLE 下仅允许 error 消息', () => {
    expect(shouldProcessMessage({ type: 'final' }, 'mine', VoiceState.IDLE)).toBe(false)
    expect(shouldProcessMessage({ type: 'error' }, 'mine', VoiceState.IDLE)).toBe(true)
  })
  it('非 IDLE/RECORDING 状态不响应 T 键', () => {
    const evt = { ctrlKey: false, repeat: false, isComposing: false, target: { tagName: 'BODY' } }
    expect(shouldHandleTKey(evt, 'mock', true, VoiceState.CONNECTING)).toBe(false)
    expect(shouldHandleTKey(evt, 'mock', true, VoiceState.RECORDING)).toBe(true)
  })
})
