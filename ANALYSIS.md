# MockMate 代码分析与二次开发方案

> 分析时间：2026-11-18　｜　代码版本：master 分支（约 2026-08-02）
> 分析方式：全量通读后端 Python（约 12000 行）+ Vue 前端全部组件 + 配置/SQL/测试
> 关键结论均已用代码检索逐条复核（见文末「复核记录」）

---

## 一、项目现状速览

| 维度 | 现状 |
|---|---|
| 定位 | AI 面试模拟陪练：FastAPI + Vue3，多 Agent / 多面试官，9 阶段流程，实时语音 |
| 后端 | `main.py` 单文件 2037 行、40+ 路由；4 家 AI 网关 + fallback；MySQL/JSON 双存储；JWT + Fernet |
| 前端 | Vue3 + Pinia + Vite；`MockInterviewView.vue` 单文件 1040 行；自研 ASR 状态机 + 噪声门 |
| 亮点 | 多提供商容灾、流式 TTS/ASR、训练数据闭环、评分/阶段由代码强控（LLM 只产出文本）——设计方向正确 |
| 主要病灶 | **①"5 层安全防护"名不副实 ②鉴权存在系统性缺口 ③内存单例状态无法多实例 ④测试与实现脱节且无 CI ⑤一批遗留 Bug 导致核心功能不可用** |

---

## 二、核心问题清单（已复核）

### P0 — 必须优先处理

| 编号 | 问题 | 位置 | 危害 |
|---|---|---|---|
| FE-01 | 沉浸式面试界面 `#mockSessionSection` 在 CSS 里 `display:none`，只有加 `.active` 才显示，但模板只写了 `v-if` 从未加 class | `main.css:1509-1520` / `MockInterviewView.vue:920` | **拟真面试主界面根本看不到**（功能阻断） |
| FE-02 | `marked.parse()` 输出未经消毒即 `v-html`，约 30 处渲染 AI/用户输入 | `utils/helpers.js:50-56` | 存储型 XSS，配合 localStorage token 可窃取账号 |
| FE-03 | `settings.setTtsEnabled()` 方法不存在，store 仅有 `updateSettings` | `InterviewView.vue:440` / `stores/settings.js` | 点击 TTS 开关即报错 |
| FE-04 | ASR `stop()` 在 CONNECTING 状态发 `press_t` 事件（转换表不接受），状态机卡死；权限弹窗与停止存在竞态，`getUserMedia` 的 `.then` 仍会开麦 | `services/asr.js:280-322` | 用户以为已停止，麦克风仍在采集 |
| BE-01 | 登录验证码明文写入日志 | `main.py:456`、`mail.py:45` | 读日志即可登录任意邮箱 |
| BE-02 | SMTP 未配置时接口直接返回 `dev_code`，无显式开发开关 | `main.py:445-460` | 生产环境可直接绕过邮箱验证 |
| BE-03 | JWT `SECRET_KEY` 硬编码默认值，且 `.env.example` 未列出该项 | `config.py:86` | 可离线伪造任意用户 JWT；Fernet 密钥同时失效 |
| BE-04 | CORS `allow_origins=["*"]` + `allow_credentials=True` | `main.py:355` | 任意站点携带凭证跨域调用 |
| BE-05 | 一批高敏感接口无鉴权/无归属校验：会话读取、语音测试（烧 Key）、训练数据、缓存清空、WebSocket | `main.py:1148/1185/1198/1227/746/1452` 等 | 越权读取、资源盗用 |
| BE-06 | `load_session(id)` 后从不校验 `session.user_id == current_user.id` | `main.py:874/1047/1151/1311/1425` | 拿到他人 session_id 即可读写他人会话 |
| BE-07 | "Agent 权限模型" `check_permission` 定义后从未被调用 | `security.py:489` / `mock_engine.py:27-28` | 该层防护纯摆设，形成虚假安全感 |
| QA-01 | 测试调用不存在的 `engine.submit_answer()` / `router.handle_answer()`；无 CI | `tests/test_mock_engine.py:80,122`、`test_mock_api.py:138` | 测试套件必然失败，质量护栏失效 |

### P1 — 重要

