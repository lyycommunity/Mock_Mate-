/**
 * stores/settings.js 的类型声明（Pinia defineStore('settings', ...)）。
 * 仅声明 state / getters / actions 与工厂函数，保持与实现一致。
 */

/** 服务端用户设置 /api/settings */
export interface ServerSettings {
  provider: string
  keys: Record<string, string | null>
  configured: Record<string, boolean>
  models: Record<string, string>
  tts_enabled: boolean
}

/** PUT /api/settings 的部分更新请求体 */
export interface SettingsUpdatePayload {
  provider?: string
  keys?: Record<string, string | null>
  models?: Record<string, string>
  tts_enabled?: boolean
}

export interface SettingsState {
  authToken: string
  server: ServerSettings
  loaded: boolean
  /** /api/status 的结果，结构由后端决定 */
  status: Record<string, unknown> | null
}

export interface SettingsGetters {
  readonly provider: string
  readonly isLoggedIn: boolean
  readonly ttsEnabled: boolean
  readonly models: Record<string, string>
}

export interface SettingsActions {
  loadSettings(): Promise<void>
  updateSettings(payload: SettingsUpdatePayload): Promise<ServerSettings>
  login(token: string): void
  logout(): void
  setStatus(data: Record<string, unknown> | null): void
}

export interface SettingsStore extends SettingsState, SettingsGetters, SettingsActions {}

/** Pinia store 工厂；实现为 defineStore('settings', ...) 的返回值 */
export declare function useSettingsStore(): SettingsStore
