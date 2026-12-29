"""Read migration sources from Git. Never import or execute a migration."""

import ast
import re
import subprocess

ADDITIONS = {"op.create_table", "op.add_column", "op.create_index"}
DESTRUCTIVE = {"op.drop_table", "op.drop_column"}
SQL_DESTRUCTIVE = re.compile(
    r"\s*(?:DROP\s+(?:TABLE|SCHEMA)|TRUNCATE|DELETE\s+FROM|UPDATE\s+\S+\s+SET|"
    r"ALTER\s+TABLE\s+(?:ONLY\s+)?\S+\s+(?:DROP\s+COLUMN|"
    r"ALTER\s+(?:COLUMN\s+)?\S+\s+(?:SET\s+DATA\s+)?TYPE))\b",
    re.IGNORECASE,
)


def upgrade_calls(module):
    # Follow local column factories without evaluating application code.
    functions = {n.name: n for n in module.body if isinstance(n, ast.FunctionDef)}
    pending = [functions["upgrade"]]
    seen = set()
    while pending:
        func = pending.pop()
        if func in seen:
            continue
        seen.add(func)
        for node in ast.walk(func):
            if not isinstance(node, ast.Call):
                continue
            name = ast.unparse(node.func)
            if name in functions and not functions[name].decorator_list:
                pending.append(functions[name])
            else:
                yield name, node


def upgrade_risk(source):
    try:
        module = ast.parse(source)
    except SyntaxError:
        return "review"
    upgrades = [
        n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"
    ]
    if len(upgrades) != 1 or upgrades[0].decorator_list:
        return "review"
    # Skip downgrade. Only allow known additive operations and their constructors.
    types = {
        item.asname or item.name
        for n in module.body
        if isinstance(n, ast.ImportFrom)
        and n.module == "sqlalchemy.dialects.postgresql"
        for item in n.names
        if item.name in {"JSONB", "UUID", "ARRAY", "JSON"}
    }
    destructive = unclear = False
    for name, call in upgrade_calls(module):
        if name in DESTRUCTIVE or (
            name == "op.alter_column" and any(k.arg == "type_" for k in call.keywords)
        ):
            destructive = True
            continue
        if (
            name in types
            or name in ADDITIONS
            or name
            in {
                "sa.JSON().with_variant",
                "op.get_context",
                "op.get_context().autocommit_block",
            }
        ):
            continue
        if re.fullmatch(
            r"(?:sa|sqlalchemy)(?:\.\w+)*\.(?:[A-Z]\w*|text|true|false|now)", name
        ):
            continue
        if name.endswith(".execute") and call.args:
            expr = call.args[0]
            if (
                isinstance(expr, ast.Call)
                and ast.unparse(expr.func) in ("sa.text", "text")
                and expr.args
            ):
                expr = expr.args[0]
            if (
                isinstance(expr, ast.Constant)
                and isinstance(expr.value, str)
                and SQL_DESTRUCTIVE.match(expr.value)
            ):
                destructive = True
                continue
        unclear = True
    if unclear:
        return "mixed" if destructive else "review"
    return "destructive" if destructive else "additive"


def backup_scope(base, target, paths, data_change):
    reasons = []
    unclear = []
    if data_change == "destructive":
        reasons.append("declared destructive data change")
    if data_change == "review":
        unclear.append("unclassified data change")
    if paths:
        # Deleted or rewritten revisions cannot be inferred from the target upgrade.
        added = (
            subprocess.check_output(
                [
                    "git",
                    "diff",
                    "--no-renames",
                    "--diff-filter=A",
                    "--name-only",
                    "-z",
                    base,
                    target,
                    "--",
                    "backend/alembic/versions/",
                ]
            )
            .decode()
            .split("\0")
        )
        for path in paths:
            if path not in added or not path.endswith(".py"):
                unclear.append(path)
                continue
            source = subprocess.check_output(["git", "show", f"{target}:{path}"])
            risk = upgrade_risk(source)
            if risk in ("destructive", "mixed"):
                reasons.append(path)
            if risk in ("review", "mixed"):
                unclear.append(path)
    return {
        "extra_db_backup": "required" if reasons else "review" if unclear else "skip",
        "destructive_changes": reasons,
        "backup_review": unclear,
    }