- **架构**：`main.py` 2037 行待按域拆分；两套面试引擎（10 分制 vs 100 分制）重复且量纲不统一。
- **状态**：`_code_store` / `sessions` / `_session_locks` / `_VOICE_CACHE` 全是进程内内存、无 TTL 清理 → 只能单 worker，且内存泄漏。
- **AI**：无统一 retry/backoff/熔断；`stream_reason()` 无 fallback；prompt 硬编码无法热更新；并发尖峰无预算控制。
- **前端**：`addPresets()` 循环内 N+1 请求；定时器/监听器/Blob URL 多处未清理；两个 700–1000 行"上帝组件"；5 份重复分页逻辑；ASR WebSocket 无重连。
- **工程**：测试覆盖极低（仅 1 个前端冒烟用例）；无 ESLint/Prettier/TS；依赖全用 `>=` 且缺 `dashscope`。

### P2 — 锦上添花

- LangGraph 状态机为死代码（节点返回固定值，主流程不走它）。
- 自签名 SSL + 默认 `0.0.0.0`；`/api/config` 切换 provider 重启即失效。
- A11y 几乎为零（无 `aria-*`/`role=`/focus-visible）；可访问性、日志轮转、request_id 待补。

---

## 三、二次开发方案

> 四个方案可独立实施，也可组合。工作量以 1 人计。

### 方案 A｜安全加固与可信上线（Security Hardening）— 推荐先做
**目标**：把项目从"能跑"提升到"敢公开部署"。

- A1 堵 P0 后端安全项 BE-01~BE-07：验证码不再明文、显式 `DEBUG` 开关、强 `SECRET_KEY` 启动校验、CORS 白名单、全路由鉴权、会话归属校验、WebSocket 首帧 token 鉴权。
- A2 补 `get_audio` 文件名白名单，防路径穿越；验证码改 `secrets` + 频率限制。
- A3 统一对外错误码，避免内部异常文本外泄。
- A4 安全文档：明确"5 层防护"中哪些真实生效、哪些是正则启发式，去掉夸大表述。
- **工作量**：中（约 2–4 天）｜**收益**：消除可被直接利用的越权链｜**风险**：低，主要是补依赖与回归测试。

### 方案 B｜核心体验修复与稳定性（Bugfix & Stability）— 推荐先做
**目标**：让"面试主流程"真正可用、不掉链子。

- B1 修 FE-01（界面不显示）、FE-03（TTS 开关）——两处小改动解决两个功能阻断。
- B2 修 FE-04 ASR 状态机卡死 + 开麦竞态；补 `onStateChange/onStatus` 接线；加 WS 指数退避重连。
- B3 前端 XSS 消毒（FE-02）：接入 DOMPurify，统一改造 `md()`。
- B4 清理所有定时器/监听/Blob URL；消除 N+1 请求；`/api/status` 缓存。
- **工作量**：中（约 3–5 天）｜**收益**：主流程可用性从"多次点不动"到稳定｜**风险**：低。

### 方案 C｜架构现代化与质量体系（Refactor & Quality）
**目标**：降低后续迭代成本，为长期演进打地基。

- C1 `main.py` 按域拆分为 `routes_*` + `schemas/`；`main.py` 缩至 150 行。
- C2 统一两套面试引擎的解析/评分抽象与评分量纲。
- C3 状态外置：验证码/会话/锁迁 Redis 或加 TTL + LRU；明确单/多 worker 策略。
- C4 测试与 CI：修复失效测试、`create_app()` 工厂化、补核心单测、`pytest --cov` + GitHub Actions。
- C5 前端组件拆分、服务端分页、按需引入 chart.js、`manualChunks`。
- **工作量**：大（约 1–2 周）｜**收益**：可维护性大幅提升｜**风险**：中，需充分回归。

### 方案 D｜AI 能力增强与新功能（Feature Boost）
**目标**：在稳定基线上做差异化功能。

- D1 Prompt 外置为 YAML/DB 模板 + 版本管理 + token 统计。
- D2 统一 AI retry/backoff/熔断与流式 fallback；加并发信号量与预算上限。
- D3 拟真面试断点续面 + `beforeunload` 拦截；面试报告多维对比。
- D4 渐进式 TypeScript（先 `api.js`/`asr.js`/store 的 `.d.ts`）。
- **工作量**：大（约 1–2 周）｜**收益**：AI 效果与功能深度提升｜**风险**：中。

---

## 四、推荐路线

