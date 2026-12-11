"""Regression tests for NewsLens-AI Group 3 audit findings (security).

Covers:
- F-05: _ReadOnlySessionProxy SQL guard bypassed by comments, newlines, CREATE, REPLACE, multi-statement
- F-06: Settings.mysql_readonly_url defaulting to RW credentials & sandbox_runner swallowing RO setup errors
- F-07: Missing require_api_auth on 21/47 endpoints (including POST /api/photos/{photo_id}/analyze)
- F-24: validate_tunnel_url accepting localhost.localdomain and private-IP resolving domains
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

pytestmark = pytest.mark.regression


@pytest.mark.asyncio
async def test_f05_readonly_session_proxy_blocks_sql_bypass_vectors() -> None:
    """Protects F-05: _ReadOnlySessionProxy blocks SQL comments, newlines, DDL, REPLACE, and stacked queries."""
    from app.agent.sandbox_runner import _ReadOnlySessionProxy

    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value="ok")
    mock_session.scalar = AsyncMock(return_value=11)
    mock_session.scalars = AsyncMock(return_value=[])
    ro = _ReadOnlySessionProxy(mock_session)

    blocked_queries = [
        "DELETE/**/FROM articles WHERE id=999",
        "DELETE\nFROM articles WHERE id=999",
        "CREATE TABLE audit_pwn (id INT)",
        "REPLACE INTO newspapers(id, name) VALUES (999, 'Pwn')",
        "INSERT INTO articles(headline) VALUES ('pwn')",
        "UPDATE articles SET headline = 'pwn' WHERE id = 1",
        "SELECT 1; DROP TABLE articles",
        "SELECT * FROM articles INTO OUTFILE '/tmp/leak.txt'",
        "/* leading comment */ ALTER TABLE articles ADD COLUMN pwn TEXT",
    ]
    for q in blocked_queries:
        with pytest.raises(PermissionError, match="blocked"):
            await ro.execute(q)
        with pytest.raises(PermissionError, match="blocked"):
            await ro.scalar(q)
        with pytest.raises(PermissionError, match="blocked"):
            await ro.scalars(q)

    # Legitimate read-only SELECT / WITH queries (even with string literals or single trailing semicolon) succeed
    assert await ro.execute("SELECT COUNT(*) FROM articles;") == "ok"
    assert await ro.scalar("WITH c AS (SELECT id FROM articles) SELECT COUNT(*) FROM c") == 11
    assert await ro.execute("SELECT headline FROM articles WHERE headline LIKE '%DELETE FROM%'") == "ok"


@pytest.mark.asyncio
async def test_f06_readonly_db_url_refuses_rw_fallback_and_runner_fails_closed() -> None:
    """Protects F-06: mysql_readonly_url never exposes RW user/password; sandbox_runner fails closed on DB setup errors."""
    import json
    from unittest.mock import patch

    from app.agent.sandbox import SandboxedExecutor
    from app.core.config import Settings

    s_unset = Settings(
        mysql_user="newslens",
        mysql_password="rw-secret-password",
        mysql_readonly_user=None,
        mysql_readonly_password=None,
        database_url=None,
    )
    assert s_unset.mysql_readonly_url == ""

    s_same_user = Settings(
        mysql_user="newslens",
        mysql_password="rw-secret-password",
        mysql_readonly_user="newslens",
        mysql_readonly_password="rw-secret-password",
        database_url=None,
    )
    assert s_same_user.mysql_readonly_url == ""

    s_rw_url = Settings(
        database_url="mysql+aiomysql://newslens:rw-secret-password@localhost:3306/newslens",
        mysql_user="newslens",
        mysql_readonly_user=None,
    )
    assert s_rw_url.mysql_readonly_url == ""

    s_ro = Settings(
        mysql_user="newslens",
        mysql_password="rw-secret-password",
        mysql_readonly_user="newslens_ro",
        mysql_readonly_password="ro-secret-password",
        database_url=None,
    )
    assert "newslens_ro:ro-secret-password@" in s_ro.mysql_readonly_url

    # Verify sandbox_runner fails closed (does not silently execute analyze(None, ...)) when db_url is broken
    sandbox = SandboxedExecutor(db_url_readonly="not://a-valid-sqlalchemy-url", timeout_seconds=5)
    res = await sandbox.execute(
        code=(
            "async def analyze(db, query, context):\n"
            "    return {'summary': 'ran_with_db=' + str(db is not None), 'data': []}\n"
        ),
        query="test broken db_url",
    )
    assert res.success is False
    assert "database" in (res.error or "").lower() or "read-only" in (res.error or "").lower()

    # Verify non-SQLite DB where SET SESSION TRANSACTION READ ONLY fails aborts loudly
    fake_session = AsyncMock()
    fake_session.execute = AsyncMock(side_effect=RuntimeError("SET READ ONLY denied"))
    fake_session.__aenter__ = AsyncMock(return_value=fake_session)
    fake_session.__aexit__ = AsyncMock(return_value=None)
    fake_engine = AsyncMock()
    fake_engine.dispose = AsyncMock()

    with (
        patch("sqlalchemy.ext.asyncio.create_async_engine", return_value=fake_engine),
        patch("sqlalchemy.ext.asyncio.async_sessionmaker", return_value=lambda: fake_session),
        patch("sys.stdin.read", return_value=json.dumps({
            "code": "async def analyze(db, query, context):\n    return {'summary': 'ok', 'data': []}\n",
            "query": "test",
            "context": {},
            "db_url": "mysql+aiomysql://newslens_ro:pass@localhost:3306/newslens",
            "max_memory_mb": 256,
        })),
        patch("builtins.print") as mock_print,
    ):
        from app.agent.sandbox_runner import main as runner_main

        await runner_main()
        out_payload = json.loads(mock_print.call_args[0][0])
        assert out_payload["success"] is False
        assert "read-only" in out_payload["error"].lower()


@pytest.mark.asyncio
async def test_f07_all_non_health_api_routes_enforce_api_auth() -> None:
    """Protects F-07: Every non-health API route enforces require_api_auth when API_AUTH_KEY is configured."""
    import inspect
    from unittest.mock import patch

    from fastapi.routing import APIRoute
    from httpx import ASGITransport, AsyncClient

    from app.api.main import create_app
    from app.api.routers import (
        analytics,
        articles,
        health,
        ingest,
        metadata,
        models,
        newspapers,
        query,
    )
    from app.api.routers import settings as settings_router
    from app.core.config import get_settings

    # 1. Static router dependency inspection: 100% of non-health router routes require require_api_auth (or require_media_auth for media GET routes)
    unprotected: list[str] = []
    routers_to_check = [
        analytics.router,
        articles.router,
        articles.media_router,
        health.router,
        ingest.router,
        metadata.router,
        models.router,
        newspapers.router,
        newspapers.media_router,
        query.router,
        settings_router.router,
    ]
    media_paths = {"/api/photos/{photo_id}/image", "/api/pages/{page_id}/image"}
    for rtr in routers_to_check:
        rtr_deps = [getattr(d.dependency, "__name__", str(d.dependency)) for d in rtr.dependencies]
        for r in rtr.routes:
            if not isinstance(r, APIRoute):
                continue
            if r.path in ("/health", "/api/health"):
                continue
            route_deps = [getattr(d.dependency, "__name__", str(d.dependency)) for d in r.dependencies]
            sig = str(inspect.signature(r.endpoint))
            has_api_auth = ("require_api_auth" in str(rtr_deps)) or ("require_api_auth" in str(route_deps)) or ("require_api_auth" in sig)
            has_media_auth = ("require_media_auth" in str(rtr_deps)) or ("require_media_auth" in str(route_deps))
            has_auth = has_api_auth or (has_media_auth and r.path in media_paths)
            if not has_auth:
                unprotected.append(f"{','.join(sorted(r.methods))} {r.path}")

    assert unprotected == [], f"Unprotected non-health API routes found: {unprotected}"

    # 2. Live HTTP enforcement check when API_AUTH_KEY is set
    app = create_app()
    cfg = get_settings()
    with patch.object(cfg, "api_auth_key", "audit-prod-api-key"):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for method, path in (
                ("POST", "/api/photos/10/analyze"),
                ("GET", "/api/articles/101"),
                ("GET", "/api/newspapers"),
                ("GET", "/api/ingest/jobs"),
                ("GET", "/api/entities"),
                ("GET", "/api/models/available"),
                ("GET", "/api/settings/laptop-node/status"),
                ("GET", "/api/query/timeline/suggestions"),
            ):
                resp = await client.request(method, path)
                assert resp.status_code == 401, f"Expected 401 on {method} {path}, got {resp.status_code}"

            health_resp = await client.get("/health")
            assert health_resp.status_code == 200


def test_f24_validate_tunnel_url_blocks_localdomain_and_dns_ssrf() -> None:
    """Protects F-24: validate_tunnel_url blocks .localdomain, IPv4-mapped IPv6, and private-IP DNS targets."""
    import socket
    from unittest.mock import patch

    from app.api.routers.settings import validate_tunnel_url

    for blocked in (
        "https://localhost.localdomain:11434",
        "https://ollama.localdomain:11434",
        "http://ip6-localhost:11434",
        "http://[::ffff:127.0.0.1]:11434",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "https://localhost.:11434",
    ):
        with pytest.raises(ValueError, match="Invalid tunnel URL"):
            validate_tunnel_url(blocked, allow_local=False)

    # DNS resolution returning loopback IP on external-looking domain must be rejected
    with (
        patch(
            "app.api.routers.settings.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))],
        ),
        pytest.raises(ValueError, match="Invalid tunnel URL"),
    ):
        validate_tunnel_url("https://rebind.evil.example:11434", allow_local=False)

    # DNS resolution returning cloud metadata IP must be blocked even if allow_local=True
    with (
        patch(
            "app.api.routers.settings.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))],
        ),
        pytest.raises(ValueError, match="Invalid tunnel URL"),
    ):
        validate_tunnel_url("https://meta-rebind.evil.example", allow_local=True)

    # External ngrok URL resolving to public IP or offline NXDOMAIN remains accepted
    with patch(
        "app.api.routers.settings.socket.getaddrinfo",
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("3.14.15.92", 0))],
    ):
        assert validate_tunnel_url("https://abc.ngrok-free.app", allow_local=False) == "https://abc.ngrok-free.app"

    with patch("app.api.routers.settings.socket.getaddrinfo", side_effect=socket.gaierror("offline")):
        assert validate_tunnel_url("https://abc.ngrok-free.app", allow_local=False) == "https://abc.ngrok-free.app"


@pytest.mark.asyncio
async def test_f07_signed_media_urls_support_img_tags_without_weakening_api_auth() -> None:
    """Protects F-07 + browser <img> compatibility: photo/page images require auth or a valid resource-bound signed URL."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from httpx import ASGITransport, AsyncClient

    from app.api.main import create_app
    from app.core.config import get_settings
    from app.models.article import Photo
    from app.models.base import get_db
    from app.models.newspaper import Page

    app = create_app()
    cfg = get_settings()

    fake_db = AsyncMock()

    async def _fake_execute(stmt: object) -> MagicMock:
        res_mock = MagicMock()
        sql_s = str(stmt)
        if "FROM pages" in sql_s:
            res_mock.scalar_one_or_none.return_value = Page(
                id=5, issue_id=100, page_number=1, raster_object_key="pages/p5.png"
            )
        else:
            res_mock.scalar_one_or_none.return_value = Photo(
                id=10, article_id=101, page_id=1, object_key="photos/p10.png"
            )
        return res_mock

    fake_db.execute = AsyncMock(side_effect=_fake_execute)

    async def _override_get_db():  # type: ignore[no-untyped-def]
        yield fake_db

    fake_store = MagicMock()
    fake_store.get = AsyncMock(return_value=b"\x89PNG\r\n\x1a\nFAKEPNG")
    app.dependency_overrides[get_db] = _override_get_db

    try:
        with (
            patch.object(cfg, "api_auth_key", "audit-prod-api-key"),
            patch("app.storage.get_object_store", return_value=fake_store),
            patch("app.api.routers.newspapers.get_object_store", return_value=fake_store),
        ):
            from app.core.security import build_signed_media_url

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                # 1. Unsigned <img> request without header must fail 401
                assert (await client.get("/api/photos/10/image")).status_code == 401
                assert (await client.get("/api/pages/5/image")).status_code == 401

                # 2. Signed photo URL works without headers (e.g. <img src=...>)
                signed_photo_url = build_signed_media_url("/api/photos/10/image")
                assert "audit-prod-api-key" not in signed_photo_url
                resp_photo = await client.get(signed_photo_url)
                assert resp_photo.status_code == 200
                assert resp_photo.content == b"\x89PNG\r\n\x1a\nFAKEPNG"

                # 3. Signed URL is bound to its exact path (cannot be replayed against another photo or non-media endpoint)
                query_part = signed_photo_url.split("?", 1)[1]
                assert (await client.get(f"/api/photos/99/image?{query_part}")).status_code == 401
                assert (await client.get(f"/api/articles/101?{query_part}")).status_code == 401

                # 4. Expired signature is rejected
                expired_url = build_signed_media_url("/api/photos/10/image", ttl_seconds=-10)
                assert (await client.get(expired_url)).status_code == 401

                # 5. Signed page URL also works for broadsheet page scans
                signed_page_url = build_signed_media_url("/api/pages/5/image")
                resp_page = await client.get(signed_page_url)
                assert resp_page.status_code == 200

                # 6. Direct X-API-Key header still works cleanly
                resp_hdr = await client.get("/api/photos/10/image", headers={"X-API-Key": "audit-prod-api-key"})
                assert resp_hdr.status_code == 200
    finally:
        app.dependency_overrides.clear()

