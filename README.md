# AgentHub — 本地多 Agent 控制中心

集中管理 **Codex (Desktop & CLI)**、**Claude Code (Desktop & CLI)**、**Antigravity（反重力 Desktop & CLI）** 的本地对话上下文、**严格跨厂商全量上下文迁移**、本地记忆、Skill / 插件 / MCP 扩展资产与个人偏好配置。

采用 **前后端完全分离架构**（Python FastAPI + React 19 / TypeScript / Vite）+ **Windows 原生桌面窗口壳**（`pywebview` / Edge WebView2），并在底层预留了 **macOS 跨平台适配层**、**多机云同步接口** 与 **付费权限 / 移动端远程指令总线扩展口**。

---

## 一、核心功能模块

1. **会话集中管理与全文检索（`SessionsView`）**
   - 自动发现并聚合三家厂商桌面端与 CLI 的本地会话，基于 **SQLite FTS5** 实现消息正文、`<thinking>` 思考过程、工具调用名称/参数/返回结果的毫秒级全文检索。
   - 原生渲染 Markdown、代码高亮、KaTeX 数学公式、折叠思考链、结构化工具调用卡片及基于 **CAS 内容寻址去重（`media_store.py`）** 的本地图片附件预览。
2. **多格式导出与严格跨厂商全量上下文迁移**
   - **多格式导出**：支持导出可读 Markdown（`.md`）、统一中间表示（`.ir.json`）以及含会话附件与产物的离线归档包（`.zip`）。
   - **严格跨厂商迁移**（显式拦截同厂商迁移）：全量迁移历史消息、思考过程、工具调用与返回结果（支持 14 类标准工具语义与参数习惯双向互译，如 Codex `apply_patch` ⇄ Edit/Write）、图片媒体附件、超长外置工具输出文件以及上下文压缩摘要边界。
   - **可选目标同步端面（`TargetSurface`）**：默认 **全部同步（桌面端 + CLI）**，也可按需单独仅写入目标平台的 **桌面端**（含桌面端专属 SQLite Catalog / Summary 索引注册）或 **CLI 端**。
3. **本地记忆集中管理（`MemoriesView`）**
   - 统一查看、在线编辑、新建与清理三家厂商的本地记忆文件。
4. **扩展资产中心（`ExtensionsView`）**
   - 集中盘点各平台的 **Skills**、**Plugins** 与 **MCP Servers**，支持插件启停切换，以及将自定义 Skill 或 MCP Server 配置一键分发到多家厂商。
5. **个人偏好与全局指令广播（`PreferencesView`）**
   - 集中管理各家模型/审批偏好配置，支持将统一编码规范与个人全局提示词一键广播同步至 `AGENTS.md`、`CLAUDE.md` 与 `GEMINI.md`。
6. **系统架构监控与日志诊断中心（`SystemArchView` / `LogsView`）**
   - **全链路结构化日志**：前后端通过 `X-Request-ID` / `trace_id` 全链路串联，内置 API Key / Bearer Token / MCP 环境变量自动脱敏（`***REDACTED***`）、内存环形缓冲实时流、滚动落盘（`agenthub.jsonl` / `agenthub.log` / `error.log` / `supervisor.log`）、运行期免重启切换日志级别，以及一键导出脱敏诊断 `.zip` 包。
   - **厂商版本升级防崩与漂移监控**：对厂商底层新增未知字段、未知内容块与 SQLite 新增列采用宽容解析与动态列反射（`PRAGMA table_info`），实时记录 Schema 演进漂移通知而不崩溃。

---

## 二、分层解耦架构设计

为应对各家厂商 **CLI 与桌面端存储机制分叉** 以及高频版本迭代，每个厂商适配器均严格拆分为独立维护的四层结构：

```text
Unified IR (统一会话中间表示: 消息 / 思考链 / 标准工具调用 / CAS 媒体附件 / 压缩边界)
   │
   ├── core.py             # 厂商共享协议层（消息序列化、工具映射、Protobuf / JSONL 编解码）
   ├── cli_surface.py      # CLI 端独立读写与会话索引层（如 session_index.jsonl / history.jsonl / SQLite CLI）
   ├── desktop_surface.py  # 桌面端独立读写与 GUI 数据库注册层（如 Codex 三库注册 / Antigravity summaries+FTS5）
   └── config_store.py     # 厂商本地记忆、Skills、Plugins、MCP 与偏好配置读写层
```

---

## 三、本地开发与启动（独立 `local/` 启动目录）

工程完全遵循标准 Python / Node 约定，**源码中不绑定任何硬编码本机路径**（兼容 Conda、`venv`、`uv` 或系统环境）：

### 1. 环境准备