```
第 1 步  B（体验修复）  →  让主流程可用，改动小、见效快
第 2 步  A（安全加固）  →  具备公开部署条件
第 3 步  C 或 D         →  视目标：长期维护选 C，产品差异化选 D
```

**A + B 是"最小可用且安全"的组合**，建议合并为一个冲刺完成。

---

## 五、复核记录

以下结论均由代码检索直接确认，非推测：
1. `#mockSessionSection` CSS 为 `display:none`，`.active` 才 `display:flex`；模板 `MockInterviewView.vue:920` 仅有 `v-if` 与 id，无 `.active` → FE-01 成立。
2. `helpers.js:52` 为 `marked.parse(...)`，无 DOMPurify/sanitize → FE-02 成立。
3. `InterviewView.vue:440` 调 `settings.setTtsEnabled`，但 `stores/settings.js` 无此 action（只有 `updateSettings`）→ FE-03 成立。
4. `config.py:86` 硬编码默认密钥；`main.py:355` CORS 全开；`main.py:456/459` 明文验证码 + dev_code → BE-01/02/03/04 成立。
5. `security.py:489` 定义 `check_permission`，全库仅 `mock_engine.py` 的 import 出现，无调用 → BE-07 成立。
6. `main.py` 多处 `db.load_session(id)` 后无 `user_id` 比对 → BE-06 成立。

---

## 六、二次开发实施记录（A+B 组合冲刺 · 已完成）

> 用户选定「A+B 组合冲刺」，已实际落地全部 P0 修复，并通过前后端测试与冒烟验证。

### 已修复项

**体验与稳定性（方案 B）**
- FE-01：`MockInterviewView.vue` 沉浸区补 `class="active"`，界面不再隐藏。
- FE-02：`helpers.js` 新增零依赖白名单消毒器 `sanitizeHtml()`，`md()` 统一消毒；阻断 script / on* 事件 / javascript: 协议；新增 6 个 XSS 单测。
- FE-03：`InterviewView.vue` TTS 开关改用 `settings.updateSettings()`，不再调用不存在的方法。
- FE-04：`asr.js` 状态机重构——`stop()` 用 cancel 事件收敛并强制回 IDLE（杜绝卡死）；getUserMedia/stop 竞态加 `stopRequested` 标志；WS 指数退避重连（1/2/4s，最多 3 次）；补 visibilitychange 自动停录；token 从 URL query 改为首帧 auth；补 `onStateChange/onStatus` 回调接线。新增 8 个状态机单测。

**安全加固（方案 A）**
- BE-01/02：验证码不再写日志；新增 `DEV_MODE` 开关，仅开发模式且邮件未发送时才回显 `dev_code`。
- BE-03：`config.py` 移除固定默认密钥，未配置时生成随机密钥（旧默认密钥签发的 token 立即失效），并给出生产配置警告；补全 `.env.example`。
- BE-04：CORS 改为白名单（`CORS_ALLOW_ORIGINS`），未配置时仅放行本地 5173；`allow_credentials` 不再与 `*` 共用。
- BE-05：`/api/history` 之外，为 cache、custom question、session 详情、语音测试、训练数据、mock WS 等补齐鉴权；语音测试改用登录用户自己的 Key。
- BE-06：新增 `load_owned_session()`，submit_answer / end / hint / session 详情 / mock report 全部强制校验会话归属；mock router 新增 `session_owners` 映射与 `assert_owner()`，create/end/state/report/ws 均校验。
- BE-07：`check_permission` 真正接入 `mock_engine._build_question_user_prompt`，按面试官角色权限约束出题范围。
- 附加：`get_audio` 文件名白名单校验，防路径穿越；ASR WS 与 mock WS 均改为首帧 token 鉴权（需前端配合，已同步改）。

**质量（QA）**
- 新增 `MockInterviewEngine.submit_answer()` 与 `MockInterviewRouter.handle_answer()` 公开方法，修复测试中调用不存在方法的失败。
- `test_langgraph_workflow` 在可选依赖缺失时优雅跳过（该 graph 为死代码，主流程不走）。
- `requirements.txt` 补上遗漏的 `dashscope` 依赖。
- 新增 `src/services/__tests__/asr.spec.js`（8 例）与 `src/utils/__tests__/helpers.spec.js`（6 例）。

