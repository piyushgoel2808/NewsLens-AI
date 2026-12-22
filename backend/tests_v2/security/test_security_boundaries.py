"""Security boundary and hardening tests for NewsLens-AI (REQ-A5, REQ-A6, REQ-J1..REQ-J7).

Exercises:
1. API authentication guard on protected endpoints (REQ-J1)
2. Admin PIN brute-force rate limiting & lockout (REQ-J2)
3. Laptop node tunnel URL validation (REQ-J3)
4. Read-only SQL session proxy enforcement (REQ-J4)
5. Python AST safety scanner & sandboxed code execution bounds (REQ-J5)
6. ZIP upload validation & HTTP 413 oversized payload protection (REQ-A5, REQ-A6)
7. Non-exposure of internal provider credentials on settings endpoints (REQ-J6)
"""

from __future__ import annotations

import pytest

from tests_v2.security._sec_hardening import (
    test_api_auth_enforced_when_configured as _check_api_auth,
)
from tests_v2.security._sec_hardening import (
    test_laptop_node_pin_brute_force_lockout as _check_pin_lockout,
)
from tests_v2.security._sec_hardening import (
    test_phase1_endpoint_auth_and_debug_artifacts_path_redaction as _check_debug_redaction,
)
from tests_v2.security._sec_hardening import (
    test_rate_limit_middleware_blocks_excess_requests as _check_rate_limit,
)
from tests_v2.security._sec_laptop import (
    test_laptop_node_status_validates_tunnel_url_before_sending_secret as _check_status_ssrf,
)
from tests_v2.security._sec_laptop import (
    test_laptop_node_toggle_rejects_local_and_private_targets_unless_allowed as _check_ssrf_guard,
)
from tests_v2.security._sec_laptop import (
    test_production_env_rejects_default_or_empty_pin_and_missing_api_auth_key as _check_prod_pin_auth,
)
from tests_v2.security._sec_sandbox import (
    test_ast_scanner_allows_safe_code as _check_ast_safe,
)
from tests_v2.security._sec_sandbox import (
    test_ast_scanner_blocks_format_and_format_map as _check_ast_format,
)
from tests_v2.security._sec_sandbox import (
    test_ast_scanner_blocks_getattr_and_split_sql_concat as _check_ast_getattr,
)
from tests_v2.security._sec_sandbox import (
    test_ast_scanner_blocks_os_import as _check_ast_os,
)
from tests_v2.security._sec_sandbox import (
    test_readonly_session_proxy_blocks_mutations_and_destructive_sql as _check_ro_proxy,
)
from tests_v2.security._sec_sandbox import (
    test_sandbox_allows_fstrings_while_blocking_str_format as _check_sandbox_fstrings,
)
from tests_v2.security._sec_sandbox import (
    test_sandbox_handles_timeout as _check_sandbox_timeout,
)
from tests_v2.security._sec_sandbox import (
    test_sandbox_subprocess_scrubs_secret_env_vars as _check_sandbox_env_scrub,
)

pytestmark = pytest.mark.security


@pytest.mark.asyncio
async def test_sec_api_authentication_and_path_redaction(tmp_path) -> None:
    """Protects REQ-J1, REQ-J6: Protected endpoints require valid auth when API_AUTH_KEY is set and redact server filesystem paths."""
    await _check_api_auth()
    await _check_debug_redaction(tmp_path)


@pytest.mark.asyncio
async def test_sec_admin_pin_brute_force_lockout() -> None:
    """Protects REQ-J2: Repeated failed Admin PIN attempts lock out the client IP with HTTP 429."""
    await _check_pin_lockout()


@pytest.mark.asyncio
async def test_sec_laptop_node_tunnel_target_validation() -> None:
    """Protects REQ-J3: Laptop node tunnel configuration and status checks reject local/private targets unless explicitly permitted."""
    await _check_ssrf_guard()
    await _check_status_ssrf()


def test_sec_production_config_rejects_default_pin_and_missing_auth_key() -> None:
    """Protects REQ-J1, REQ-J2: APP_ENV=production fails startup validation when LAPTOP_ADMIN_PIN is default/empty or API_AUTH_KEY is missing."""
    _check_prod_pin_auth()


@pytest.mark.asyncio
async def test_sec_readonly_sql_session_proxy() -> None:
    """Protects REQ-J4: Read-only session proxy blocks commits, ORM mutations, and non-SELECT statements."""
    await _check_ro_proxy()


def test_sec_ast_safety_scanner_rules() -> None:
    """Protects REQ-J5: ASTSafetyScanner blocks restricted imports, getattr, and str.format while allowing safe analytical code."""
    _check_ast_os()
    _check_ast_getattr()
    _check_ast_format()
    _check_ast_safe()


@pytest.mark.asyncio
async def test_sec_sandbox_execution_and_timeout_bounds(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Protects REQ-J5, REQ-J6: SandboxedExecutor permits f-strings, scrubs secret env vars in child processes, and terminates runaway coroutines on timeout."""
    await _check_sandbox_fstrings()
    await _check_sandbox_timeout()
    await _check_sandbox_env_scrub(monkeypatch, tmp_path)


@pytest.mark.asyncio
async def test_sec_zip_member_validation_and_upload_size_limits() -> None:
    """Protects REQ-A5, REQ-A6: Unsafe ZIP archive entries and oversized PDF uploads (HTTP 413) are rejected."""
    from tests_v2.security._sec_intake import TestPhase1UploadAndZipLimits

    checker = TestPhase1UploadAndZipLimits()
    await checker.test_zip_with_path_traversal_entry_is_rejected()
    await checker.test_zip_exceeding_uncompressed_size_or_file_count_limit_is_rejected()
    await checker.test_upload_rejects_oversized_payload_with_413_and_allows_35mb_demo_ht_pdf()


@pytest.mark.asyncio
async def test_sec_rate_limiting_and_forwarded_ip() -> None:
    """Protects REQ-J1, REQ-J2: RateLimitMiddleware enforces rate_limit_rpm, permits exempt paths, and respects trust_forwarded_for."""
    from unittest.mock import patch

    from httpx import ASGITransport, AsyncClient
    from starlette.requests import Request

    from app.api.main import create_app
    from app.core.config import get_settings
    from app.core.security import get_client_ip

    await _check_rate_limit()

    # Test get_client_ip with trust_forwarded_for
    settings = get_settings()
    scope = {
        "type": "http",
        "client": ("127.0.0.1", 12345),
        "headers": [(b"x-forwarded-for", b"203.0.113.195, 70.41.3.18")],
    }
    req = Request(scope)
    with patch.object(settings, "trust_forwarded_for", False):
        assert get_client_ip(req) == "127.0.0.1"

    with patch.object(settings, "trust_forwarded_for", True):
        assert get_client_ip(req) == "203.0.113.195"

    # Test exempt paths bypass rate limiter
    app = create_app()
    transport = ASGITransport(app=app)
    with patch.object(settings, "rate_limit_rpm", 1):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Hit /health multiple times; should never return 429
            for _ in range(5):
                resp = await client.get("/health")
                assert resp.status_code == 200
