/**
 * api.js 的类型声明。
 * request() 返回 r.json()，因此通用请求方法的返回类型由调用方用泛型指定；
 * mock* 系列按后端 Pydantic 模型 / 路由返回结构给出精确 interface。
 */

/** 服务端用户设置（GET /api/settings 与 PUT /api/settings 的返回体） */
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

/** 面试官角色（InterviewerConfig.to_dict()） */
export interface Interviewer {
  id: string
  name: string
  role: string
  style: string
  focus_area: string | string[]
  prompt_template: string | null
  voice_style: string | null
  aggressiveness: number
  follow_up_depth: number
  interruption_rate: number
  preferred_stages: string[] | null
}

/** POST /api/mock/interviewers 请求体 */
export interface InterviewerCreatePayload {
  name: string
  role: string
  style: string
  focus_area: string | string[]
  prompt_template?: string | null
  voice_style?: string | null
  aggressiveness?: number
  follow_up_depth?: number
  interruption_rate?: number
  preferred_stages?: string[] | null
}

/** PUT /api/mock/interviewers/{id} 请求体（字段均可选） */
export interface InterviewerUpdatePayload {
  name?: string | null
  role?: string | null
  style?: string | null
  focus_area?: string | string[] | null
  prompt_template?: string | null
  voice_style?: string | null
  aggressiveness?: number | null
  follow_up_depth?: number | null
  interruption_rate?: number | null
  preferred_stages?: string[] | null
}

/** POST /api/mock/interview/start 请求体 */
export interface MockInterviewStartPayload {
  interviewer_ids: string[]
  max_duration?: number
  wrap_up_threshold?: number
  enable_tts?: boolean
  resume?: string | null
  profile?: Record<string, unknown> | null
}

/** POST /api/mock/interview/start 返回体 */
export interface MockInterviewStartResult {
  session_id: string
  question_text: string
  interviewer_name: string
  interviewer_index: number
  phase: string
  elapsed_minutes: number
}

/** POST /api/mock/interview/answer 请求体 */
export interface MockSubmitAnswerPayload {
  session_id: string
  answer: string
  elapsed_minutes?: number | null
  enable_tts?: boolean | null
}

/** 考察点覆盖情况（get_coverage_summary） */
export interface MockCoverage {
  covered: number
  total: number
  remaining: string[]
}

/** 面试历史中的单条记录（question / answer） */
export interface MockHistoryItem {
  type: 'question' | 'answer'
  question?: string
  answer?: string
  interviewer_name?: string
  difficulty?: string
  score?: number | null
  evaluation?: string | null
  timestamp?: string
}

/** POST /api/mock/interview/answer 返回体 */
export interface MockSubmitAnswerResult {
  answer_recorded: boolean
  next_question?: Record<string, unknown>
  next_question_text?: string | null
  interviewer_name?: string | null
  interviewer_index?: number | null
  phase?: string | null
  elapsed_minutes?: number | null
  evaluation?: Record<string, unknown> | null
  completed?: boolean | null
  coverage?: MockCoverage | null
  total_questions?: number | null
  switch_from?: string
  switch_to?: string
  audio_url?: string | null
}

/** GET /api/mock/interview/state/{session_id} 返回体 */
export interface MockState {
  session_id: string
  phase: string
  current_interviewer: string
  current_question?: { question_text: string; interviewer_name: string; difficulty?: string } | null
  elapsed_minutes: number
  total_questions: number
  coverage: MockCoverage
}

/** GET /api/mock/interview/checkpoints 返回体（方案 D3） */
export interface MockCheckpoint {
  session_id: string
  phase: string
  elapsed_minutes: number
  answered: number
  total_questions: number
  position: string
  updated_at: number | null
}
export interface MockCheckpointListResult {
  checkpoints: MockCheckpoint[]
}

/** 多维分析数据（方案 D3） */
export interface MockReportDimensions {
  by_interviewer: Array<{ name: string; count: number; avg: number }>
  trend: Array<{ index: number; score: number; interviewer: string; question: string }>
  coverage: MockCoverage
}

/** GET /api/mock/interview/report/{session_id} 返回体 */
export interface MockReport {
  session_id: string
  coverage: MockCoverage
  total_questions: number
  history: MockHistoryItem[]
  phase: string | null
  dimensions?: MockReportDimensions
  /** POST /api/mock/interview/end/{session_id}（engine._finish）额外带出的分数字段 */
  completed?: boolean
  overall_score?: number | null
  overall_score_100?: number | null
  overall_score_10?: number | null
  answered_questions?: number
}

/** POST /api/mock/interview/end/{session_id} 返回体 */
export type MockInterviewEndResult = MockReport

/** GET /api/mock/interview/history 返回体（session 记录字段由数据库决定） */
export interface MockHistoryResult {
  sessions: Record<string, unknown>[]
}

/** 面试官 CRUD 的返回体 */
export interface InterviewerResult {
  interviewer: Interviewer
}
export interface InterviewerListResult {
  interviewers: Interviewer[]
}
export interface MockDeleteResult {
  message: string
}

export interface Api {
  /** GET 请求，返回解析后的 JSON；可用泛型指定返回类型 */
  get<T = any>(url: string): Promise<T>
  /** POST 请求，data 经 JSON.stringify 作为 body */
  post<T = any>(url: string, data?: unknown): Promise<T>
  /** PUT 请求，data 经 JSON.stringify 作为 body */
  put<T = any>(url: string, data?: unknown): Promise<T>
  /** DELETE 请求 */
  delete<T = any>(url: string): Promise<T>
  /** multipart 上传，返回解析后的 JSON */
  upload<T = any>(url: string, formData: FormData): Promise<T>

  /* ---------- 面试官角色 CRUD ---------- */
  mockCreateInterviewer(data: InterviewerCreatePayload): Promise<InterviewerResult>
  mockListInterviewers(): Promise<InterviewerListResult>
  mockGetInterviewer(id: string): Promise<InterviewerResult>
  mockUpdateInterviewer(id: string, data: InterviewerUpdatePayload): Promise<InterviewerResult>
  mockDeleteInterviewer(id: string): Promise<MockDeleteResult>

  /* ---------- 拟真面试 ---------- */
  mockStartInterview(data: MockInterviewStartPayload): Promise<MockInterviewStartResult>
  mockSubmitAnswer(data: MockSubmitAnswerPayload): Promise<MockSubmitAnswerResult>
  mockEndInterview(sessionId: string): Promise<MockInterviewEndResult>
  mockGetState(sessionId: string): Promise<MockState>
  mockGetReport(sessionId: string): Promise<MockReport>
  mockGetHistory(): Promise<MockHistoryResult>
  mockListCheckpoints(): Promise<MockCheckpointListResult>
  mockResumeInterview(sessionId: string): Promise<MockState>
  mockDiscardCheckpoint(sessionId: string): Promise<MockDeleteResult>

  /* ---------- 用户设置（服务端存储） ---------- */
  getSettings(): Promise<ServerSettings>
  updateSettings(payload: SettingsUpdatePayload): Promise<ServerSettings>
}

export declare const api: Api
export default api
