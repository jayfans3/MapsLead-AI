"""Microsoft OAuth2（设备码流程 + SMTP XOAUTH2）支持，用于 Outlook / Microsoft 365 发件。

Outlook.com 个人邮箱已停用基本认证（密码 / 应用密码都会被 535 拒绝），只能用 OAuth2。
流程：
1. 在 Azure / Entra 注册应用（支持个人 Microsoft 账户、开启「允许公共客户端流」）；
2. 设置里点击「授权 Outlook 账号」→ 后端向微软申请设备码（device code），
   前端把验证码和授权地址展示给用户；
3. 用户在浏览器登录并同意 ``https://outlook.office.com/SMTP.Send`` 权限后，
   后端轮询拿到 access_token / refresh_token 并保存到 ``data/mail_tokens.json``（0600）；
4. 发信时用 refresh_token 自动续期，SMTP 以 ``AUTH XOAUTH2`` 登录。
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
from typing import Any

import httpx

from . import config

AUTHORITY = "https://login.microsoftonline.com"
SCOPE = "https://outlook.office.com/SMTP.Send offline_access"
DEFAULT_TENANT = "common"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
HTTP_TIMEOUT = 15
REFRESH_MARGIN = 120  # 离过期不足 2 分钟就刷新

_TOKEN_LOCK = threading.RLock()
_FLOW_LOCK = threading.Lock()
_FLOWS: dict[str, dict] = {}

_TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,62}$")


class OAuthError(Exception):
    """对外可读的 OAuth 失败原因（不含令牌、不泄露客户端密钥）。"""


# ------------------------------------------------------------------ 令牌存储

def tokens_path():
    return config.MAIL_TOKENS_PATH


def _load_all() -> dict[str, dict]:
    try:
        raw = json.loads(tokens_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    items = raw.get("accounts") if isinstance(raw, dict) else None
    if not isinstance(items, dict):
        return {}
    return {str(k): dict(v) for k, v in items.items() if isinstance(v, dict)}


def _save_all(data: dict[str, dict]) -> None:
    path = tokens_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"accounts": data}, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def get_token(account_id: str) -> dict | None:
    item = _load_all().get(str(account_id))
    return dict(item) if item else None


def authorized(account_id: str) -> bool:
    """该账号是否已保存 refresh_token（不检查网络有效性）。"""
    item = get_token(account_id)
    return bool(item and item.get("refresh_token"))


def clear_token(account_id: str) -> None:
    account_id = str(account_id)
    with _TOKEN_LOCK:
        data = _load_all()
        if account_id in data:
            data.pop(account_id, None)
            _save_all(data)
    with _FLOW_LOCK:
        _FLOWS.pop(account_id, None)


def _store_token_response(account_id: str, payload: dict) -> dict:
    """保存令牌响应；微软可能轮换 refresh_token，缺省时沿用旧值。"""
    account_id = str(account_id)
    expires_in = payload.get("expires_in") or 3600
    try:
        expires_at = time.time() + int(expires_in)
    except (TypeError, ValueError):
        expires_at = time.time() + 3600
    with _TOKEN_LOCK:
        data = _load_all()
        old = data.get(account_id) or {}
        refresh = str(payload.get("refresh_token") or old.get("refresh_token") or "")
        record = {
            "refresh_token": refresh,
            "access_token": str(payload.get("access_token") or ""),
            "expires_at": expires_at,
            "scope": str(payload.get("scope") or old.get("scope") or SCOPE),
            "updated_at": int(time.time()),
        }
        data[account_id] = record
        _save_all(data)
    return record


# ------------------------------------------------------------------ 微软接口

def _tenant(account: dict) -> str:
    tenant = str(account.get("oauth_tenant") or "").strip() or DEFAULT_TENANT
    if not _TENANT_RE.fullmatch(tenant):
        raise OAuthError("OAuth 租户格式无效：请填写 common、consumers、organizations 或租户 ID。")
    return tenant


def _client_id(account: dict) -> str:
    client_id = str(account.get("oauth_client_id") or "").strip()
    if not client_id:
        raise OAuthError("尚未填写 Azure 应用的客户端 ID（Application (client) ID），请先在设置中填写并保存账号。")
    return client_id


def _endpoint(account: dict, name: str) -> str:
    return f"{AUTHORITY.rstrip('/')}/{_tenant(account)}/oauth2/v2.0/{name}"


def _describe_http_error(payload: Any, status: int) -> tuple[str, str]:
    """提取微软错误码与中文说明。"""
    if not isinstance(payload, dict):
        return "", f"微软登录接口返回异常（HTTP {status}），请稍后重试。"
    code = str(payload.get("error") or "")
    desc = str(payload.get("error_description") or "")
    # error_description 常带多行说明与 correlation id，取第一行并截断
    first = desc.splitlines()[0].strip() if desc else ""
    if len(first) > 240:
        first = first[:240] + "…"
    if "AADSTS700038" in desc or "AADSTS700016" in desc:
        return code, ("客户端 ID 无效或应用不存在：请核对 Azure 应用注册里的 Application (client) ID，"
                      "并确认支持的账户类型包含个人 Microsoft 账户。")
    mapping = {
        "invalid_client": "客户端 ID 无效，或该应用未开启「允许公共客户端流」（Authentication → 高级设置）。",
        "unauthorized_client": "客户端 ID 无效或未允许公共客户端流：请核对 Application (client) ID，"
                               "并在 Azure 应用注册 Authentication 中开启「允许公共客户端流」。",
        "invalid_request": first or "授权请求无效，请检查客户端 ID、租户与权限配置。",
        "AADSTS65001": "尚未同意权限：请重新点击授权并在微软页面同意「SMTP.Send」。",
    }
    for key, text in mapping.items():
        if key and (key == code or key in desc):
            return code, text
    return code, first or f"微软登录接口返回错误（HTTP {status}）。"


def _post_form(url: str, data: dict) -> tuple[int, Any]:
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT) as client:
            response = client.post(url, data=data, headers={"Accept": "application/json"})
    except httpx.HTTPError as error:
        raise OAuthError(f"无法连接微软登录服务器：{type(error).__name__}，请检查服务器网络后重试。") from None
    try:
        payload = response.json()
    except ValueError:
        payload = None
    return response.status_code, payload


def start_device_flow(account: dict) -> dict:
    """申请设备码并登记待轮询的授权会话；返回给界面展示的信息（不含 device_code）。"""
    client_id = _client_id(account)
    url = _endpoint(account, "devicecode")
    status, payload = _post_form(url, {"client_id": client_id, "scope": SCOPE})
    if status != 200 or not isinstance(payload, dict) or not payload.get("device_code"):
        code, text = _describe_http_error(payload, status)
        raise OAuthError(f"申请设备码失败：{text}")
    try:
        expires_in = int(payload.get("expires_in") or 900)
        interval = max(5, int(payload.get("interval") or 5))
    except (TypeError, ValueError):
        expires_in, interval = 900, 5
    account_id = str(account.get("id") or "")
    flow = {
        "client_id": client_id,
        "tenant": _tenant(account),
        "device_code": str(payload["device_code"]),
        "expires_at": time.time() + expires_in,
        "interval": interval,
    }
    with _FLOW_LOCK:
        _FLOWS[account_id] = flow
    verification_uri = str(payload.get("verification_uri") or "https://microsoft.com/devicelogin")
    return {
        "user_code": str(payload.get("user_code") or ""),
        "verification_uri": verification_uri,
        "expires_in": expires_in,
        "interval": interval,
        "message": f"请在浏览器打开 {verification_uri} 并输入验证码 {payload.get('user_code', '')}，完成登录并同意授权。",
    }


def poll_device_flow(account_id: str) -> dict:
    """轮询一次设备码授权结果；成功后保存 refresh_token 并返回 success。"""
    account_id = str(account_id)
    with _FLOW_LOCK:
        flow = dict(_FLOWS.get(account_id) or {})
    if not flow:
        return {"status": "error", "message": "授权会话不存在或已结束，请重新点击「授权 Outlook 账号」。"}
    if time.time() >= float(flow.get("expires_at") or 0):
        with _FLOW_LOCK:
            _FLOWS.pop(account_id, None)
        return {"status": "expired", "message": "验证码已过期，请重新点击「授权 Outlook 账号」。"}
    url = f"{AUTHORITY.rstrip('/')}/{flow['tenant']}/oauth2/v2.0/token"
    status, payload = _post_form(url, {
        "grant_type": DEVICE_GRANT,
        "client_id": flow["client_id"],
        "device_code": flow["device_code"],
    })
    if status == 200 and isinstance(payload, dict) and payload.get("access_token"):
        _store_token_response(account_id, payload)
        with _FLOW_LOCK:
            _FLOWS.pop(account_id, None)
        return {"status": "success", "message": "OAuth 授权成功，可以测试连接并发送邮件了。"}
    code = str((payload or {}).get("error") or "") if isinstance(payload, dict) else ""
    if code == "authorization_pending":
        return {"status": "pending", "message": "等待您在浏览器中完成登录并同意授权…"}
    if code == "slow_down":
        with _FLOW_LOCK:
            if account_id in _FLOWS:
                _FLOWS[account_id]["interval"] = int(flow.get("interval") or 5) + 5
        return {"status": "pending", "message": "等待您在浏览器中完成登录并同意授权…",
                "interval": int(flow.get("interval") or 5) + 5}
    with _FLOW_LOCK:
        _FLOWS.pop(account_id, None)
    if code == "authorization_declined":
        return {"status": "error", "message": "您已拒绝授权，请重新点击授权并在微软页面同意权限。"}
    if code in ("expired_token", "code_expired"):
        return {"status": "expired", "message": "验证码已过期，请重新点击「授权 Outlook 账号」。"}
    if code in ("bad_verification_code", "invalid_grant"):
        return {"status": "error", "message": "授权失败：验证码无效或已被使用，请重新点击授权。"}
    _, text = _describe_http_error(payload, status)
    return {"status": "error", "message": f"授权失败：{text}"}


def refresh(account: dict) -> str:
    """用 refresh_token 换新的 access_token；失败抛 OAuthError。"""
    account_id = str(account.get("id") or "")
    client_id = _client_id(account)
    with _TOKEN_LOCK:
        item = get_token(account_id)
        refresh_token = str((item or {}).get("refresh_token") or "")
        if not refresh_token:
            raise OAuthError("尚未完成 OAuth 授权：请先在设置中点击「授权 Outlook 账号」完成登录授权。")
        url = _endpoint(account, "token")
        status, payload = _post_form(url, {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
            "scope": SCOPE,
        })
        if status == 200 and isinstance(payload, dict) and payload.get("access_token"):
            record = _store_token_response(account_id, payload)
            return str(record["access_token"])
        code = str((payload or {}).get("error") or "") if isinstance(payload, dict) else ""
        if code in ("invalid_grant", "invalid_token", "interaction_required"):
            # refresh_token 已失效或被撤销：清掉本地令牌，提示重新授权
            data = _load_all()
            if account_id in data:
                data.pop(account_id, None)
                _save_all(data)
            raise OAuthError("OAuth 授权已失效或被撤销，请在设置中重新点击「授权 Outlook 账号」。")
        if status == 401 or code in ("invalid_client", "unauthorized_client"):
            raise OAuthError("OAuth 刷新令牌失败：客户端 ID 无效或未被授权，请检查 Azure 应用配置后重新授权。")
        _, text = _describe_http_error(payload, status)
        raise OAuthError(f"OAuth 刷新令牌失败：{text}")


def get_access_token(account: dict, *, force: bool = False) -> str:
    """取可用的 access_token；临近过期时自动 refresh。"""
    account_id = str(account.get("id") or "")
    with _TOKEN_LOCK:
        item = get_token(account_id)
        if not item or not item.get("refresh_token"):
            raise OAuthError("尚未完成 OAuth 授权：请先在设置中点击「授权 Outlook 账号」完成登录授权。")
        token = str(item.get("access_token") or "")
        expires_at = float(item.get("expires_at") or 0)
        if not force and token and expires_at > time.time() + REFRESH_MARGIN:
            return token
    return refresh(account)


def xoauth2_raw(user: str, access_token: str) -> str:
    """SASL XOAUTH2 初始响应原文：user=..^Aauth=Bearer ..^A^A。"""
    return f"user={user}\x01auth=Bearer {access_token}\x01\x01"


def xoauth2_string(user: str, access_token: str) -> str:
    """XOAUTH2 初始响应的 base64 形式（smtplib.auth 会自行编码原文，勿重复编码）。"""
    return base64.b64encode(xoauth2_raw(user, access_token).encode("utf-8")).decode("ascii")