1. **安装后端依赖**（任选常用的虚拟环境方式）：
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

### 2. 本地环境变量配置（可选，`local/.env.local`）

默认情况下，启动器直接使用当前激活的 Python 解释器（`sys.executable`）与系统 `PATH` 中的 `node` / `npm`。
如需指定特定虚拟环境路径、自定义端口或调整日志策略，可将 [`local/.env.example`](local/.env.example) 复制为 `local/.env.local`（已加入 `.gitignore`）：

| 配置分类 | 变量名 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| **工具链覆盖** | `AGENTHUB_PYTHON` | *(当前解释器)* | 指定虚拟环境 Python 可执行文件绝对路径 |
| | `AGENTHUB_NODE_DIR` | *(系统 PATH)* | 指定 Node.js 所在目录（未配全局 `PATH` 时使用） |
| **开发启动行为** | `AGENTHUB_BACKEND_PORT` | `8765` | 后端 FastAPI 端口（被占用时自动顺延分配空闲端口） |
| | `AGENTHUB_FRONTEND_PORT` | `5173` | 前端 Vite HMR 热加载端口 |
| | `AGENTHUB_DEV_MODE` | `desktop` | 启动模式：`desktop`（原生窗口）\| `browser` \| `headless` |
| | `AGENTHUB_BACKEND_RELOAD` | `true` | 修改后端 Python 代码保存时是否自动热重载 |
| | `AGENTHUB_DEVTOOLS` | `false` | 原生桌面窗口启动时是否默认打开 WebView2 调试面板 |
| **数据与实时同步** | `AGENTHUB_DATA_DIR` | `data` | 本地 FTS5 索引库（`agenthub.sqlite`）与 CAS 媒体存储目录 |
| | `AGENTHUB_AUTO_INDEX_ON_STARTUP` | `true` | 服务启动后是否在后台自动增量对账三家会话索引 |
| | `AGENTHUB_REALTIME_WATCH` | `true` | 是否启用后台 `watchdog` 实时文件监听与 SSE 增量同步 |
| | `AGENTHUB_WATCH_DEBOUNCE_MS` | `1200` | 流式写入静默防抖窗口（毫秒） |
| | `AGENTHUB_WATCH_MAX_WAIT_MS` | `5000` | 连续流式输出期间的最大节流推送间隔（毫秒） |
| **日志与诊断** | `AGENTHUB_LOG_LEVEL` | `INFO` | 初始日志级别：`DEBUG` \| `INFO` \| `WARNING` \| `ERROR` |
| | `AGENTHUB_LOG_DIR` | `logs` | 结构化日志与守护进程日志落盘目录 |
| | `AGENTHUB_LOG_CONSOLE` | `true` | 是否同时向终端输出格式化日志 |
| | `AGENTHUB_LOG_MAX_MB` | `10` | 单个日志文件触发滚动切分的体积上限（MB） |
| | `AGENTHUB_LOG_BACKUP_COUNT` | `5` | 滚动切分保留的历史备份文件份数 |

### 3. 一键启动前后端双热加载开发环境

在项目根目录（或直接在 IDE 中将运行入口指向 `local/dev.py`）执行：

```bash
python local/dev.py
```

由 [`local/process_supervisor.py`](local/process_supervisor.py) 统一拉起并守护：
- **`[BACKEND]` 后端热重载**：启动 FastAPI `uvicorn --reload`，修改 `backend/app/` 下任意 `.py` 自动重载。
- **`[FRONTEND]` 前端 HMR 热更新**：启动 Vite Dev Server 并将 `/api` 动态代理至后端实际端口，修改 `frontend/src/` 毫秒级无刷新热更新。
- **Windows 原生桌面窗口**：通过 `pywebview` 打开原生窗口承载前端；关闭窗口或停止进程时，自动按进程树完整清理 Node/Vite 与 Uvicorn 子进程，不留僵尸进程。

**常用命令行参数：**
- `python local/dev.py --devtools`：打开原生窗口的同时唤起 WebView2 F12 开发者工具
- `python local/dev.py --mode browser`：使用系统浏览器打开前端热加载页面
- `python local/dev.py --mode headless`：仅在后台启动前后端双热加载服务
- `python local/dev.py --smoke-test`：自动化自检前后端服务启动、API 代理连通性与进程树无残留回收

### 4. 生产模式静态构建预览

```bash
python local/prod.py
```

自动执行前端 `vite build` 产出 `frontend/dist` 静态资源，并以单进程原生桌面窗口内嵌 FastAPI 服务运行。

---

## 四、测试与质量验证

