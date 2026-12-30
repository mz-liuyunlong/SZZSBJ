"""Main-server SCF Invoke adapter.

Only Invoke is allowed; the main server has no SSM permissions and never
receives Walmart credentials. Cloud authorization still executes independently.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any

from app.integrations.walmart.client import WriteGuard, write_options
from app.integrations.walmart.public_wire import INLINE_EVENT_MAX
from app.integrations.walmart.tencent_api import (
    MAX_PUBLIC_SCF_REQUEST_BYTES,
    TencentApiClient,
    TencentApiRejected,
    _public_wire_invocation,
)

probe_identity: ContextVar[tuple[str, str] | None] = ContextVar("seller_identity", default=None)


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
            import os

            from app.integrations.walmart import file_stage

            expected = os.environ.get("SZZSBJ_WALMART_PROBE_VERSION")
            if expected:
                probe_identity.set(None)
                rid = payload.get("auth", {}).get("request_id")
                store = payload.get("store_code")
                if (
                    not isinstance(rid, str)
                    or not isinstance(store, str)
                    or payload.get("actor") != {"kind": "system", "uid": "enrollment"}
                    or payload.get("method") != "GET"
                    or payload.get("contract", {}).get("key") != "wfs_inventory"
                ):
                    raise ScfInvokeRejected("SCF_PROBE_INVALID")
                file_stage.probe_upload(store, rid, executor=False)
            response = self._client.request(
                "scf",
                request,
                **write_options(payload.get("actor"), payload.get("method"), write_guard),
            )
            result = response.get("Result")
            if not isinstance(result, dict) or result.get("InvokeResult") != 0:
                raise ScfInvokeRejected("SCF_INVOKE_FAILED")
            ret = result.get("RetMsg")
            if not isinstance(ret, str) or len(ret.encode("utf-8")) > self._result_limit:
                raise ScfInvokeRejected("SCF_RESULT_INVALID")
            parsed = json.loads(ret)
            if not isinstance(parsed, dict):
                raise ScfInvokeRejected("SCF_RESULT_INVALID")
            if expected and parsed.get("executor_version") != expected:
                raise ScfInvokeRejected("SCF_PROBE_VERSION_MISMATCH")
            if expected:
                pin = os.environ.get("SZZSBJ_WALMART_PROBE_CLIENT_SHA256", "")
                if (
                    not re.fullmatch("[a-f0-9]{64}", pin)
                    or parsed.get("seller_client_sha256") != pin
                    or not rid
                    or parsed.get("probe_id") != rid
                    or parsed.get("success") is not True
                    or parsed.get("api_key") != "wfs_inventory"
                    or parsed.get("store_code") != payload.get("store_code")
                ):
                    raise ScfInvokeRejected("SCF_PROBE_IDENTITY_MISMATCH")
                if file_stage.read_response(store, rid, parsed.get("stage_proof")) != [
                    store,
                    rid,
                    "write",
                ]:
                    raise ScfInvokeRejected("SCF_PROBE_CAPABILITY_MISMATCH")
                probe_identity.set((parsed["store_code"], pin))
            return parsed
        except ScfInvokeRejected:
            raise
        except (TencentApiRejected, ValueError, TypeError):
            raise ScfInvokeRejected("SCF_INVOKE_UNAVAILABLE") from None
