"""调沃尔玛：只走 call_walmart（V4 通用通道），只许下面几条路径（照 SEM 同步的 path_allowed）。

网关错误归成稳定错误码，不带任何响应正文；429 单独一类（只顺延、不算失败）。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Final

REQUESTS_PATH: Final = "/v3/reports/reportRequests"
DOWNLOAD_PATH: Final = "/v3/reports/downloadReport"
REVIEW_ACCELERATOR_PATH: Final = "/v3/growth/reviews-accelerator/items"
REQUEST_ID_RE: Final = re.compile(r"[A-Za-z0-9-]{1,128}")

# 和 call_walmart 同形：store_code, method, path, query=, body=, response_kind=
WalmartCall = Callable[..., Any]


class RateLimited(RuntimeError):  # noqa: N818 - 业务信号：429，只顺延
    """沃尔玛 429：同店同类一小时只能下一次单（实测）。"""


class RemoteFailure(RuntimeError):  # noqa: N818 - 业务信号：远端没跑成，args[0] 是稳定错误码
    """通道不可用、网关拒绝、非 2xx 等。"""


class TooLarge(RemoteFailure):  # noqa: N818 - 业务信号：报表超过通道体积上限，重试没用
    """云函数 / 通道报「…_TOO_LARGE」（ZIP 上限 3.5MB）。审核 P2-1：直接失败，不重试 12 次。"""


def path_allowed(method: str, path: str) -> bool:
    if method == "GET" and path in (REQUESTS_PATH, DOWNLOAD_PATH):
        return True
    if method == "POST" and path in (REQUESTS_PATH, REVIEW_ACCELERATOR_PATH):
        return True
    prefix = REQUESTS_PATH + "/"
    return (
        method == "GET"
        and path.startswith(prefix)
        and REQUEST_ID_RE.fullmatch(path[len(prefix) :]) is not None
    )


def call(
    walmart: WalmartCall,
    store_code: str,
    method: str,
    path: str,
    *,
    query: Mapping[str, Any] | None = None,
    body: Any = None,
    response_kind: str = "json",
    passthrough: tuple[type[BaseException], ...] = (),
) -> Any:
    """passthrough：原样抛出、不归成网关错误的异常（Celery 软超时），由调用方记成超时。"""
    if not path_allowed(method, path):
        raise RemoteFailure("WFS_REPORT_PATH_NOT_ALLOWED")
    try:
        result = walmart(
            store_code,
            method,
            path,
            query=dict(query) if query is not None else None,
            body=body,
            response_kind=response_kind,
        )
    except passthrough:
        raise
    except Exception as exc:  # 网关拒绝：str(exc) 是稳定错误码（GatewayRejected），只取码
        text = str(exc)
        if "TOO_LARGE" in text:
            raise TooLarge("WFS_REPORT_TOO_LARGE") from None
        code = text.split(":", 1)[0][:48] or type(exc).__name__
        raise RemoteFailure(f"WFS_REPORT_REMOTE_{code}") from None
    status = getattr(result, "status_code", None)
    if status == 429:
        raise RateLimited("WFS_REPORT_RATE_LIMITED")
    if not isinstance(status, int) or not 200 <= status < 300:
        raise RemoteFailure(f"WFS_REPORT_HTTP_{status}")
    return result


def production_call() -> WalmartCall:
    from app.integrations.walmart.generic_client import call_walmart

    return call_walmart


def production_store_codes() -> dict[str, str]:
    """店铺编号 → 沃尔玛店铺代码（通道的店铺映射）。"""
    from app.integrations.walmart.gateway import reviewed_store_id_map

    return reviewed_store_id_map()