测试套件通过 [`backend/tests/conftest.py`](backend/tests/conftest.py) 全局自动开启临时沙箱隔离：所有迁移写入测试均在临时沙箱目录完成，本机真实厂商数据严格只读，且**绝不向正式 `data/` 或 `logs/` 目录写入测试记录**。

```bash
# 1. 运行后端全量自动化测试（端到端检索 + 六向跨厂商迁移回读 + 工具/图片/压缩转换 + 日志脱敏隔离）
cd backend
pytest tests -v

# 2. 运行前端 TypeScript 类型检查与生产构建验证
cd frontend
npm run build

# 3. 运行本地启动器全链路冒烟测试
python local/dev.py --smoke-test
```

---

## 五、核心目录结构

```text
AgentHub/
├── environment.yml                         # Conda 环境声明文件
├── THIRD_PARTY_NOTICES.md                  # 架构参考与开源致谢说明
├── local/                                  # 【独立本地开发启动与进程守护层】
│   ├── .env.example                        # 本地开发环境变量中文注释模板
│   ├── config.py                           # 环境变量解析、工具链寻址与空闲端口分配
│   ├── process_supervisor.py               # 前后端输出聚合、supervisor.log 落盘与进程树回收
│   ├── dev.py                              # 本地开发一键联动启动 (FastAPI --reload + Vite HMR + 原生窗口)
│   └── prod.py                             # 前端静态编译 + 单进程原生桌面窗口预览
├── backend/
│   ├── app/
│   │   ├── core/
│   │   │   ├── logging_system.py           # 全链路 trace_id、敏感凭证自动脱敏、滚动日志与诊断 ZIP 导出
│   │   │   └── schema_tolerant.py          # 厂商升级防崩层（未知字段透传、SQLite 动态列反射与漂移监控）
│   │   ├── platform/os_adapter.py          # 跨系统适配层（Windows 已激活 / macOS 已预置 / 多机路径映射）
│   │   ├── cloud/seams.py                  # 云同步引擎、付费权益门禁与远端指令总线预留层
│   │   ├── models/ir.py                    # 统一会话 IR、端面同步枚举 (TargetSurface) 与扩展资产模型
│   │   ├── vendors/                        # 插件化厂商能力注册表 + 外置 tool_mappings.json
│   │   ├── adapters/                       # 四层解耦厂商适配器实现
│   │   │   ├── base.py                     # CLI/Desktop 分叉端面抽象基类与组合协调器
│   │   │   ├── common.py                   # UUIDv7 生成、只读 SQLite 连接等公共工具
│   │   │   ├── codex/                      # Codex: core / cli_surface / desktop_surface / config_store
│   │   │   ├── claude_code/                # Claude Code: core / cli_surface / desktop_surface / config_store
│   │   │   └── antigravity/                # Antigravity: core / cli_surface / desktop_surface / config_store
│   │   ├── db/hub_db.py                    # SQLite FTS5 全文检索索引库 + CAS 媒体资产元数据表
│   │   ├── services/
│   │   │   ├── hub_manager.py              # 核心业务编排、指纹增量对账与指令分发器
│   │   │   ├── realtime_sync.py            # watchdog 目录监听、防抖/节流合并、自写抑制与 SSE 广播总线
│   │   │   ├── tool_translator.py          # 14 类标准工具名与参数跨平台双向互译器
│   │   │   ├── media_store.py              # SHA-256 内容寻址图片去重存储与跨平台搬迁
│   │   │   └── exporter.py                 # Markdown / IR JSON / 离线 ZIP 导出器
│   │   ├── api/routes.py                   # FastAPI REST 接口层
│   │   ├── main.py                         # FastAPI 应用工厂、分级慢请求追踪中间件与静态资源托管
│   │   └── desktop.py                      # Windows 原生 WebView2 桌面窗口宿主
│   └── tests/
│       ├── conftest.py                     # Pytest 全局日志与数据沙箱隔离夹具
│       ├── test_hub_e2e.py                 # 全模块端到端检索、端面隔离与日志脱敏测试
│       └── test_migration_core.py          # 核心转换引擎、14 类工具互译与全位置图片迁移专项测试
└── frontend/                               # 独立前端工程 (React 19 + TypeScript + Vite)
    └── src/
        ├── api/                            # 解耦 API 客户端 (types.ts / client.ts / logger.ts)
        ├── components/                     # 通用 UI 组件库、全局异常边界 (ErrorBoundary)、Markdown/KaTeX 渲染器
        ├── features/                       # 按领域拆分的六大模块 (sessions / memories / extensions / preferences / system / logs / layout)
        ├── i18n/                           # 多语言国际化文案与上下文 (I18nProvider)
        └── theme/                          # 深/浅双色主题变量与样式体系
```
