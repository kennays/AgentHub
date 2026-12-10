# AgentHub — 本地多 Agent 控制中心

集中管理 **Codex (Desktop & CLI)**、**Claude Code (Desktop & CLI)**、**Antigravity（反重力）** 的本地会话、**严格跨厂商全量上下文迁移**、本地记忆、Skill / 插件 / MCP 资产与个人偏好。

---

## 一、本地开发与启动（独立 `local/` 启动目录）

项目完全遵循标准 Python / Node 工程约定，**不绑定任何硬编码本机路径**（无论使用 Conda、`venv`、`uv` 还是系统环境均可直接运行）：

1. **安装后端依赖**（任选你习惯的虚拟环境方式）：
   * **Conda**：`conda env create -f environment.yml && conda activate agenthub`
   * **venv / pip**：`pip install -e "./backend[desktop,dev]"`
2. **启动本地联动开发（前后端双热加载 + 原生桌面窗口）**：
   在终端激活环境后（或在 PyCharm 中将 Project Interpreter 指向你的虚拟环境后直接右键运行）：
   ```bash
   python local/dev.py
   ```
   *(若某台机器未将 Node.js 加入系统 `PATH` 或需改默认端口，可复制 `local/.env.example` 为 `local/.env.local` 按需覆盖，`.env.local` 已被 git 忽略)*

执行后由 [`local/process_supervisor.py`](local/process_supervisor.py) 统一拉起并守护：
1. **后端热重载（`[BACKEND]`）**：启动 FastAPI `uvicorn --reload`，修改 `backend/app/` 下任意 `.py` 自动热重载。
2. **前端 HMR 热加载（`[FRONTEND]`）**：启动 Vite Dev Server (`:5173`) 并将 `/api` 动态代理至后端端口，修改 `frontend/src/` 下任意 `.tsx` / `.ts` / `.css` **毫秒级实时热更新（无需刷新或重启窗口）**。
3. **Windows 原生窗口壳**：通过 `pywebview` (Edge WebView2) 直接打开原生桌面窗口挂载 Vite 热加载地址；关闭窗口或点击 IDE 停止按钮时，自动按进程树完整清理 Node/Vite 与 Uvicorn 子进程，绝不残留占端口。

**可选启动参数：**
* `python local/dev.py --devtools`：启动原生窗口时同时打开 WebView2 F12 开发者调试面板（方便直接调前端样式）
* `python local/dev.py --mode browser`：不在原生窗口打开，改为在系统浏览器中打开 Vite 热加载页面
* `python local/dev.py --mode headless`：仅在终端后台运行前后端双热加载服务

### 2. 生产打包预览模式
```bash
python local/prod.py
```
自动执行 `vite build` 产出静态包并以单进程原生桌面窗口启动。

---

## 二、核心目录结构

```text
AgentHub/
├── environment.yml                         # Conda 环境声明模板
├── local/                                  # 【独立本地启动与进程守护层】
│   ├── config.py                           # Conda 环境自动切换、Node.js 自动寻址与可用端口分配
│   ├── process_supervisor.py               # 前后端日志聚合输出与 Windows/macOS 进程树无残留回收
│   ├── dev.py                              # 本地开发一键联动启动 (FastAPI --reload + Vite HMR + 原生窗口)
│   └── prod.py                             # 前端静态编译 + 生产模式原生窗口预览
├── backend/app/
│   ├── core/schema_tolerant.py             # 【厂商版本升级防崩层】未知字段透传、新增块保留、SQLite 列动态反射与漂移监控
│   ├── platform/os_adapter.py              # 【跨系统层】Windows 已激活 + macOS 路径与命令已预置 + 多机工作区路径映射
│   ├── cloud/seams.py                      # 【云协同 & 付费权限 & 远端手机指令总线预留】
│   ├── vendors/                            # 插件化能力协议注册表 + 外置 tool_mappings.json
│   ├── adapters/                           # Claude Code、Codex (SQLite+JSONL 双源)、Antigravity 读写实现
│   ├── db/hub_db.py                        # SQLite FTS5 全文检索 + 多机同步版本/哈希预留字段
│   ├── services/                           # HubManager & Markdown/JSON/ZIP 导出器
│   ├── api/routes.py                       # REST API 接口层
│   └── desktop.py                          # Windows 原生 WebView2 窗口宿主
└── frontend/                               # 完全独立的前端工程 (React + TypeScript + Vite)
    └── src/
        ├── api/                            # 与 UI 完全解耦的纯 TypeScript SDK (types.ts + client.ts)
        ├── styles/                         # SessionView 深/浅双色主题变量与样式
        └── views/                          # 5 大业务模块独立视图组件
```