### 验证结果
- 后端：`62 passed, 1 skipped`
- 前端：`15 passed`（含新增 14 例）；`npm run build` 成功
- 冒烟：未授权访问 `/api/history`、`/api/interview/session/{id}`、`/api/cache/stats` 均返回 401；CORS 对 `evil.com` 返回无 allow-origin，对 `localhost:5173` 正常放行。

### 尚未处理（属方案 C/D，按需继续）
- 内存单例状态迁移 Redis / 多 worker 支持；`main.py` 拆分；双引擎统一；TypeScript 迁移；LangGraph 死代码删除；A11y；服务端分页。

---

## 七、架构拆分实施记录（方案 C 前两步 · 已完成）

> 用户要求：先抽离共享状态，再按域拆 `main.py`；明确不装 Redis/Docker（单机场景无需外置状态）。

### 已完成的物理拆分（逻辑零改动）
- **state.py（167 行）**：收拢全局实例 `ai`/`interviewer_manager`、内存状态 `_question_pools`/`_written_bg_*`、依赖工厂 `get_user_ai(_optional)`、`load_owned_session`、后台任务函数与常量。`mailer`/`mock_interview_router` 因在 lifespan 被重新赋值，统一走 `state.xxx` 属性访问（避免 from-import 绑定旧 None 的陷阱）。
- **schemas.py（129 行）**：所有 Pydantic 请求模型 + `_mask_settings` 脱敏函数。
- **routes/ 目录（9 个模块）**：basic / auth / resume / library / voice_basics / data / interview / mock / voice，每个导出独立 `APIRouter`。
- **main.py：2101 → 300 行**：只保留日志、共享状态导入、lifespan、app 创建、CORS 白名单、9 行 `include_router`、前端托管与启动。
- 兼容性：`from backend.main import app` 路径不变；被测试引用的 `_make_wav_header` 在 main 保留兼容导入；ASR 测试的 patch 路径由 `backend.main.*` 更新为 `backend.routes.voice.*`。

### 关于 Redis 的结论
- 项目已有 MySQL/JSON 持久化（`save_session`/`cache_get`/`cache_set`），单机单 worker 无需外置状态；3 个内存 dict 加 TTL 清理即可，Redis 降级为"多实例规模化时才考虑"的可选项。

### 验证结果
- py_compile 全部通过；AST 静态扫描确认无未定义名字引用（修复了 `resume.py` 缺 `import io`、`basic.py` 缺 `app` 两处跨文件依赖）。
- 后端 pytest：`62 passed, 1 skipped`（与拆分前一致）；全路由探测 46 个接口 **零 500**。
- 路由清单对比：拆分前后 38 个 HTTP 路径 + 2 个 WebSocket **完全一致**，零丢失。
- 冒烟：鉴权端点 401、CORS 白名单正常、`mock_interview_router` 正常初始化。

---

## 八、方案 C 完整收官（C2~C5 + 死代码清理 · 已完成）

> 用户要求"方案 C 剩余项逐个做，直到完成"。以下 5 项全部落地并回归验证。

### C2 统一双引擎评分抽象与量纲
- 新增 `backend/scoring.py`：`to_100/to_10/normalize/attach_standard/standardize_breakdown/summarize` 纯函数。
- **兼容策略**：原字段一律不动——标准引擎 `overall_score` 仍 0-10、拟真引擎 `score`/`overall_score` 仍 0-100；只"追加" `score_100`/`score_10`/`score_scale`/`score_breakdown_100`，跨引擎可比。
- 两引擎用"包装函数"手法接入（`_parse_evaluation_raw`/`_parse_report_raw`），不侵入每个 return 分支。
- 修复前端真实 bug：`MockInterviewView` 误用 10 分制 `scoreColor` 显示 100 分制分数（恒定绿色），新增 `scoreColor100`/`toScore100`。
- 新增 15 个后端单测 + 2 个前端单测。

