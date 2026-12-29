"""财务 WFS 五项 V3 操作。保留历史错误码分类和不确定结果保护。"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Final

REPORT_OPERATIONS: Final = frozenset(
    {
        "report_requests_list",
        "report_request_create",
        "report_request_status_get",
        "report_download",
        "review_accelerator_items",
    }
)
# Compatibility for existing report error classifications only.
NOT_READY_CODES: Final = frozenset(
    {
        "WFS_STORE_SERVER_NOT_ROUTED",
        "WFS_STORE_SERVER_SSH_FAILED",
        "WFS_STORE_EXECUTOR_MISMATCH",
        "WFS_STORE_TOKEN_UNAVAILABLE",
        "WFS_STORE_SERVER_V3_REQUIRED",
        "WFS_STORE_HOSTS_INVALID",
    }
)
NOT_SENT_CODES: Final = frozenset(
    {
        "WFS_STORE_SERVER_OPERATION_DENIED",
        "WFS_EXEC_TOKEN_INVALID",
        "WFS_EXEC_REQUEST_INVALID",
        "WFS_EXEC_CROSS_STORE_DENIED",
        "WFS_EXEC_OPERATION_DENIED",
        "WFS_EXEC_QUERY_DENIED",
        "WFS_EXEC_BODY_DENIED",
        "WFS_EXEC_STORE_INVALID",
        "WFS_EXEC_INPUT_TOO_LARGE",
    }
)

REQUEST_ID_RE: Final = re.compile(r"[A-Za-z0-9-]{1,128}")
_CODE: Final = re.compile(r"[A-Z0-9_]{4,64}")

# walmart(store_code, operation_key, params=..., body=...)
#   -> 有 status_code / data / zip_bytes 的结果
WalmartCall = Callable[..., Any]

# 请求已交出、没有可信答复
UNKNOWN_CODES: Final = frozenset(
    {
        "WFS_STORE_SERVER_NO_REPLY",
        "WFS_STORE_SERVER_RESULT_UNKNOWN",
        "WFS_EXEC_TRANSPORT_FAILURE",
        "WALMART_GATEWAY_UNAVAILABLE",
    }
)


class RateLimited(RuntimeError):  # noqa: N818 - 业务信号：429，只顺延
    """沃尔玛 429：同店同类一小时只能下一次单（实测）。"""


class RemoteFailure(RuntimeError):  # noqa: N818 - 业务信号：远端没跑成，args[0] 是稳定错误码
    """网关拒绝、非 2xx、脚本拒绝等。"""


class SellerNotEnrolled(RemoteFailure):  # noqa: N818
    """仅由整次采集的第一请求处理，其余请求保留普通 400 路径。"""


_NOT_ENROLLED = re.compile(
    r"(?:the )?seller (?:(?:is|has) )?(?:currently )?not (?:currently )?enrolled in "
    r"(?:the |this )?(?:(?:reviews? accelerator|rap) )?program"
    r"(?:[.,!]?\s+please (?:enroll|join)\b[^.!?]*)?[.!]?",
    re.IGNORECASE,
)


def _seller_not_enrolled(error: Any) -> bool:
    # 未确认稳定的平台码。要求唯一明确的卖家级错误，不按关键词组合猜测。
    errors = error.get("errors") if isinstance(error, Mapping) else None
    if not isinstance(errors, list) or len(errors) != 1:
        return False
    entry = errors[0]
    if not isinstance(entry, Mapping):
        return False
    description = entry.get("description")
    return (
        entry.get("category") == "Authorization"
        and entry.get("severity") == "ERROR"
        and isinstance(description, str)
        and _NOT_ENROLLED.fullmatch(" ".join(description.split())) is not None
    )


class TooLarge(RemoteFailure):  # noqa: N818 - 业务信号：报表超过体积上限，重试没用
    """执行端报 ``WFS_EXEC_DOWNLOAD_TOO_LARGE``（ZIP 上限 3.5MB）。

    审核 P2-1：直接失败，不重试。
    """


class OutcomeUnknown(RemoteFailure):  # noqa: N818 - 业务信号：请求可能已发出
    """请求已交给执行端，没拿到可信答复。"""


class NotSent(RemoteFailure):  # noqa: N818 - 业务信号：一定没发出，但不是线路问题
    """操作不允许、执行端脚本联网前拒绝（``sent=false``）：一定没发出。

    计一次失败（多半是代码和脚本版本不一致）。
    """


class NotReady(RuntimeError):  # noqa: N818 - 业务信号：线路没就绪，一定没发出
    """线路没就绪：任务留在原状态、不计入失败次数。"""


def report_code(code: str) -> str:
    """公共层的码翻成财务的码（只换前缀，不带任何响应内容）。"""
    for old, new in (
        ("WFS_STORE_SERVER_", "WFS_REPORT_ROUTE_"),
        ("WFS_STORE_", "WFS_REPORT_ROUTE_"),
        ("WFS_EXEC_", "WFS_REPORT_EXEC_"),
        ("WALMART_", "WFS_REPORT_REMOTE_"),
    ):
        if code.startswith(old):
            return (new + code[len(old) :])[:64]
    return ("WFS_REPORT_REMOTE_" + code)[:64]


def call(
    walmart: WalmartCall,
    store_code: str,
    operation_key: str,
    *,
    params: Mapping[str, Any] | None = None,
    body: Any = None,
    submission_ref: str | None = None,
    passthrough: tuple[type[BaseException], ...] = (),
) -> Any:
    """passthrough：原样抛出、不归类的异常（Celery 软超时），由调用方记成超时。"""
    if operation_key not in REPORT_OPERATIONS:
        raise RemoteFailure("WFS_REPORT_OPERATION_NOT_ALLOWED")
    try:
        result = walmart(
            store_code,
            operation_key,
            params=dict(params) if params is not None else None,
            body=body,
            **({"submission_ref": submission_ref} if submission_ref else {}),
        )
    except passthrough:
        raise
    except Exception as exc:  # 网关 / 线路：只取稳定码（GatewayError.code）
        code = getattr(exc, "code", None) or str(exc)
        code = code if isinstance(code, str) and _CODE.fullmatch(code) else type(exc).__name__
        # 先认「一定没发出」（含脚本联网前拒绝的 WFS_EXEC_INPUT_TOO_LARGE），再认体积超限
        if code in {
            "WALMART_GATEWAY_CONFIG_INVALID",
            "WALMART_FINANCE_ROUTE_INVALID",
            "WALMART_PERMISSION_DENIED",
            "WALMART_STORE_NOT_AUTHORIZED",
            "WALMART_SHARED_APPROVAL_REQUIRED",
            "WALMART_APPROVAL_CONFIG_INVALID",
        }:
            raise NotReady(report_code(code)) from None
        if code in NOT_READY_CODES:
            raise NotReady(report_code(code)) from None
        if code in NOT_SENT_CODES:
            raise NotSent(report_code(code)) from None
        if code.endswith("_TOO_LARGE"):
            raise TooLarge("WFS_REPORT_TOO_LARGE") from None
        if code in UNKNOWN_CODES:
            raise OutcomeUnknown(report_code(code)) from None
        raise RemoteFailure(report_code(code)) from None
    status = getattr(result, "status_code", None)
    if (
        status == 400
        and operation_key == "review_accelerator_items"
        and params == {"scrollId": "*"}
        and _seller_not_enrolled(getattr(result, "provider_error", None))
    ):
        raise SellerNotEnrolled("WFS_REPORT_HTTP_400")
    if status == 429:
        raise RateLimited("WFS_REPORT_RATE_LIMITED")
    if not isinstance(status, int) or not 200 <= status < 300:
        raise RemoteFailure(f"WFS_REPORT_HTTP_{status}")
    return result
