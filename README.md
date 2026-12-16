# AgentHub — 本地多 Agent 控制中心

集中管理 **Codex (Desktop & CLI)**、**Claude Code (Desktop & CLI)**、**Antigravity（反重力 Desktop & CLI）**（并可通过插件契约零侵入接入第 N 家 Agent）的本地对话上下文、**严格跨厂商全量上下文迁移**、本地记忆、Skill / 插件 / MCP 扩展资产与个人偏好配置。

采用 **前后端完全分离架构**（Python FastAPI + React 19 / TypeScript / TanStack Query / Vite）+ **Windows 原生桌面窗口壳**（`pywebview` / Edge WebView2），内置 **四层本机 API 安全防线**、**OpenAPI 强类型契约生成**、**macOS / Linux 跨平台原语层** 与 **多机路径映射 / 指令总线扩展口**。

---

## 一、核心功能模块

1. **会话集中管理与全文检索（`SessionsView`）**
   - 自动发现并聚合已注册厂商桌面端与 CLI 的本地会话，基于 **SQLite FTS5** 实现消息正文、`<thinking>` 思考过程、工具调用名称/参数/返回结果的毫秒级全文检索。
   - 原生渲染 Markdown、代码高亮、KaTeX 数学公式、折叠思考链、结构化工具调用卡片及基于 **CAS 内容寻址去重（`media_store.py`）** 的本地图片附件预览，并支持源端已删会话的本地**回收站快照保留与清理**。
2. **多格式导出与严格跨厂商全量上下文迁移**
   - **多格式导出**：支持导出可读 Markdown（`.md`）、统一中间表示（`.ir.json`）以及含会话附件与产物的离线归档包（`.zip`）。
   - **严格跨厂商迁移**（显式拦截同厂商迁移）：全量迁移历史消息、思考过程、工具调用与返回结果（支持 14 类标准工具语义与参数双向互译 + 必填字段完整性闸门）、图片媒体附件、超长外置工具输出文件以及上下文压缩摘要边界。
   - **可选目标同步端面（`TargetSurface`）**：支持同步写入目标平台的 **桌面端 + CLI**、仅 **桌面端** 或仅 **CLI 端**。
3. **本地记忆集中管理（`MemoriesView`）**
   - 统一查看、在线编辑、新建与清理各家厂商的本地记忆与规则文件（外部磁盘变更实时检测与冲突提示）。
4. **扩展资产中心（`ExtensionsView`）**
   - 集中盘点各平台的 **Skills**、**Plugins** 与 **MCP Servers**，支持插件启停切换（`config.toml` 基于 `tomlkit` 保注释/保格式写入），以及将自定义 Skill 或 MCP Server 配置一键分发到多家厂商。
5. **个人偏好与全局指令广播（`PreferencesView`）**
   - 集中管理各家模型/推理强度/沙箱/审批偏好配置，支持将统一编码规范与个人全局提示词一键广播同步至 `AGENTS.md`、`CLAUDE.md`、`GEMINI.md` 等各厂商全局指令文件。
6. **系统架构监控与日志诊断中心（`SystemView` / `LogsView`）**
   - **全链路结构化日志**：前后端通过 `X-Request-ID` / `trace_id` 全链路串联，内置凭证自动脱敏（`***REDACTED***`）、内存环形缓冲、滚动落盘、运行期免重启切换日志级别及脱敏诊断 `.zip` 包导出。
   - **厂商版本升级防崩与漂移监控**：对厂商底层新增未知字段、未知内容块与 SQLite 新增列采用宽容解析与动态列反射，实时记录 Schema 演进漂移通知而不崩溃。

---

## 二、整洁分层与自描述插件架构

依赖方向严格自上而下（由 `tests/test_architecture_and_plugins.py` 中的 AST 架构守护测试在 CI 中强制校验），框架层不硬编码任何具体厂商名称：

```text
api/           # FastAPI 领域路由 (sessions / migration / config / system / logs) + 四层本机安全中间件 + OpenAPI Schema
  ↓
application/   # 用例编排层 (SessionIndexService / MigrationService / ConfigAssetService / SystemService / JobRunner / CommandBus)
               # HubManager 仅作为薄组装根 (Composition Root)，统一经 MutationRecorder 处理自写抑制、审计、日志与 SSE 事件
  ↓
vendors/       # 自描述厂商插件契约 (VendorPlugin + VendorConfigStore + BaseVendorToolCodec + VendorRegistry)
               # 新增第 N 家厂商仅需新增 vendors/<name>/ 并实现 VendorPlugin，前后端（经 GET /api/vendors）零侵入自动扩展
  ↓
infra/         # 基础设施层 (HubDatabase SQLite FTS5 / MediaAssetStore CAS / 无厂商耦合 FsWatcher / EventBroker / OSPlatform)
  ↓
models/        # 纯领域模型 (开放 VendorId 的统一会话 IR、标准工具 ToolIR、纯媒体编解码)
  ↓
core/          # 零业务依赖原语 (领域异常体系、组件级安全路径边界 `is_within`、结构化日志、Schema 漂移监控、环境配置)
```

### 本机 API 四层纵深安全边界（`app/api/security.py`）

