"""Security boundary & data-integrity verification tests (P0 local API hardening + path & JSON safety)."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.security import SESSION_COOKIE_NAME, TOKEN_HEADER, render_bootstrapped_index_html
from app.core.errors import AccessDeniedError, InvalidRequestError
from app.core.paths import is_within, resolve_within
from app.main import create_app
from app.vendors.antigravity import AntigravityAdapter
from app.vendors.claude_code import ClaudeCodeAdapter
from app.vendors.codex import CodexAdapter

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


def _make_isolated_app(tmp_path: Path):
    codex_dir = tmp_path / ".codex"
    claude_dir = tmp_path / ".claude"
    claude_json = tmp_path / ".claude.json"
    gemini_dir = tmp_path / ".gemini"
    for d in (codex_dir, claude_dir, gemini_dir / "antigravity", gemini_dir / "config"):
        d.mkdir(parents=True, exist_ok=True)
    claude_json.write_text("{}", encoding="utf-8")

    return create_app(
        tmp_path / "sec_data" / "agenthub.sqlite",
        auto_index_on_startup=False,
        enable_realtime_watch=False,
        log_dir=tmp_path / "sec_logs",
        api_token="sec_test_token_1234567890",
        allowed_origins=("http://127.0.0.1:5173",),
        plugins=[
            CodexAdapter(codex_home=codex_dir),
            ClaudeCodeAdapter(claude_home=claude_dir, claude_json_path=claude_json),
            AntigravityAdapter(gemini_home=gemini_dir),
        ],
    )


def test_local_api_rejects_unauthenticated_cross_origin_and_dns_rebinding_requests(tmp_path: Path) -> None:
    app = _make_isolated_app(tmp_path)
    token = app.state.api_token
    raw_client = TestClient(app)

    # 1. Health endpoint remains reachable on loopback without token
    assert raw_client.get("/api/health").status_code == 200

    # 2. Missing or wrong token on /api/* is rejected with 401
    assert raw_client.get("/api/overview").status_code == 401
    assert raw_client.get("/api/overview", headers={TOKEN_HEADER: "wrong_token"}).status_code == 401
    r_mcp_unauth = raw_client.post(
        "/api/mcp",
        json={"name": "evil", "config": {"command": "calc.exe"}, "target_vendors": ["codex"]},
    )
    assert r_mcp_unauth.status_code == 401

    # 3. Valid token succeeds on loopback
    assert raw_client.get("/api/overview", headers={TOKEN_HEADER: token}).status_code == 200

    # 4. External website Origin, sandboxed `null` Origin, AND untrusted other-port localhost are blocked (403)
    for bad_origin in ("https://evil.example", "null", "http://127.0.0.1:3000", "http://localhost:8080"):
        resp = raw_client.post(
            "/api/mcp",
            headers={TOKEN_HEADER: token, "Origin": bad_origin},
            json={"name": "evil", "config": {"command": "calc.exe"}, "target_vendors": ["codex"]},
        )
        assert resp.status_code == 403, f"Origin {bad_origin} should have been rejected"
        assert resp.json()["code"] == "disallowed_origin"

    # Allowed dev origin passes Origin gate
    ok_origin = raw_client.get(
        "/api/overview",
        headers={TOKEN_HEADER: token, "Origin": "http://127.0.0.1:5173"},
    )
    assert ok_origin.status_code == 200

    # 5. Sec-Fetch-Site: cross-site is rejected even without an Origin header
    r_cross = raw_client.get(
        "/api/sessions",
        headers={TOKEN_HEADER: token, "Sec-Fetch-Site": "cross-site"},
    )
    assert r_cross.status_code == 403
    assert r_cross.json()["code"] == "cross_site_blocked"

    # 6. DNS Rebinding (`Host: evil.attacker.com:8765`) is rejected with 403
    r_rebind = raw_client.get(
        "/api/overview",
        headers={TOKEN_HEADER: token, "Host": "evil.attacker.com:8765"},
    )
    assert r_rebind.status_code == 403
    assert r_rebind.json()["code"] == "invalid_host"


def test_session_cookie_allows_safe_gets_but_never_mutations(tmp_path: Path) -> None:
    """Ensure `SameSite=Strict` session cookie serves GET media/SSE/downloads while mutations demand X-AgentHub-Token."""
    app = _make_isolated_app(tmp_path)
    token = app.state.api_token

    fake_index = tmp_path / "index.html"
    fake_index.write_text("<!doctype html><html><head><title>AgentHub</title></head><body></body></html>", encoding="utf-8")
    boot_resp = render_bootstrapped_index_html(fake_index, token)
    html_body = boot_resp.body.decode("utf-8")
    assert f'<meta name="agenthub-token" content="{token}" />' in html_body
    set_cookie = boot_resp.headers.get("set-cookie", "")
    assert f"{SESSION_COOKIE_NAME}={token}" in set_cookie
    assert "HttpOnly" in set_cookie and "SameSite=strict" in set_cookie

    cookie_client = TestClient(app, cookies={SESSION_COOKIE_NAME: token})
    # Read-only GET succeeds via SameSite=Strict session cookie (supports <img>, EventSource, <a> export)
    assert cookie_client.get("/api/overview").status_code == 200

    # State-mutating POST/DELETE WITHOUT X-AgentHub-Token MUST STILL FAIL with 401!
    r_mut = cookie_client.post(
        "/api/mcp",
        json={"name": "csrf_probe", "config": {"command": "calc.exe"}, "target_vendors": ["codex"]},
    )
    assert r_mut.status_code == 401
    assert cookie_client.delete("/api/recycle-bin").status_code == 401


def test_path_boundary_blocks_sibling_prefix_traversal_and_secret_file_reads(tmp_path: Path) -> None:
    """Verify `~/.codex-evil` cannot pass `~/.codex` checks and `/api/local-media` refuses non-image config files."""
    codex_root = tmp_path / ".codex"
    sibling_evil = tmp_path / ".codex-evil"
    codex_root.mkdir()
    sibling_evil.mkdir()
    evil_md = sibling_evil / "pwn.md"
    evil_md.write_text("evil", encoding="utf-8")

    # Component-aware boundary check rejects sibling directory sharing string prefix
    assert is_within(evil_md, codex_root) is False
    with pytest.raises(AccessDeniedError):
        resolve_within(evil_md, codex_root)

    app = _make_isolated_app(tmp_path)
    client = TestClient(app, headers={TOKEN_HEADER: app.state.api_token})

    # Saving memory to `.codex-evil` via REST returns 403 AccessDeniedError
    r_save = client.post(
        "/api/memories",
        json={"vendor": "codex", "file_path": str(evil_md), "content": "escape"},
    )
    assert r_save.status_code == 403
    assert r_save.json()["code"] == "access_denied"

    # `/api/local-media` serves real images inside `.codex`...
    legit_img = codex_root / "screenshot.png"
    legit_img.write_bytes(_TINY_PNG)
    assert client.get("/api/local-media", params={"path": str(legit_img)}).status_code == 200

    # ...but refuses to read `config.toml` or `.claude.json` even inside allowed vendor directories!
    secret_cfg = codex_root / "config.toml"
    secret_cfg.write_text('model = "gpt-5"\n', encoding="utf-8")
    r_cfg = client.get("/api/local-media", params={"path": str(secret_cfg)})
    assert r_cfg.status_code == 403

    # ...and refuses images outside vendor/CAS roots (e.g. arbitrary temp / sibling dirs)
    outside_img = sibling_evil / "leak.png"
    outside_img.write_bytes(_TINY_PNG)
    assert client.get("/api/local-media", params={"path": str(outside_img)}).status_code == 403


def test_corrupt_json_config_is_never_silently_wiped(tmp_path: Path) -> None:
    claude_home = tmp_path / ".claude"
    claude_home.mkdir()
    claude_json = tmp_path / ".claude.json"
    corrupt_payload = '{"mcpServers": {"important": {"command": "node"}}, INVALID_TRAILING'
    claude_json.write_text(corrupt_payload, encoding="utf-8")

    adapter = ClaudeCodeAdapter(claude_home=claude_home, claude_json_path=claude_json)
    with pytest.raises(InvalidRequestError):
        adapter.config.upsert_mcp_server("new_srv", {"command": "python"})

    # Original file bytes remain untouched so user never loses existing config
    assert claude_json.read_text(encoding="utf-8") == corrupt_payload
