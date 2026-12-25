"""Owner-approved supplemental import, scoped to a single archived roster."""

from collections import Counter
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.modules.iam.phase1_plan import digest, require


class Supplement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    original_file: UUID
    original_sha: str = Field(pattern=r"^[0-9a-f]{64}$")
    import_id: UUID
    handler: int = Field(gt=0, strict=True)
    lines: list[str] = Field(min_length=11, max_length=11)


def attribution(s, proof, lines, prior):
    """Only the reviewed original uploader can be bound. Never parse service labels."""
    owner = str(proof.handler)
    original = s.execute(
        text("""
        select i.uploader from raw_finance_cashflow_files f
        join landing_finance_cashflow_imports i using(import_id)
        join app_users u on u.id::text=i.uploader
        where f.file_id=:file and f.sha256=:sha and f.provider='pingpong'
          and i.voided_at is null and i.status='parsed' and f.status='parsed'
          and i.import_id<>:supp and u.is_active=1 and u.is_super_admin=1
    """),
        dict(file=proof.original_file, sha=proof.original_sha, supp=proof.import_id),
    ).scalar_one_or_none()
    require(
        original == owner and {e.actor for e in prior.values()} == {owner}, "wrong-original-actor"
    )
    batch = s.execute(
        text("""
        select i.uploader,i.request_id,f.file_id,f.sha256 from landing_finance_cashflow_imports i
        join raw_finance_cashflow_files f using(import_id)
        where i.import_id=:batch and i.voided_at is null and i.status='parsed'
          and f.provider='pingpong' and f.status='parsed'
    """),
        dict(batch=proof.import_id),
    ).all()
    require(
        len(batch) == 1 and batch[0].uploader and not batch[0].uploader.isdecimal(),
        "wrong-supplement",
    )
    row = batch[0]
    roster = set(proof.lines)
    actual = set(
        s.scalars(
            text("""
        select line_uid from std_finance_cashflow_line_occurrences where import_id=:batch
        union select line_uid from std_finance_cashflow_lines
          where first_import_id=:batch or last_import_id=:batch
    """),
            dict(batch=proof.import_id),
        )
    )
    require(len(roster) == 11 and roster == actual and roster <= lines.keys(), "supplement-roster")
    split = Counter()
    members = {}
    for key in sorted(roster):
        line, st = lines[key]
        require(
            (not st or st.stage == "todo")
            and line.first_import_id == line.last_import_id == proof.import_id
            and line.first_raw_file_id == line.last_raw_file_id == row.file_id,
            "supplement-line-drift",
        )
        split[line.account_key, line.currency_code] += 1
        members[digest(key)] = digest(
            [key, proof.import_id, row.uploader, row.request_id, row.file_id, row.sha256]
        )
    require(
        sorted(split.values()) == [2, 9] and len({k for k, _ in split}) == 2, "supplement-split"
    )
    return {"handler": owner, "members": members, "archive": digest(proof.model_dump(mode="json"))}


def resolve(s, line, batches, preview=None):
    """Resolve only a signed-off batch member. A compensation invalidates all 11."""
    if preview is None:
        receipts = s.scalars(
            text("""
            select a.after_json->'supplement' from iam_audit_events a
            where a.target_type='journal511_correction'
              and a.event_type='journal511.review1_correction'
              and a.after_json->'supplement'->'members'->>:key is not null
              and not exists(select 1 from iam_audit_events b
                where b.target_type=a.target_type and b.target_key=a.target_key
                  and b.event_type='journal511.review1_correction_revert')
        """),
            {"key": digest(line.line_uid)},
        ).all()
        if len(receipts) != 1:
            return None
        preview = receipts[0]
    if len(batches) != 1 or len(preview["members"]) != 11:
        return None
    batch = batches[0]
    if batch.import_id != line.first_import_id or line.first_raw_file_id != line.last_raw_file_id:
        return None
    item = s.execute(
        text("""
        select i.request_id,f.sha256 from landing_finance_cashflow_imports i
        join raw_finance_cashflow_files f using(import_id)
        where i.import_id=:batch and f.file_id=:file and i.voided_at is null
        and i.status='parsed' and f.status='parsed' and f.provider='pingpong'
    """),
        dict(batch=batch.import_id, file=line.first_raw_file_id),
    ).one_or_none()
    if item is None:
        return None
    key = line.line_uid
    token = digest(
        [key, batch.import_id, batch.uploader, item.request_id, line.first_raw_file_id, item.sha256]
    )
    return preview["handler"] if preview["members"].get(digest(key)) == token else None
