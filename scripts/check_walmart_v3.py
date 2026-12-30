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
    "WalmartCloudExecutor": {"scf_runtime", "cloud_executor"},
    "WalmartClient(": {"server_probe", "routed_scf"},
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
    if path.parent == SDK or "walmart" in str(path) or ".request(" in source:
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    node.func.attr == "request"
                    and node.args
                    and getattr(node.args[0], "value", None) == "scf"
                    and path
                    not in {SDK / "scf_read_factory.py", SDK / "tencent_scf.py"}
                ):
                    return "direct invoke"
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if re.fullmatch(r"(HK|CN)[0-9]{4}", node.value) and path.parent == SDK:
                    return "fixed store in SDK"
    return None


def main():
    for sample in [
        "import generic_client",
        "api.request('scf', data)",
        "store='HK9999'",
        "ProtectedScfBridge()",
        "mode='protected-shared-coexist'",
    ]:
        if not check(SDK / "future.py", sample):
            raise SystemExit("guard self-test failed")
    errors = []
    for folder in ("backend/app", "backend/scripts"):
        for p in (ROOT / folder).rglob("*.py"):
            rel = p.relative_to(ROOT)
            if reason := check(rel, p.read_text()):
                errors.append(f"{rel}: {reason}")
    for folder in ("docs", "PRPs", str(SDK)):
        for p in (ROOT / folder).rglob("*.md"):
            if RETIRED.search(p.read_text()) or re.search(
                r"call_walmart\(|WALMART_PRIVATE_PROXIES", p.read_text()
            ):
                errors.append(f"{p.relative_to(ROOT)}: retired documentation")
    if errors:
        raise SystemExit("\n".join(errors))
    print("Walmart V3 boundary PASS")


if __name__ == "__main__":
    main()
