# AgentHub — 本地多 Agent 控制中心

集中管理 **Codex (Desktop & CLI)**、**Claude Code (Desktop & CLI)**、**Antigravity（反重力）** 的本地会话、**严格跨厂商全量上下文迁移**、本地记忆、Skill / 插件 / MCP 资产与个人偏好。

---

## 一、运行环境与启动方式（Conda + 前后端分离 + Win 原生窗口）

* **Python 环境（Conda）**：`D:\Conda\envs\agenthub`（定义见 [`environment.yml`](environment.yml)）
* **前端环境（Node.js 独立工程）**：`D:\AgentHub\frontend`（React 19 + TypeScript + Vite，默认复用 SessionView 深/浅双色 IDE 主题样式，与后端完全分离）

### 1. 日常使用：直接启动 Windows 原生桌面窗口（推荐）
双击 **`start_desktop.bat`**（或 **`start.bat`**）：
* 自动在后台启动 Conda FastAPI 服务并通过 **`pywebview` (Edge WebView2)** 打开无浏览器地址栏的 Windows 原生桌面窗口。

### 2. 前后端分离开发调试（方便随时替换或重写前端样式）
* **单独启动后端 API (`:8765`)**：运行 `start_backend_dev.bat`
* **单独启动前端热更新 (`:5173`)**：运行 `start_frontend_dev.bat`（Vite 自动代理 `/api` 到 `:8765`）
* **原生窗口挂载实时热更新前端**：`start_desktop.bat --dev-url http://127.0.0.1:5173`
* **重新打包前端静态资源**：在 `frontend/` 执行 `D:\Nodejs\npm.cmd run build`

---

## 二、核心解耦与演进预留架构

```text
D:\AgentHub\
├── environment.yml                         # Conda 环境声明 (D:\Conda\envs\agenthub)
├── start_desktop.bat                       # Windows 原生桌面窗口启动器 (pywebview)
├── start_backend_dev.bat                   # 独立后端 API 开发服务 (:8765)
├── start_frontend_dev.bat                  # 独立前端 Vite 热更新服务 (:5173)
├── backend/app/
│   ├── core/
│   │   └── schema_tolerant.py              # 【厂商版本升级防崩层】未知字段透传、新增消息块保留、SQLite 动态列反射与漂移告警
│   ├── platform/
│   │   └── os_adapter.py                   # 【跨操作系统层】Windows 已激活 + macOS 路径与命令适配已预置 + 多机工作区路径映射器
│   ├── cloud/
│   │   └── seams.py                        # 【云协同 & 付费权限 & 远端手机指令总线预留】EntitlementProvider / CloudSyncTransport / ActionCommandBus
│   ├── vendors/
│   │   ├── registry.py                     # 【插件化能力解耦】SessionReader / SessionWriter / Memory / Extension / Preference 独立协议与注册表
│   │   └── tool_spec/tool_mappings.json    # 【声明式工具映射表】各家新增内置工具时直接改 JSON 即可热加载，无需改 Python 代码
│   ├── adapters/                           # Claude Code、Codex (SQLite+JSONL 双源)、Antigravity 具体读写实现
│   ├── db/hub_db.py                        # SQLite FTS5 全文检索 + 多机云同步预留列 (device_id / sync_revision / content_hash / tombstone)
│   ├── services/                           # HubManager & Markdown/JSON/ZIP 导出器
│   ├── api/routes.py                       # REST API + /api/system/schema-health + /api/command 统一指令入口
│   └── desktop.py                          # Windows 原生 WebView2 窗口宿主
└── frontend/                               # 完全独立的前端工程
    └── src/
        ├── api/                            # 与 UI 完全解耦的纯 TypeScript SDK (types.ts + client.ts)，换任何 UI 框架都不用动
        ├── styles/                         # 复用的 SessionView 深/浅双色主题变量与布局样式 (支持一键切换或整套替换)
        └── views/                          # 5 大业务模块独立视图组件
```