1. **防 DNS Rebinding**：严格校验 `Host` 头仅允许本机回环地址（`127.0.0.1` / `localhost` / `[::1]`）。
2. **跨站请求拦截**：显式拒绝 `Sec-Fetch-Site: cross-site` 的浏览器跨站子资源与表单请求。
3. **严格 `Origin` 白名单**：禁止 `*` 通配 CORS，仅放行服务自身回环源与显式配置的本地开发源（拦截外部网页及本机其他未授权端口）。
4. **运行期访问令牌（`X-AgentHub-Token`）**：所有状态变更接口（`POST` / `PUT` / `PATCH` / `DELETE`）强制校验 `X-AgentHub-Token`（开发模式由 Vite 代理自动注入，内嵌桌面/生产模式由首页注入 `<meta>` 令牌，媒体与 SSE 只读流配合 `HttpOnly; SameSite=Strict` 会话 Cookie 无感鉴权）。

---

## 三、本地开发与启动（独立 `local/` 启动目录）

### 1. 环境准备

1. **安装后端依赖**（`pyproject.toml` 为唯一依赖源）：
   - **Conda（推荐）**：
     ```bash
     conda env create -f environment.yml
     conda activate agenthub
     ```
   - **venv / pip**：
     ```bash
     pip install -e "./backend[desktop,dev]"
     ```
2. **安装前端依赖**：
   ```bash
   cd frontend
   npm install
   ```

### 2. 一键启动前后端双热加载开发环境

```bash
python local/dev.py
```

- `python local/dev.py --devtools`：打开原生窗口的同时唤起 WebView2 F12 开发者工具
- `python local/dev.py --mode browser`：使用系统浏览器打开前端热加载页面
- `python local/dev.py --mode headless`：仅在后台启动前后端双热加载服务
- `python local/dev.py --smoke-test`：自动化自检前后端服务启动、代理鉴权连通性、未授权直连 `401` 拦截与进程树回收

### 3. 生产模式静态构建预览

```bash
python local/prod.py
```

---

## 四、测试、代码检查与 OpenAPI 类型同步

```bash
# 1. 后端 Ruff 代码规范检查 + 全量自动化测试（含 AST 分层边界、四层安全防线、零侵入第 4 厂商插件验收、六向迁移与实时同步）
cd backend
ruff check app tests
pytest tests -v

# 2. 从后端 FastAPI 导出最新 OpenAPI 契约并自动生成前端 TypeScript 类型 (src/api/generated.ts)
PYTHONPATH=backend python -m app.api.openapi_export frontend/src/api/openapi.json
cd frontend && npm run generate:api && rm src/api/openapi.json

# 3. 前端 TypeScript 严格类型检查 + ESLint + 生产打包验证
cd frontend
npm run typecheck
npm run lint
npm run build

# 4. 本地启动器全链路冒烟测试
python local/dev.py --smoke-test
```

---

## 五、核心目录结构

```text
AgentHub/
├── .github/workflows/ci.yml                # GitHub Actions CI（Ruff + Pytest + TypeCheck + ESLint + Vite Build）
├── environment.yml                         # Conda 环境声明（直接引用 backend[desktop,dev]）
├── local/                                  # 独立本地开发启动与进程守护层（自动注入运行期安全 Token）
├── backend/
│   ├── pyproject.toml                      # Python 唯一依赖声明 + Ruff / Pytest 配置
│   ├── app/
│   │   ├── core/                           # 领域异常、组件级路径边界、结构化日志、Schema 漂移监控、配置
│   │   ├── models/                         # 开放 VendorId 的统一会话 IR、ToolIR 与纯媒体辅助函数
│   │   ├── infra/                          # SQLite FTS5、CAS MediaStore、通用 FsWatcher、EventBroker、OSPlatform
│   │   ├── vendors/                        # 自描述插件契约 (contract.py)、单一注册表、工具互译器与三家内置插件
│   │   │   ├── codex/                      # Codex 插件（含 tomlkit 保注释配置存储与 CLI/Desktop 双端面）
│   │   │   ├── claude_code/                # Claude Code 插件
│   │   │   └── antigravity/                # Antigravity 插件
│   │   ├── application/                    # SessionIndex / Migration / ConfigAsset / System / Jobs / CommandBus / HubManager
│   │   ├── cloud/seams.py                  # 云同步传输与订阅权益扩展接口
│   │   ├── api/                            # 四层安全中间件、全局领域异常映射、强类型 Schemas、OpenAPI 导出与五大领域路由
│   │   ├── main.py                         # FastAPI 应用工厂与内嵌静态资源安全引导宿主
│   │   └── desktop.py                      # Windows 原生 WebView2 桌面窗口宿主
│   └── tests/                              # 沙箱隔离测试套件（架构分层守护 + 安全边界 + 第 4 厂商零侵入验收 + 迁移与实时同步）
└── frontend/                               # 独立前端工程 (React 19 + TypeScript + TanStack Query + Vite)
    └── src/
        ├── api/                            # OpenAPI 生成契约 (generated.ts)、衍生类型、鉴权头、HTTP SDK、TanStack Query + SSE 桥接
        ├── components/                     # 通用原子 UI 组件库、异常边界、Markdown/KaTeX 渲染器
        ├── features/                       # 按领域拆分模块 (sessions / memories / extensions / preferences / system / logs / layout)
        ├── i18n/                           # 五语种国际化文案与上下文
        └── theme/                          # 动态厂商视觉注册表 (vendors.ts) 与深/浅双色主题体系
```