### C3 内存状态 TTL + LRU（不加 Redis/Docker）
- 新增 `backend/ttlcache.py`：`TTLCache(MutableMapping)`，字典式接口零改动兼容；TTL 惰性过期 + LRU 容量淘汰 + `on_evict` 回调 + 线程安全。
- `state.py`：`_question_pools`（4h/200）、`_written_bg_tasks`（1h/100，淘汰时取消 Task）、`_written_bg_results`（2h/100）改 TTLCache；新增 `purge_all_expired()` 与 `ttl_janitor()`。
- `auth.py`：`_code_store` 加 1000 容量上限（验证码自身 300s TTL 不变）。
- `api_router.py`：拟真会话加 `_last_activity` + `purge_stale_sessions()`（2h 未活动或超 100 个淘汰）。
- `main.py` lifespan 启停两个后台 janitor；修复一处由此暴露的 `asyncio` UnboundLocalError（块内重复 import）。
- 新增 11 个 TTL 单测。

### C4 应用工厂化 + CI
- `create_app()` 工厂：封装 app 创建/CORS 白名单/9 个路由注册/前端路由；模块级 `app = create_app()` 保持 `from backend.main import app` 兼容。
- 新增 `pytest.ini`（asyncio 模式 + 警告过滤）、`.github/workflows/ci.yml`（后端 Python 3.10/3.11/3.12 矩阵 + 覆盖率、前端 Node 20 测试+构建）。
- 新增 5 个工厂单测（实例独立、路由集一致、CORS、鉴权、健康检查）。
- 实际跑覆盖率：`scoring 98%`、`ttlcache 95%`、`schemas 90%`，总计 48%。

### C5 前端工程化
- **chart.js 按需引入**：新增 `src/utils/chart.js` 只注册 bar/line/radar + 必要 scale/plugin（替代 `chart.js/auto` 全量）；vite `manualChunks` 拆出 vendor-chart(171KB)/vendor-vue(99KB)/vendor-markdown(35KB)。
- **分页收敛**：新增 `usePagination.js` composable + `Pagination.vue` 组件，替换 Custom/Finetune/MockHistory/History/Favorites 共 5 份重复分页逻辑（History 的"页数按含 mock 的 sessions 算、列表按 normalSessions 切片"特殊行为保留）。
- **资源泄漏修复**：App.vue 匿名监听改具名 + 解绑；FavoritesView 搜索防抖定时器卸载清理；MockInterviewView 新增 `trackTimeout` 统一 timeout 管理、objectUrl 在停止/卸载时 revoke、卸载补齐 thinkingTimeout/thinkingDotTimer/vtPressTimer 清理。
- 大组件拆分（1054 行 MockInterviewView）评估为"高风险的等价重构、收益/风险比低"，本次不做（已通过 composable 抽离分页等逻辑）。

### 死代码清理
- 删除 `mock_state.py` 中 LangGraph 全部工作流代码（节点包装函数 + `create_mock_interview_graph` + `NODE_*` 常量，原条件边 `lambda s: s` 本就跑不通）；保留真实流程函数 `switch_to_next_interviewer`。
- `test_langgraph_workflow`（原本 skip）改为 `test_langgraph_dead_code_removed` 正向断言，防止死代码被误加回。

### 最终验证（全量回归）
- 后端 py_compile 全过；pytest **94 passed, 0 skipped**（较方案 C 开始前 62 增加 32 个用例）。
- 前端 vitest **17 passed**；`npm run build` 成功，分包生效。
- 全路由探测 46 个接口 **零 500**；鉴权 401、CORS 白名单（evil.com 拒绝 / localhost:5173 放行）均正常。
- 全程零新增运行时依赖（pytest-cov 仅开发依赖）；未安装 Redis/Docker。

---

## 九、方案 D 完整收官（Feature Boost · 已完成）

> 用户要求「方案 D 也一起开始，按这个方案走」。D1~D4 全部落地并回归验证；全程零新增运行时依赖，未安装 Redis/Docker。

### D1 Prompt 外置、版本管理与 token 统计
- 新增 `backend/prompt_store.py`：线程安全 `PromptStore`，模板按 `backend/prompts/<version>/*.json` 分目录；支持 `PROMPT_TEMPLATE_VERSION` 环境变量、运行时 `use_version()`、以及「指定版本 → 当前版本 → v1」的回退链。
- 模板文件 `v1/mock.json`、`v1/standard.json`、`v2/mock.json`，覆盖拟真评分/出题上下文骨架、标准面试 4 个评估模板、总结报告与思路提示；v2 演示更严格的评分锚点。
- 零新增依赖：用 JSON 而非 YAML（不引入 PyYAML）；`set_db_loader(fn)` 预留 MySQL 覆盖入口，后续接库无需改调用方。
- 兼容策略：`render()/render_messages()` 在模板缺失或渲染异常时原样返回调用方传入的硬编码 default，灰度切换零风险。
- token 统计：`estimate_tokens()` 启发式估算 + `record_actual()` 接收供应商真实 usage；`stats()` 暴露调用次数与 token 量。
- 接入：`mock_engine.py` 的评分消息与出题上下文、`interview_engine.py` 的 4 个评估 prompt + 报告 + 提示均改为模板优先。
- 新增端点 `GET /api/prompts/stats`、`POST /api/prompts/version`（需登录）。

