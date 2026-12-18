"""WFS 费用报表自动拉取 v2（WF-1）：任务表、文件表、评价加速器快照表各加几列。

方案：features/finance/context/prp-wfs-fee-report-sync-draft-20261212.md（本地草稿，不入库）。
通道改走 call_walmart（V4 通用通道）；0091 的任务表沿用。

- ops_walmart_wfs_report_jobs：
  - report_type 白名单加 REVIEW_ACCELERATOR（评价加速器每周快照，单独开关、默认关）；
  - walmart_status：沃尔玛那边最近一次看到的请求状态（RECEIVED / INPROGRESS / READY / ERROR）；
  - warnings：解析警告等（只存文字，不存金额），给页面和观察用；
  - dispatch_token / dispatched_at：防重复投递。处理器投一步时写新 token 并把 next_action_at
    推到「现在 + 这一步的时间上限 + 余量」；Celery 任务先 FOR UPDATE 锁行、核对 token，
    对不上直接退出，不调沃尔玛（同一步投两次只下一次单）。
- raw_walmart_wfs_fee_files：storage_path 改可空，加 archive_skipped / archive_skip_reason：
  自动拉取的文件在「没有新行」时可以不另存原件，用明确的标记列表示，不靠空值猜。
- ods_walmart_review_accelerator_snapshots：加 date_range（7DAYS / 30DAYS）：沃尔玛的
  reviewsCollected 按窗口给，结算利润分摊要知道这个数是一周还是一个月。

降级：有评价加速器任务行、有跳过存档的文件行、或快照行写了 date_range，就拒绝——删了会丢记录
或让旧代码把空的 storage_path 当成文件读。只删本迁移加的东西，白名单改回两类。

Revision ID: 20261212_0119_wfs_fee_report_sync
Revises: 20261211_0118_order_review_cost_cell_entry
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261212_0119_wfs_fee_report_sync"
down_revision: str | Sequence[str] | None = "20261211_0118_order_review_cost_cell_entry"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JOBS = "ops_walmart_wfs_report_jobs"
FILES = "raw_walmart_wfs_fee_files"
SNAPSHOTS = "ods_walmart_review_accelerator_snapshots"
TYPE_CHECK = "report_type_whitelist"
OLD_TYPES = "report_type IN ('SETTLEMENT','WFS_STORAGE_FEE')"
NEW_TYPES = "report_type IN ('SETTLEMENT','WFS_STORAGE_FEE','REVIEW_ACCELERATOR')"
SKIP_CHECK = "archive_skip_matches_path"
# 跳过存档 ⇔ 没有存档路径；没跳过就必须有路径（防止「空路径」被当成文件读）
SKIP_RULE = "archive_skipped = (storage_path IS NULL)"


def upgrade() -> None:
    op.drop_constraint(TYPE_CHECK, JOBS, type_="check")
    op.create_check_constraint(TYPE_CHECK, JOBS, NEW_TYPES)
    op.add_column(JOBS, sa.Column("walmart_status", sa.String(32), nullable=True))
    op.add_column(
        JOBS,
        sa.Column(
            "warnings",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(JOBS, sa.Column("dispatch_token", sa.Uuid(), nullable=True))
    op.add_column(JOBS, sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True))

    op.alter_column(FILES, "storage_path", existing_type=sa.Text(), nullable=True)
    op.add_column(
        FILES,
        sa.Column("archive_skipped", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(FILES, sa.Column("archive_skip_reason", sa.String(64), nullable=True))
    op.create_check_constraint(SKIP_CHECK, FILES, SKIP_RULE)

    op.add_column(SNAPSHOTS, sa.Column("date_range", sa.String(16), nullable=True))


def _count(sql: str) -> int:
    return int(op.get_bind().execute(sa.text(sql)).scalar_one())


def downgrade() -> None:
    accelerator = _count(f"select count(*) from {JOBS} where report_type = 'REVIEW_ACCELERATOR'")
    if accelerator:
        raise RuntimeError(
            f"ROLLBACK BLOCKED: {JOBS} has {accelerator} REVIEW_ACCELERATOR jobs; "
            "the old whitelist would reject them. Keep 0119 and fix forward"
        )
    skipped = _count(f"select count(*) from {FILES} where archive_skipped")
    if skipped:
        raise RuntimeError(
            f"ROLLBACK BLOCKED: {FILES} has {skipped} rows without an archived original; "
            "storage_path cannot become NOT NULL again"
        )
    ranged = _count(f"select count(*) from {SNAPSHOTS} where date_range is not null")
    if ranged:
        raise RuntimeError(
            f"ROLLBACK BLOCKED: {SNAPSHOTS} has {ranged} rows with date_range; "
            "dropping it would make the review counts ambiguous"
        )
    op.drop_column(SNAPSHOTS, "date_range")
    op.drop_constraint(SKIP_CHECK, FILES, type_="check")
    op.drop_column(FILES, "archive_skip_reason")
    op.drop_column(FILES, "archive_skipped")
    op.alter_column(FILES, "storage_path", existing_type=sa.Text(), nullable=False)
    op.drop_column(JOBS, "dispatched_at")
    op.drop_column(JOBS, "dispatch_token")
    op.drop_column(JOBS, "warnings")
    op.drop_column(JOBS, "walmart_status")
    op.drop_constraint(TYPE_CHECK, JOBS, type_="check")
    op.create_check_constraint(TYPE_CHECK, JOBS, OLD_TYPES)
