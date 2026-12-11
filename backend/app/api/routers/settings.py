"""FastAPI router for Model Settings and Runtime Provider Binding Swapping."""

from __future__ import annotations

import contextlib
import hmac
import ipaddress
import re
import socket
from pathlib import Path
from urllib.parse import urlparse
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.security import get_client_ip, pin_attempt_tracker, require_api_auth
from app.providers.registry import get_registry

logger = get_logger(__name__)

router = APIRouter(prefix="/api/settings", tags=["settings"], dependencies=[Depends(require_api_auth)])


class UpdateBindingsRequest(BaseModel):
    """Request payload to update task provider bindings."""

    task_bindings: dict[str, str] = Field(
        ...,
        description="Mapping of task names to configured provider IDs",
        examples=[
            {
                "query_planner": "ollama_llama",
                "answerer": "ollama_llama",
                "layout_analysis": "ollama_vlm",
                "embedding": "local_embed_bge",
                "ocr": "tesseract_ocr",
            }
        ],
    )


@router.get("/model-bindings", summary="Get active task-provider bindings and provider status")
async def get_model_bindings(
    _auth: str = Depends(require_api_auth),
) -> dict[str, Any]:
    """Retrieve current task bindings and reachability status for all configured providers."""
    settings = get_settings()
    model_cfg = settings.load_model_config()
    registry = get_registry()

    providers_status = await registry.get_available_providers()

    return {
        "task_bindings": model_cfg.task_bindings,
        "configured_providers": [
            {
                "id": p_id,
                "provider": p_cfg.provider,
                "model": p_cfg.model,
                "base_url": p_cfg.base_url,
                "context_window": p_cfg.context_window,
                "supports_vision": p_cfg.supports_vision,
                "supports_tool_use": p_cfg.supports_tool_use,
                "embedding_dim": p_cfg.embedding_dim,
            }
            for p_id, p_cfg in model_cfg.providers.items()
        ],
        "provider_reachability": providers_status,
    }


@router.put("/model-bindings", summary="Update task-provider bindings at runtime")
async def update_model_bindings(
    request: UpdateBindingsRequest,
    _auth: str = Depends(require_api_auth),
) -> dict[str, Any]:
    """Update task bindings dynamically and persist to model_config.yaml."""
    settings = get_settings()
    model_cfg = settings.load_model_config()

    # Validate that all requested providers exist in configuration
    for _task, provider_id in request.task_bindings.items():
        if provider_id not in model_cfg.providers:
            raise HTTPException(
                status_code=400,
                detail=f"Provider '{provider_id}' is not defined in model_config.yaml",
            )

    # Update in-memory model config
    model_cfg.task_bindings.update(request.task_bindings)

    # Persist to model_config.yaml on disk
    saved = settings.save_model_config(model_cfg)

    # Clear registry cache and reload fresh configuration
    registry = get_registry()
    registry.invalidate_all()

    logger.info(
        "Updated task model bindings at runtime and persisted to disk",
        extra={"new_bindings": request.task_bindings, "saved_to_disk": saved},
    )

    result: dict[str, Any] = {
        "status": "updated",
        "saved_to_disk": saved,
        "task_bindings": model_cfg.task_bindings,
    }
    if not saved:
        result["warning"] = (
            "Task bindings updated in memory for the active session, "
            "but could not be persisted to model_config.yaml on disk. "
            "Verify host volume mount permissions."
        )
    return result


@router.post("/model-bindings/reset", summary="Reset task-provider bindings to system defaults")
async def reset_model_bindings(
    _auth: str = Depends(require_api_auth),
) -> dict[str, Any]:
    """Reset task model bindings back to default configuration."""
    from app.core.config import DEFAULT_TASK_BINDINGS
    settings = get_settings()
    model_cfg = settings.load_model_config()

    default_bindings = dict(DEFAULT_TASK_BINDINGS)

    # Ensure all default providers exist or fall back safely
    for task, provider_id in default_bindings.items():
        if provider_id in model_cfg.providers:
            model_cfg.task_bindings[task] = provider_id

    saved = settings.save_model_config(model_cfg)
    registry = get_registry()
    registry.invalidate_all()

    logger.info(
        "Reset model task bindings to default configuration",
        extra={"saved_to_disk": saved},
    )

    result: dict[str, Any] = {
        "status": "reset_to_default",
        "saved_to_disk": saved,
        "task_bindings": model_cfg.task_bindings,
    }
    if not saved:
        result["warning"] = (
            "Task bindings reset in memory for the active session, "
            "but could not be persisted to model_config.yaml on disk. "
            "Verify host volume mount permissions."
        )
    return result


