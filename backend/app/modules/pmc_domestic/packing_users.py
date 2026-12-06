"""Show people by name, not by account id (Rocky 2026-11-05: 标记具体用户，显示姓名).

Actors are stored as the principal's ``user_id`` (``app_users.id`` as text). Ids that are not
app users (``fixture``, ``migration:…``, preview principals) are shown as they are, except the
migration actor, which reads 「系统初始」.
"""

from collections.abc import Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session


def user_names(session: Session, ids: Iterable[str | None]) -> dict[str, str]:
    wanted = sorted({i for i in ids if i})
    names = {i: ("系统初始" if i.startswith("migration:") else i) for i in wanted}
    numeric = [i for i in wanted if i.isdigit()]
    if numeric:
        rows = session.execute(
            text(
                "select id::text as id, coalesce(nullif(trim(display_name), ''), username) as name"
                " from app_users where id::text = any(:ids)"
            ),
            {"ids": numeric},
        )
        for row in rows:
            names[row.id] = row.name
    return names
