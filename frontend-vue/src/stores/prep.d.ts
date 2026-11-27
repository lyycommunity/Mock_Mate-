/**
 * stores/prep.js 的类型声明（Pinia defineStore('prep', ...)）。
 * 仅声明 state / actions、工厂函数与同文件导出的 ROUND_TOTALS。
 */

/** 简历评分结果（/api/resume/score），至少含 score 字段 */
export interface ResumeScore {
  score: number
  [key: string]: unknown
}

/** startInterviewSession 的入参 */
export interface PrepInterviewStartResult {
  session_id: string
  round: string
}

export interface PrepState {
  position: string
  company: string
  resume: string
  profile: Record<string, unknown> | null
  resumeScore: ResumeScore | null
  selectedRound: string
  useCustom: boolean
  selectedCustomIds: Array<string | number>
  lastEvaluation: Record<string, unknown> | null
  currentSessionId: string | null
  currentQuestionIndex: number
  interviewActive: boolean
  currentRound: string | null
  isWrittenRound: boolean
  totalQuestions: number
}

export interface PrepActions {
  setPosition(v: string): void
  setCompany(v: string): void
  setResume(v: string): void
  saveFormMemory(): void
  clearScore(): void
  startInterviewSession(result: PrepInterviewStartResult): void
  resetInterview(): void
}

export interface PrepStore extends PrepState, PrepActions {}

/** Pinia store 工厂；实现为 defineStore('prep', ...) 的返回值 */
export declare function usePrepStore(): PrepStore

/** 各面试轮次的默认题目数 */
export declare const ROUND_TOTALS: Readonly<{
  written: 20
  tech_1: 8
  tech_2: 6
  comprehensive: 6
}>
