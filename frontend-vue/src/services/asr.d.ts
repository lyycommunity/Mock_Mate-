/**
 * asr.js 的类型声明。
 * 该模块导出若干纯函数、VoiceState 常量，默认导出的是普通对象
 * `{ startStream, stopIfRunning, VoiceState }`（不是 class）。
 */

/** 语音状态机的状态值 */
export declare const VoiceState: {
  readonly IDLE: 'IDLE'
  readonly REQUESTING_PERMISSION: 'REQUESTING_PERMISSION'
  readonly CONNECTING: 'CONNECTING'
  readonly RECORDING: 'RECORDING'
  readonly STOPPING: 'STOPPING'
  readonly ERROR: 'ERROR'
}
export type VoiceState = (typeof VoiceState)[keyof typeof VoiceState]

/** voiceStateTransition 接受的转移事件 */
export type VoiceTransitionEvent =
  | 'press_t'
  | 'permission_granted'
  | 'permission_denied'
  | 'ws_open'
  | 'ws_error'
  | 'tab_hidden'
  | 'cancel'
  | 'cleanup_done'
  | 'reset'

/** ASR reducer 维护的文本状态 */
export interface AsrState {
  finalText: string
  partialText: string
  awaitingFinal: boolean
}

/** ASR reducer 的动作 */
export type AsrAction =
  | { type: 'partial'; text: string }
  | { type: 'final'; text: string }
  | { type: 'speech_end' }
  | { type: 'reset' }

/** 来自识别 WebSocket 的消息 */
export interface AsrMessage {
  type: 'partial' | 'final' | 'speech_start' | 'speech_end' | 'done' | 'error'
  sessionId?: string
  text?: string
  message?: string
}

/** shouldHandleTKey 所需的键盘事件子集（DOM KeyboardEvent 兼容） */
export interface AsrKeyEvent {
  ctrlKey: boolean
  metaKey: boolean
  altKey: boolean
  repeat: boolean
  isComposing: boolean
  target?: { tagName?: string; isContentEditable?: boolean } | null
}

/** startStream 的回调与配置项 */
export interface AsrStreamOptions {
  /** 收到中间识别结果：参数为 (partialText, displayText) */
  onPartial?: (partialText: string, displayText: string) => void
  /** 收到最终识别结果：参数为累积的 finalText */
  onFinal?: (finalText: string) => void
  onSpeechStart?: () => void
  onSpeechEnd?: () => void
  /** 状态提示：参数为 (text, color) */
  onStatus?: (text: string, color: string) => void
  onError?: (message: string) => void
  onDone?: () => void
  onStateChange?: (state: VoiceState) => void
  /** 源码注释中列出的可选项，当前实现未读取 */
  apiKey?: string
}

/** startStream 返回的流控制对象 */
export interface AsrStream {
  /** 麦克风权限请求的内部 Promise；权限被拒时解析为 null */
  _startPromise: Promise<AsrStream | null>
  stop(): void
  isActive(): boolean
  getSessionId(): string
  getState(): VoiceState
}

/** 启动实时语音识别；已有活跃会话时返回 null 并回调 onError */
export declare function startStream(options?: AsrStreamOptions): AsrStream | null
/** 若有活跃识别流则停止并清空 */
export declare function stopIfRunning(): void

export declare function voiceStateTransition(
  currentState: VoiceState,
  event: VoiceTransitionEvent,
): VoiceState | null
export declare function asrReducer(state: AsrState, action: AsrAction): AsrState
export declare function getDisplayText(state: AsrState): string
export declare function generateSessionId(): string
export declare function shouldProcessMessage(
  msg: AsrMessage,
  currentSessionId: string,
  voiceState: VoiceState,
): boolean
export declare function shouldHandleTKey(
  event: AsrKeyEvent,
  activeTab: string,
  interviewStarted: boolean,
  voiceState: VoiceState,
): boolean

declare const asr: {
  startStream: typeof startStream
  stopIfRunning: typeof stopIfRunning
  VoiceState: typeof VoiceState
}
export default asr