class LaptopNodeToggleRequest(BaseModel):
    enabled: bool
    tunnel_url: str | None = None
    default_model: str | None = None


_LAPTOP_NODE_RUNTIME: dict[str, Any] = {
    "enabled": False,
    "tunnel_url": "",
    "default_model": "llama3.1:8b",
    "available_models": [],
    "online": False,
    "_initialized": False,
}




_LOCAL_TUNNEL_HOSTNAMES: frozenset[str] = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
})

_LOCAL_TUNNEL_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".home.arpa",
    ".home",
    ".lan",
)


def _validate_resolved_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_local: bool,
) -> None:
    """Validate an IP address (unwrapping IPv4-mapped IPv6) against SSRF ranges."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
        _validate_resolved_ip(ip_obj.ipv4_mapped, allow_local=allow_local)
        return
    if ip_obj.is_link_local or str(ip_obj).startswith("169.254."):
        raise ValueError("Invalid tunnel URL: link-local and metadata addresses are forbidden")
    if not allow_local and (
        ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_unspecified
        or ip_obj.is_reserved
        or ip_obj.is_multicast
    ):
        raise ValueError(
            "Invalid tunnel URL: loopback and private network addresses require ALLOW_LOCAL_TUNNEL_URL=true"
        )


def validate_tunnel_url(url: str, *, allow_local: bool = False) -> str:
    """Validate laptop tunnel URL against SSRF targets (loopback, RFC1918, local domains, DNS, link-local/metadata)."""
    cleaned = (url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Invalid tunnel URL: must be a valid http:// or https:// URL")

    host = parsed.hostname.strip().lower().strip("[]").rstrip(".")
    if host in ("metadata.google.internal", "metadata", "instance-data"):
        raise ValueError("Invalid tunnel URL: cloud metadata host is forbidden")

    ip_obj = None
    with contextlib.suppress(ValueError):
        ip_obj = ipaddress.ip_address(host)

    if ip_obj is not None:
        _validate_resolved_ip(ip_obj, allow_local=allow_local)
    else:
        if not allow_local and (
            host in _LOCAL_TUNNEL_HOSTNAMES or host.endswith(_LOCAL_TUNNEL_SUFFIXES)
        ):
            raise ValueError(
                "Invalid tunnel URL: local hostnames require ALLOW_LOCAL_TUNNEL_URL=true"
            )
        addr_infos: list[Any] = []
        with contextlib.suppress(socket.gaierror, OSError):
            addr_infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        for info in addr_infos:
            resolved_str = str(info[4][0]).split("%", 1)[0]
            resolved_ip = None
            with contextlib.suppress(ValueError):
                resolved_ip = ipaddress.ip_address(resolved_str)
            if resolved_ip is not None:
                _validate_resolved_ip(resolved_ip, allow_local=allow_local)

    return cleaned


def get_laptop_node_runtime_state() -> dict[str, Any]:
    """Retrieve global in-memory runtime state for Sovereign Laptop Node."""
    settings = get_settings()
    if not _LAPTOP_NODE_RUNTIME["_initialized"]:
        _LAPTOP_NODE_RUNTIME["_initialized"] = True
        _LAPTOP_NODE_RUNTIME["tunnel_url"] = settings.laptop_tunnel_url
        _LAPTOP_NODE_RUNTIME["enabled"] = settings.laptop_node_enabled
        _LAPTOP_NODE_RUNTIME["default_model"] = settings.laptop_default_model
    return _LAPTOP_NODE_RUNTIME


@router.get("/laptop-node/status", summary="Get Sovereign Laptop Node status and discovered local models")
async def get_laptop_node_status(
    request: Request,
    x_admin_pin: str | None = Header(None, alias="X-Admin-Pin"),
) -> dict[str, Any]:
    """Public status endpoint to check if host laptop is online and list installed Ollama models."""
    settings = get_settings()
    state = get_laptop_node_runtime_state()
    client_ip = get_client_ip(request)

    is_admin = False
    if x_admin_pin:
        if pin_attempt_tracker.is_locked_out(client_ip):
            raise HTTPException(
                status_code=429,
                detail="Too many failed PIN attempts. Locked out for 15 minutes.",
            )
        expected_pin = settings.laptop_admin_pin.strip()
        if expected_pin and hmac.compare_digest(x_admin_pin.strip().encode(), expected_pin.encode()):
            is_admin = True
            pin_attempt_tracker.reset(client_ip)
        else:
            pin_attempt_tracker.record_failure(client_ip)
            raise HTTPException(status_code=403, detail="Forbidden: Invalid X-Admin-Pin")

    if not state["enabled"]:
        return {
            "enabled": False,
            "online": False,
            "available_models": [],
            "default_model": state.get("default_model", "llama3.1:8b"),
            "tunnel_url": state.get("tunnel_url", "") if is_admin else None,
        }

    tunnel_url = str(state.get("tunnel_url") or settings.laptop_tunnel_url).rstrip("/")
    headers = {
        "ngrok-skip-browser-warning": "true",
        "X-Laptop-Bridge-Secret": settings.laptop_bridge_secret,
    }

    try:
        tunnel_url = validate_tunnel_url(
            tunnel_url,
            allow_local=bool(getattr(settings, "allow_local_tunnel_url", False)),
        )
        async with httpx.AsyncClient(timeout=2.5, headers=headers) as client:
            resp = await client.get(f"{tunnel_url}/api/tags")
            if resp.status_code == 200:
                data = resp.json()
                models = [m["name"] for m in data.get("models", []) if "name" in m]
                state["available_models"] = models
                state["online"] = True
                return {
                    "enabled": True,
                    "online": True,
                    "available_models": models,
                    "default_model": state.get("default_model", "llama3.1:8b"),
                    "tunnel_url": tunnel_url if is_admin else None,
                }
    except Exception as exc:
        logger.debug("Laptop node health check failed", extra={"error": str(exc), "tunnel_url": tunnel_url})

    state["online"] = False
    return {
        "enabled": True,
        "online": False,
        "available_models": [],
        "default_model": state.get("default_model", "llama3.1:8b"),
        "tunnel_url": tunnel_url if is_admin else None,
    }


def _detect_auto_tunnel_url() -> str | None:
    """Auto-detect active Cloudflare tunnel URL from local daemon logs if available."""
    log_p = Path.home() / ".cloudflared_newslens.log"
    if log_p.exists():
        with contextlib.suppress(Exception):
            content = log_p.read_text(encoding="utf-8")
            matches = re.findall(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", content)
            if matches:
                return matches[-1]
    return None


@router.post("/laptop-node/toggle", summary="Toggle Sovereign Laptop Node ON or OFF (Admin PIN Protected)")
async def toggle_laptop_node(
    payload: LaptopNodeToggleRequest,
    request: Request,
    x_admin_pin: str | None = Header(None, alias="X-Admin-Pin"),
    _auth: str = Depends(require_api_auth),
) -> dict[str, Any]:
    """Toggle laptop node access and update tunnel URL. Requires admin PIN with brute-force lockout."""
    client_ip = get_client_ip(request)
    if pin_attempt_tracker.is_locked_out(client_ip):
        raise HTTPException(
            status_code=429,
            detail="Too many failed PIN attempts. Locked out for 15 minutes.",
        )

    settings = get_settings()
    expected_pin = settings.laptop_admin_pin.strip()

    if not expected_pin or not x_admin_pin or not hmac.compare_digest(
        x_admin_pin.strip().encode(), expected_pin.encode()
    ):
        pin_attempt_tracker.record_failure(client_ip)
        raise HTTPException(status_code=403, detail="Forbidden: Invalid or missing X-Admin-Pin")

    pin_attempt_tracker.reset(client_ip)

    tunnel: str | None = None
    if payload.tunnel_url and payload.tunnel_url.strip().lower() not in ("auto", "default", ""):
        try:
            tunnel = validate_tunnel_url(
                payload.tunnel_url,
                allow_local=bool(getattr(settings, "allow_local_tunnel_url", False)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        tunnel = _detect_auto_tunnel_url()

    state = get_laptop_node_runtime_state()
    state["enabled"] = payload.enabled
    if tunnel:
        state["tunnel_url"] = tunnel
    if payload.default_model:
        state["default_model"] = payload.default_model.strip()

    # Clear provider cache so newly activated tunnel settings take immediate effect
    registry = get_registry()
    registry.invalidate_all()

    # If enabled, refresh status and discover models
    if state["enabled"]:
        status_res = await get_laptop_node_status(request=request, x_admin_pin=x_admin_pin)
        return {
            "status": "updated",
            "enabled": state["enabled"],
            "online": status_res.get("online", False),
            "available_models": status_res.get("available_models", []),
            "default_model": state["default_model"],
            "tunnel_url": state["tunnel_url"],
        }

    state["online"] = False
    state["available_models"] = []
    return {
        "status": "updated",
        "enabled": False,
        "online": False,
        "available_models": [],
        "default_model": state["default_model"],
        "tunnel_url": state["tunnel_url"],
    }
