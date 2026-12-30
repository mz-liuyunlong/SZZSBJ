"""Main-server SCF Invoke adapter.

Only Invoke is allowed; the main server has no SSM permissions and never
receives Walmart credentials. Cloud authorization still executes independently.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from app.integrations.walmart.client import WriteGuard, write_options
from app.integrations.walmart.public_wire import INLINE_EVENT_MAX
from app.integrations.walmart.tencent_api import (
    MAX_PUBLIC_SCF_REQUEST_BYTES,
    TencentApiClient,
    TencentApiRejected,
    _public_wire_invocation,
)


class ScfInvokeRejected(RuntimeError):
    """Stable status without cloud response contents."""


class TencentScfInvoker:
    def __init__(
        self,
        client: TencentApiClient,
        *,
        function_name: str,
        namespace: str = "default",
        qualifier: str = "protected-shared",
        result_limit: int = 1024 * 1024,
    ) -> None:
        allowed = r"^[A-Za-z0-9_.-]{1,128}$"
        if not (
            re.fullmatch(allowed, function_name)
            and re.fullmatch(allowed, namespace)
            and qualifier == "protected-shared"
            and namespace == "default"
        ):
            raise ScfInvokeRejected("SCF_TARGET_INVALID")
        if not 1 <= result_limit <= 6 * 1024 * 1024:
            raise ScfInvokeRejected("SCF_RESULT_LIMIT_INVALID")
        self._result_limit = result_limit
        self._client = client
        self._name = function_name
        self._namespace = namespace
        self._qualifier = qualifier

    def invoke(
        self, payload: Mapping[str, Any], *, write_guard: WriteGuard | None = None
    ) -> Mapping[str, Any]:
        try:
            context = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
            request = {
                "FunctionName": self._name,
                "Namespace": self._namespace,
                "Qualifier": self._qualifier,
                "InvocationType": "RequestResponse",
                "LogType": "None",
                "ClientContext": context,
            }
            public = _public_wire_invocation(request)
            if len(context.encode()) > (INLINE_EVENT_MAX if public else 65536):
                raise ScfInvokeRejected("SCF_INPUT_TOO_LARGE")
            if (
                public
                and len(json.dumps(request, separators=(",", ":"), ensure_ascii=False).encode())
                > MAX_PUBLIC_SCF_REQUEST_BYTES
            ):
                raise ScfInvokeRejected("SCF_INPUT_TOO_LARGE")
            response = self._client.request(
                "scf",
                request,
                **write_options(payload.get("actor"), payload.get("method"), write_guard),
            )
            result = response.get("Result")
            if not isinstance(result, dict) or result.get("InvokeResult") != 0:
                raise ScfInvokeRejected("SCF_INVOKE_FAILED")
            import os

            expected = os.environ.get("SZZSBJ_WALMART_PROBE_VERSION")
            if expected and str(result.get("FunctionVersion")) != expected:
                raise ScfInvokeRejected("SCF_PROBE_VERSION_MISMATCH")
            ret = result.get("RetMsg")
            if not isinstance(ret, str) or len(ret.encode("utf-8")) > self._result_limit:
                raise ScfInvokeRejected("SCF_RESULT_INVALID")
            parsed = json.loads(ret)
            if not isinstance(parsed, dict):
                raise ScfInvokeRejected("SCF_RESULT_INVALID")
            return parsed
        except ScfInvokeRejected:
            raise
        except (TencentApiRejected, ValueError, TypeError):
            raise ScfInvokeRejected("SCF_INVOKE_UNAVAILABLE") from None
