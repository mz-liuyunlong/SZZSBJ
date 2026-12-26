import ast
from pathlib import Path

from app.modules.base_data_linkage.release_policy import ACTUAL_WFS_SALES_DATE_RELEASED

ROOT = Path(__file__).resolve().parents[3] / "app/modules/integration_sync"


def test_actual_wfs_release_remains_closed():
    assert ACTUAL_WFS_SALES_DATE_RELEASED is False
    tree = ast.parse((ROOT / "data_pages_business_rules_v2.py").read_text())
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"load_actual_sales_costs", "compose_wfs_cost"}
    ]
    assert {node.func.id for node in calls} == {"load_actual_sales_costs", "compose_wfs_cost"}
    for call in calls:
        child = call
        while child in parents:
            parent = parents[child]
            if (
                isinstance(parent, ast.If)
                and isinstance(parent.test, ast.Name)
                and parent.test.id == "ACTUAL_WFS_SALES_DATE_RELEASED"
                and child in parent.body
            ):
                break
            child = parent
        else:
            raise AssertionError("Experimental actual-WFS path is not isolated")


def test_all_known_runner_entrypoints_acquire_common_lock():
    targets = {
        "data_pages_business_rules.py": ("_refresh_daily_sales_mart", "_refresh_order_profit_mart"),
        "data_pages_real_sync.py": ("_refresh_daily_sales_mart", "_refresh_order_profit_mart"),
        "data_pages_business_rules_v2.py": (
            "_refresh_daily_sales_mart",
            "_refresh_order_profit_mart",
        ),
        "data_pages_business_rules_v3.py": ("_refresh_daily_sales_mart",),
        "data_pages_sem_publish.py": ("publish_sem_only",),
    }
    for file, methods in targets.items():
        tree = ast.parse((ROOT / file).read_text())
        for name in methods:
            nodes = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name]
            assert len(nodes) == 1
            node = nodes[0]
            idx = int(ast.get_docstring(node) is not None)
            assert isinstance(node.body[idx], ast.ImportFrom)
            expr = node.body[idx + 1]
            assert isinstance(expr, ast.Expr) and isinstance(expr.value, ast.Call)
            assert isinstance(expr.value.func, ast.Name) and expr.value.func.id == "lock_sem_mart"