### D2 统一 AI retry/backoff/熔断与预算
- 新增 `backend/ai_resilience.py`：按 provider 隔离的 `CircuitBreaker`（失败阈值 + 半开探测）、`BudgetLimiter`（并发信号量 + 每分钟调用数/token 双预算）、`retry_with_backoff`（指数退避 + 抖动）。
- `AIClient._call_with_fallback` 统一为「重试 → 熔断 → 预算预留 → 按优先级 fallback」，异常与空结果都会切换提供商；`stream_reason` 补上流式 fallback，已产出 token 时不重复输出。
- 阈值全部可配置：`AI_MAX_ATTEMPTS`、`AI_BACKOFF_BASE/CAP`、`AI_MAX_CONCURRENCY`、`AI_MAX_CALLS_PER_MINUTE`、`AI_MAX_TOKENS_PER_MINUTE`、`AI_CIRCUIT_FAILURE_THRESHOLD/RESET_SECONDS`。
- 新增端点 `GET /api/ai/resilience`（需登录）查看熔断与预算状态。

### D3 断点续面与多维报告对比
- 后端：`MockInterviewEngine.restore()` 从序列化状态重建引擎；`MockInterviewRouter` 新增 `save_checkpoint/load_checkpoint/list_checkpoints/resume_checkpoint/delete_checkpoint`，原子写盘到 `backend/data/sessions/<id>.checkpoint.json`，含归属校验与路径穿越防护。创建会话与每次回答后自动保存，结束时删除。
- 新增 3 个端点：`GET /api/mock/interview/checkpoints`、`POST /api/mock/interview/resume/{id}`、`DELETE /api/mock/interview/checkpoint/{id}`；`get_session_state` 补 `current_question` 便于前端恢复显示。
- 报告新增 `dimensions`（按面试官均分、逐题趋势、考察覆盖），原字段一律不动。
- 前端 `MockInterviewView` 监听 `beforeunload` 保存活跃会话，进入页面列出未完成面试并可「继续/放弃」；恢复后重建计时、WebSocket 与面试官面板。
- `MockHistoryView` 新增「多维对比」模式：勾选 2~3 场，并排比较综合评分、题数、覆盖率与各面试官均分。

### D4 渐进式 TypeScript
- 新增 `api.d.ts`、`asr.d.ts`、`settings.d.ts`、`prep.d.ts` 与最小 `tsconfig.json`；只加类型声明，不改任何运行时 `.js/.vue`，不新增 npm 依赖。
- 声明按实际导出形态编写：asr 默认导出是对象 `{ startStream, stopIfRunning, VoiceState }`；store 为具名 `useXxxStore` 工厂。

### 验证结果
- 后端 pytest **111 passed, 0 skipped**（方案 D 开始前 94，新增 17 例）。
- 前端 vitest **17 passed**；`npm run build` 成功，分包保持生效。
- 基于 OpenAPI 全量探测 **52 个 HTTP 接口，零 5xx**；新增端点均返回 401（需登录）；CORS 对 evil.com 无 allow-origin、对 localhost:5173 正常放行。
- 测试断点写入临时目录（`backend/tests/conftest.py`），不再污染真实 `data/sessions`。

### 已知取舍
- 模板格式选 JSON 而非 YAML：避免新增 PyYAML 依赖，且天然可被数据库 JSON 列承载。
- token 统计为启发式 + 调用前按 `max_tokens` 预留额度，属保守软上限；供应商真实 usage 可补记。
- 熔断为进程级全局状态（30 秒半开探测），多实例部署时需外置，与 C3 的单 worker 结论一致。
- TypeScript 仅提供 `.d.ts`，源码仍为 JS；大组件拆分仍评估为高风险等价重构，暂不做。
