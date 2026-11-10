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
    test_laptop_node_pin_brute_force_lockout as _check_pin_lockout,
    test_phase1_endpoint_auth_and_debug_artifacts_path_redaction as _check_debug_redaction,
)
from tests_v2.security._sec_laptop import (
    test_laptop_node_toggle_rejects_local_and_private_targets_unless_allowed as _check_ssrf_guard,
)
from tests_v2.security._sec_sandbox import (
    test_ast_scanner_allows_safe_code as _check_ast_safe,
    test_ast_scanner_blocks_format_and_format_map as _check_ast_format,
    test_ast_scanner_blocks_getattr_and_split_sql_concat as _check_ast_getattr,
    test_ast_scanner_blocks_os_import as _check_ast_os,
    test_readonly_session_proxy_blocks_mutations_and_destructive_sql as _check_ro_proxy,
    test_sandbox_allows_fstrings_while_blocking_str_format as _check_sandbox_fstrings,
    test_sandbox_handles_timeout as _check_sandbox_timeout,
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
    """Protects REQ-J3: Laptop node tunnel configuration rejects local/private targets unless explicitly permitted."""
    await _check_ssrf_guard()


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
async def test_sec_sandbox_execution_and_timeout_bounds() -> None:
    """Protects REQ-J5: SandboxedExecutor permits f-strings and terminates runaway coroutines on timeout."""
    await _check_sandbox_fstrings()
    await _check_sandbox_timeout()


@pytest.mark.asyncio
async def test_sec_zip_member_validation_and_upload_size_limits() -> None:
    """Protects REQ-A5, REQ-A6: Unsafe ZIP archive entries and oversized PDF uploads (HTTP 413) are rejected."""
    from tests_v2.security._sec_intake import TestPhase1UploadAndZipLimits

    checker = TestPhase1UploadAndZipLimits()
    await checker.test_zip_with_path_traversal_entry_is_rejected()
    await checker.test_zip_exceeding_uncompressed_size_or_file_count_limit_is_rejected()
    await checker.test_upload_rejects_oversized_payload_with_413_and_allows_35mb_demo_ht_pdf()
