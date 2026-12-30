"""CI fence for the Marketplace boundary. No application imports or credentials."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SDK = Path("backend/app/integrations/walmart")
RETIRED = re.compile(
    r"WalmartReadAPI|WalmartWriteAPI|WalmartReadCollector|proxy_by_store|protected-shared-coexist|generic_(?:client|executor|protocol|transport)|"
    r"scf_write_factory|direct_readonly_transport|make_walmart_(?:read|write)_api|"
    r"FINANCE_WALMART_GATEWAY_(?:SEM|RECON|WFS)|WALMART_SCF_FUNCTION_BY_STORE|"
    r"walmart_gateway_routes|finance_walmart\.routing|walmart_scf\.service"
)
BOUNDARY = {
    "_approved_event": {"scf_bridge"},
    "WalmartCloudExecutor": {"scf_runtime", "cloud_executor"},
    "WalmartClient": {"server_probe", "routed_scf", "pagination", "client", "gateway"},
    "RoutedScfGateway": {"routed_scf"},
    "RefreshingScfApi": {"scf_read_factory", "gateway"},
    "create_scoped_client": {"gateway", "routed_scf"},
    "TencentScfInvoker": {"routed_scf", "tencent_scf"},
    "ProtectedScfBridge": {"scf_bridge", "routed_scf"},
    "WalmartHttpsTransport": {"scf_runtime", "https_transport"},
    "TencentSsmResolver": {"scf_runtime", "tencent_ssm"},
    "marketplace.walmartapis.com": {
        "https_transport",
        "public_wire",
        "reports_catalog",
    },
}


def check(path, source):
    if RETIRED.search(str(path)) or RETIRED.search(source):
        return "retired route"
    if path in {
        Path("backend/scripts/test_walmart_foundation_redis.py"),
        Path("backend/scripts/test_walmart_scf_direct_bundle.py"),
    }:
        return None
    for name, owners in BOUNDARY.items():
        if name in source and (path.parent != SDK or path.stem not in owners):
            return "outside V3 boundary: " + name
    if (
        "TencentApiClient" in source
        and not (
            path.parent == SDK
            and path.stem
            in {
                "scf_read_factory",
                "routed_scf",
                "scf_runtime",
                "tencent_api",
                "tencent_scf",
                "tencent_ssm",
            }
        )
        and path != Path("backend/scripts/run_walmart_enrollment.py")
    ):
        return "raw Tencent client outside gateway"
    return code_check(path, ast.parse(source))


# Only these dependencies may cross the SDK boundary. Match module paths
# before aliasing so renamed imports and re-exports cannot expose invokers.
PRIVATE = {
    "client",
    "scf_bridge",
    "tencent_api",
    "tencent_scf",
    "tencent_ssm",
    "https_transport",
    "scf_runtime",
    "cloud_executor",
    "routed_scf",
    "scf_read_factory",
    "tenc_sts_identity",
    "contract_signing",
}
SAFE_IMPORTS = {
    "contract_signing": {"READ_SEMANTIC_NON_GET_KEYS", "ContractVerifier"},
    "client": {"WriteLeaseLost", "WalmartResult"},
    "scf_bridge": {"OwnerApproval", "_contains_secret_key"},
}
HTTP = {
    "requests",
    "httpx",
    "urllib.request",
    "http.client",
    "aiohttp",
    "socket",
    "urllib3",
    "pycurl",
}
OWNER = Path("backend/scripts/run_walmart_enrollment.py")
PERSISTENCE = Path("backend/app/modules/walmart_scf/persistence.py")
WIRE = {SDK / "tencent_scf.py", SDK / "scf_read_factory.py"}


def literal(node, names):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = literal(node.left, names), literal(node.right, names)
        if a is not None and b is not None and len(a) + len(b) <= 4096:
            return a + b
    if isinstance(node, ast.JoinedStr):
        return "".join(
            literal(part.value if isinstance(part, ast.FormattedValue) else part, names)
            or "?"
            for part in node.values
        )
    return None


def symbol(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def code_check(path, tree):
    internal = path.parent == SDK
    business = "walmart" in str(path).lower() or any(
        x in path.parts for x in ("sem_ads", "wfs_fees", "pmc_wfs")
    )
    names = {}
    calls = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for item in node.names:
                module = (
                    (node.module or "")
                    if isinstance(node, ast.ImportFrom)
                    else item.name
                )
                full = (
                    module + "." + item.name
                    if isinstance(node, ast.ImportFrom)
                    else module
                )
                if (
                    business
                    and path
                    not in {
                        SDK / "tencent_api.py",
                        SDK / "https_transport.py",
                        SDK / "tenc_sts_identity.py",
                        Path(
                            "backend/app/modules/integration_sync/handlers/lingxing_walmart_bill_sync.py"
                        ),
                    }
                    and any(full == m or full.startswith(m + ".") for m in HTTP)
                ):
                    return "raw network dependency"
                parts = full.split(".")
                if not internal and (
                    ".integrations.walmart." in "." + full + "."
                    or (
                        isinstance(node, ast.ImportFrom)
                        and node.level
                        and "walmart" in parts
                    )
                ):
                    tail = parts[parts.index("walmart") + 1 :]
                    if not tail or tail[0] == "*":
                        return "opaque SDK import"
                    if tail[0] in PRIVATE:
                        if path == OWNER and tail in (
                            ["tencent_api", "TencentApiClient"],
                            ["tenc_sts_identity", "CachedScfAssumeRoleIdentity"],
                        ):
                            continue
                        if (
                            len(tail) != 2
                            or not isinstance(node, ast.ImportFrom)
                            or tail[1] not in SAFE_IMPORTS.get(tail[0], set())
                        ):
                            return "private SDK import: " + full
                if item.name == "*" and "walmart" in parts:
                    return "wildcard SDK import"
                if item.asname:
                    calls[item.asname] = item.name
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            for dest in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(dest, ast.Name):
                    names[dest.id] = literal(node.value, names)
                    key = symbol(node.value)
                    calls[dest.id] = calls.get(key, key)
        if isinstance(node, ast.Call):
            name = symbol(node.func)
            name = calls.get(name, name)
            if name == "request" and path not in WIRE:
                args = list(node.args[:1]) + [
                    x.value for x in node.keywords if x.arg == "service"
                ]
                if any(literal(a, names) == "scf" for a in args):
                    return "direct invoke"
            if name == "WalmartClient" and path not in {
                SDK / "server_probe.py",
                SDK / "routed_scf.py",
            }:
                return "client outside gateway"
            if name == "WalmartGateway" or (
                name == "from_env"
                and isinstance(node.func, ast.Attribute)
                and calls.get(symbol(node.func.value), symbol(node.func.value))
                == "WalmartGateway"
                and path != PERSISTENCE
            ):
                return "gateway outside persistence"
            if name in ("__import__", "import_module", "getattr"):
                for value in node.args[:2]:
                    text = literal(value, names) or ""
                    if "integrations.walmart" in text or text in (
                        PRIVATE - {"client"}
                    ) | {
                        "TencentApiClient",
                        "WalmartClient",
                        "TencentScfInvoker",
                        "ProtectedScfBridge",
                        "_approved_event",
                    }:
                        return "dynamic SDK access"
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)):
            value = literal(node, names)
            if not value:
                continue
            if RETIRED.search(value):
                return "retired symbol"
            if internal and re.fullmatch(r"(HK|CN)[0-9]{4}", value):
                return "fixed store in SDK"
            if "marketplace.walmartapis.com" in value.lower() and path not in {
                SDK / "https_transport.py",
                SDK / "public_wire.py",
                SDK / "reports_catalog.py",
            }:
                return "raw Marketplace URL"
            if (
                "scf.tencentcloudapi.com" in value.lower()
                and path != SDK / "tencent_api.py"
            ):
                return "raw SCF URL"
    return None


FIXED_ROLLOUT = re.compile(
    r"\bSTORES\s*(?:==?|:|：)\s*\d+\b|(?:八|8)\s*(?:个|家)?\s*店(?:铺)?(?:发布|规则|策略|手册|差异|代码|步骤|授权)"
    r"|(?:拒绝|排除|禁止|跳过|不允许)[^。\n]{0,40}CN2502|CN2502[^。\n]{0,15}(?:禁用|不得接入|禁止接入)"
    r"|24\s*(?:项回读|次结果|项外部请求)",
    re.I,
)


def main():
    for example in ("STORES=8", "八店发布器", "拒绝重复、缺店和 CN2502", "24 项回读"):
        if not FIXED_ROLLOUT.search(example):
            raise SystemExit("deployment documentation guard failed")
    for sample in [
        "import generic_client",
        "api.request('scf', data)",
        "store='HK9999'",
        "ProtectedScfBridge()",
        "mode='protected-shared-coexist'",
    ]:
        if not check(SDK / "future.py", sample):
            raise SystemExit("guard self-test failed")
    for sample in [
        "from app.integrations.walmart.client import WalmartClient as Api",
        "from app.integrations.walmart.gateway import WalmartClient as Bare; Bare()",
        "import app.integrations.walmart.scf_read_factory as f; f.RefreshingScfApi()",
        "from app.integrations.walmart import tencent_api as tc",
        "from app.integrations.walmart.scf_bridge import _approved_event as authorization",
        "import app.integrations.walmart.routed_scf as custom",
        "from app.integrations.walmart import scf_runtime as runtime",
        "from app.integrations.walmart.gateway import WalmartGateway as G; G.from_env()",
        "name='s'+'cf'; invoke = obj.request; invoke(service=name,payload={})",
        "import importlib as il; il.import_module('app.integrations.'+'walmart.tencent_api')",
        "endpoint='marketplace.'; url=f'https://{endpoint}walmartapis.com/v3'",
        "import httpx as adapter",
        "from app.integrations.walmart.client import *",
    ]:
        if not check(Path("backend/app/modules/walmart_future/runner.py"), sample):
            raise SystemExit("guard missed " + sample)
    errors = []
    for folder in ("backend/app", "backend/scripts", "scripts", "infra/deploy"):
        for p in (ROOT / folder).rglob("*.py"):
            rel = p.relative_to(ROOT)
            if rel == Path("scripts/check_walmart_v3.py"):
                continue
            if reason := check(rel, p.read_text()):
                errors.append(f"{rel}: {reason}")
    for folder in ("docs", "PRPs", "infra/deploy", str(SDK)):
        for p in (ROOT / folder).rglob("*.md"):
            rel = p.relative_to(ROOT)
            if (
                rel.is_relative_to("infra/deploy")
                or p.name == "DEPLOYMENT_RULES.md"
                or p.name.startswith("walmart-v3-")
            ) and FIXED_ROLLOUT.search(p.read_text()):
                errors.append(f"{rel}: fixed enrollment instructions")
            if RETIRED.search(p.read_text()) or re.search(
                r"call_walmart\(|WALMART_PRIVATE_PROXIES", p.read_text()
            ):
                errors.append(f"{p.relative_to(ROOT)}: retired documentation")
    if errors:
        raise SystemExit("\n".join(errors))
    print("Walmart V3 boundary PASS")


if __name__ == "__main__":
    main()
