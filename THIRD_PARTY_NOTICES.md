# Third-Party Notices

AgentHub incorporates and adapts open-source components and schema/mapping concepts from the following MIT-licensed projects:

## 1. session-migrate
- Repository: https://github.com/xhluca/session-migrate
- License: MIT License
- Copyright (c) 2026 xhluca
- Used/Adapted: Clean-room JSONL/SQLite/Protobuf format parsing and serialization foundations for Claude Code, Codex, and Antigravity, extended in AgentHub for full thinking extraction, cross-vendor tool schema translation, Codex SQLite dual-source history & `history_base` lineage, and Windows compatibility.

## 2. sessionview
- Repository: https://github.com/tyql688/sessionview
- License: MIT License
- Copyright (c) 2026 tyql688
- Used/Adapted: Canonical tool alias mapping registry across Claude Code, Codex, and Antigravity, and Antigravity `<USER_REQUEST>` / `<ADDITIONAL_METADATA>` parsing patterns.

## 3. agentsync
- Repository: https://github.com/x0c/agentsync
- License: MIT License
- Copyright (c) 2026 x0c
- Used/Adapted: Markdown heading-aware rule chunking for Antigravity's 24 KB rule limit and multi-runtime skill/MCP distribution patterns.

---

### MIT License Text

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
