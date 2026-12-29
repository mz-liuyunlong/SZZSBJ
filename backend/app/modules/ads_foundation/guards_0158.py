"""Frozen PostgreSQL integrity rules for 0158. Only new tables receive triggers."""

from collections.abc import Iterator

from app.modules.ads_foundation.schema_0158 import TABLES, WINDOWS, grain

APPEND_ONLY = {
    "fact_ads_decision",
    "fact_ads_budget_entry",
    "hist_ads_metric_revision",
    "audit_ads_operation_event",
    "audit_ads_incident_event",
    "fact_ads_action_review",
    "bridge_ads_term_action_source",
    "fact_ads_listing_economics_daily",
    "fact_ads_keyword_rank",
    "fact_ads_purchase_attribution",
    "fact_ads_intraday",
    "biz_ads_plan_unit",
    "biz_ads_plan_target",
}
CLOSE_ONLY = {
    "hist_ads_config_version",
    "hist_ads_listing_owner",
    "biz_ads_target",
    "biz_ads_rule_version",
    "biz_ads_listing_goal_version",
    "biz_ads_control",
    "bridge_ads_campaign_listing",
    "biz_ads_plan_binding",
    "bridge_ads_budget_campaign",
}
IMMUTABLE = {
    "biz_ads_campaign_config": "advertiser_id ad_type campaign_id currency_code",
    "biz_ads_ad_group": "campaign_ref ad_group_id currency_code",
    "biz_ads_budget_pool": "parent_id currency_code scope_key scope_kind period_kind",
    "biz_ads_plan_version": "plan_id version kind template_version_id "
    "product_id store_id item_id listing_version_id keyword_run_id",
    "biz_ads_term_action": "term_id campaign_ref group_ref kind action_group_id",
    "biz_ads_operation": "scope_key action origin idempotency_key "
    "decision_id approval_required depends_on_id reverses_id",
    "gov_ads_delivery_coverage": "run_id store_id " + " ".join(grain),
}
ERROR = "RAISE EXCEPTION 'invalid ads record' USING ERRCODE='23514';"


def require(predicate: str) -> str:
    return f"IF ({predicate}) IS NOT TRUE THEN {ERROR} END IF;\n"


def same(fields: str, left: str = "OLD", right: str = "NEW") -> str:
    return " AND ".join(f"{left}.{k} IS NOT DISTINCT FROM {right}.{k}" for k in fields.split())


def exists(table: str, predicate: str) -> str:
    return require(f"EXISTS(SELECT 1 FROM {table} WHERE {predicate} FOR SHARE)")


def publication(name: str) -> str:
    keys = same("source_account_ref run_id " + " ".join(grain), "r")
    if name == "fact_ads_delivery_daily":
        return require("current_setting('transaction_isolation')='read committed'") + exists(
            "gov_ads_delivery_coverage r",
            keys
            + """
            AND r.status IN ('pending','partial')
            AND r.store_id IS NOT DISTINCT FROM NEW.store_id""",
        )
    if name == "gov_ads_delivery_coverage":
        return (
            """
        IF TG_OP='UPDATE' AND OLD.status IN ('published','superseded') THEN
        """
            + require("""OLD.status='published' AND NEW.status='superseded'
            AND to_jsonb(OLD)-'status'=to_jsonb(NEW)-'status'""")
            + """
        ELSIF NEW.status='published' THEN
        """
            + require("current_setting('transaction_isolation')='read committed'")
            + require("""NEW.expected_rows=NEW.row_count AND NEW.expected_pages=NEW.pages
            AND (NEW.pages>0 OR NEW.row_count=0) AND NEW.failure_code IS NULL""")
            + """
        IF NEW.dimension <> 'config' THEN
        """
            + require(
                f"NEW.row_count=(SELECT count(*) FROM fact_ads_delivery_daily r WHERE {keys})"
            )
            + """
        END IF;
        ELSIF NEW.status='superseded' THEN
        """
            + ERROR
            + " END IF;"
        )
    if name == "mart_ads_campaign_daily":
        return require("""EXISTS(SELECT 1 FROM biz_ads_campaign_config c
          WHERE c.id=NEW.campaign_ref AND c.source_account_ref=NEW.source_account_ref
          AND c.currency_code=NEW.currency_code AND (
           (NEW.metric_source='adItems' AND EXISTS(SELECT 1 FROM gov_walmart_ad_daily_coverage d
            WHERE d.source_account_ref=c.source_account_ref AND d.advertiser_id=c.advertiser_id
            AND upper(d.ad_type)=c.ad_type AND d.business_date_la=NEW.business_date_la
            AND d.currency_code=c.currency_code AND d.run_id=NEW.run_id
              AND d.published_at IS NOT NULL))
           OR (NEW.metric_source='campaigns' AND EXISTS(SELECT 1 FROM gov_ads_delivery_coverage d
            JOIN fact_ads_delivery_daily f USING(source_account_ref,provider,advertiser_id,ad_type,
                business_date_la,dimension,attribution_days,run_id)
            WHERE d.source_account_ref=c.source_account_ref AND d.advertiser_id=c.advertiser_id
            AND d.ad_type=c.ad_type AND d.business_date_la=NEW.business_date_la
            AND d.run_id=NEW.run_id AND d.status='published' AND d.dimension='campaigns'
            AND d.attribution_days=NEW.attribution_days AND f.campaign_id=c.campaign_id
            AND f.currency_code=c.currency_code FOR SHARE OF d))))""")
    return ""


def authority() -> str:
    return (
        """
    IF TG_OP='UPDATE' AND (OLD.approval_request_id IS NOT NULL OR
       OLD.status IN ('approved','running','confirmed','unknown')) THEN
    """
        + require(
            same("desired_state approval_request_id approval_snapshot_hash actor_ref batch_id")
        )
        + """
    END IF;
    IF NEW.approval_request_id IS NOT NULL THEN
    """
        + exists(
            "app_approval_requests a",
            """a.id=NEW.approval_request_id
      AND a.source_account_ref=NEW.source_account_ref AND a.approval_type='ads_operation'
      AND a.business_ref=NEW.id::text AND a.snapshot_hash=NEW.approval_snapshot_hash
      AND a.snapshot->'desired_state'=NEW.desired_state AND a.snapshot->>'scope_key'=NEW.scope_key
      AND a.snapshot->>'action'=NEW.action AND (a.status='approved'
        OR NEW.status IN ('draft','pending','rejected','cancelled','failed','skipped'))""",
        )
        + """
    END IF;
    IF NEW.status IN ('approved','running','confirmed','unknown') THEN
      IF NEW.decision_id IS NOT NULL OR NOT NEW.approval_required OR NEW.origin='rule' THEN
    """
        + exists(
            "fact_ads_decision d",
            """d.id=NEW.decision_id AND NOT d.simulation
        AND d.source_account_ref=NEW.source_account_ref AND d.scope_key=NEW.scope_key
        AND d.result='execute' AND d.proposal->'desired_state'=NEW.desired_state
        AND d.proposal->>'action'=NEW.action AND (NEW.approval_required OR EXISTS (
          SELECT 1 FROM biz_ads_rule_version b WHERE b.id=d.rule_version_id AND b.enabled
          AND NOT b.require_approval AND b.scope_key=d.scope_key
          AND b.valid_from<=statement_timestamp()
          AND (b.valid_until IS NULL OR b.valid_until>statement_timestamp()) FOR SHARE))""",
        )
        + """
      END IF;
    END IF;"""
    )


def extra(name: str) -> str:
    if name in ("biz_ads_ad_group", "biz_ads_target"):
        return exists(
            "biz_ads_campaign_config c",
            "c.id=NEW.campaign_ref AND c.currency_code=NEW.currency_code",
        )
    if name == "biz_ads_operation":
        return authority()
    if name == "biz_ads_plan_version":
        return (
            """
        IF NEW.template_version_id IS NOT NULL THEN
        """
            + exists(
                "biz_ads_plan_version p",
                "p.id=NEW.template_version_id AND p.kind='template' AND NEW.kind='plan'",
            )
            + """
        END IF;
        IF NEW.listing_version_id IS NOT NULL THEN
        """
            + exists(
                "ai_kw_listing_version v",
                """v.id=NEW.listing_version_id
            AND v.source_account_ref=NEW.source_account_ref AND v.run_id=NEW.keyword_run_id""",
            )
            + """
        END IF;
        IF NEW.keyword_run_id IS NOT NULL THEN
        """
            + exists(
                "ai_kw_analysis_run r",
                """r.id=NEW.keyword_run_id
            AND r.source_account_ref=NEW.source_account_ref AND r.product_id=NEW.product_id
            AND (r.store_id IS NULL OR r.store_id=NEW.store_id)
            AND (r.item_id IS NULL OR r.item_id=NEW.item_id)""",
            )
            + " END IF;"
        )
    if name == "biz_ads_plan_unit":
        return exists(
            "biz_ads_plan_version p",
            """p.id=NEW.plan_version_id AND (p.kind='template' OR NEW.product_id IS NULL
            OR p.product_id=NEW.product_id)""",
        )
    if name == "biz_ads_plan_binding":
        return exists(
            "biz_ads_plan_unit u JOIN biz_ads_plan_version "
            "p ON p.id=u.plan_version_id JOIN biz_ads_campaign_config c ON c.id=NEW.campaign_ref",
            """u.id=NEW.unit_id AND p.kind='plan' AND c.store_id=NEW.store_id
            AND p.store_id=NEW.store_id AND (p.item_id IS NULL OR p.item_id=NEW.item_id)
            AND (u.product_id IS NULL OR u.product_id=p.product_id)
            AND u.ad_type=c.ad_type AND u.currency_code=c.currency_code
            AND (u.targeting_type IS NULL OR c.targeting_type
              IS NULL OR u.targeting_type=c.targeting_type)
            AND ((NEW.plan_target_id IS NULL AND NEW.object_kind=u.kind)
            OR (NEW.plan_target_id IS NOT NULL AND NEW.object_kind='target'))
            AND (u.kind<>'campaign' OR NEW.plan_target_id
              IS NOT NULL OR NEW.platform_object_id=c.campaign_id)""",
        )
    if name == "bridge_ads_campaign_listing":
        return exists(
            "biz_ads_campaign_config c",
            """c.id=NEW.campaign_ref
          AND (NEW.store_id IS NULL OR NEW.store_id=c.store_id)
          AND (NEW.match_status NOT IN ('confirmed','matched') OR NEW.store_id IS NOT NULL)""",
        )
    if name == "biz_ads_campaign_config":
        return (
            "IF TG_OP='UPDATE' AND OLD.store_id IS NOT NULL THEN "
            + require(same("store_id"))
            + " END IF;"
        )
    if name == "biz_ads_budget_pool":
        return (
            """IF NEW.parent_id IS NOT NULL THEN """
            + exists(
                "biz_ads_budget_pool p",
                "p.id=NEW.parent_id AND p.currency_code=NEW.currency_code "
                "AND NEW.limit_amount<=p.limit_amount",
            )
            + """
        END IF;
        IF TG_OP='UPDATE' THEN """
            + require("""NOT EXISTS(SELECT 1 FROM biz_ads_budget_pool
          WHERE parent_id=NEW.id AND limit_amount>NEW.limit_amount)
          AND NOT EXISTS(SELECT 1 FROM bridge_ads_budget_campaign WHERE pool_id=NEW.id
          AND cap_amount>NEW.limit_amount)""")
            + " END IF;"
        )
    if name == "bridge_ads_budget_campaign":
        return exists(
            "biz_ads_budget_pool p JOIN biz_ads_campaign_config "
            "c ON c.currency_code=p.currency_code",
            "p.id=NEW.pool_id AND c.id=NEW.campaign_ref "
            "AND (NEW.cap_amount IS NULL OR NEW.cap_amount<=p.limit_amount)",
        )
    if name == "fact_ads_budget_entry":
        return (
            "IF NEW.campaign_ref IS NOT NULL THEN "
            + exists(
                "bridge_ads_budget_campaign b",
                """b.pool_id=NEW.pool_id AND b.campaign_ref=NEW.campaign_ref
            AND NEW.occurred_at <@ tstzrange(b.valid_from,b.valid_until,'[)')""",
            )
            + " END IF;"
        )
    if name == "biz_ads_term_action":
        return (
            "IF TG_OP='UPDATE' AND OLD.operation_id IS NOT NULL THEN "
            + require(same("operation_id"))
            + " END IF;"
            + "IF NEW.target_ref IS NOT NULL THEN "
            + exists(
                "biz_ads_target t",
                """t.id=NEW.target_ref AND t.group_ref IS NOT DISTINCT FROM NEW.group_ref
            AND t.match_type=NEW.match_type AND t.currency_code=NEW.currency_code
            AND (NEW.kind<>'promote' OR (NOT t.negative AND t.match_type='exact'))
            AND (NEW.kind<>'exclude' OR t.negative)""",
            )
            + " END IF;"
        )
    if name in ("bridge_ads_term_action_source", "biz_ads_plan_target"):
        return (
            "IF NEW.source_event_id IS NOT NULL THEN "
            + exists(
                "biz_kw_source_event e",
                "e.id=NEW.source_event_id AND e.source_account_ref=NEW.source_account_ref "
                "AND e.term_id=NEW.term_id",
            )
            + " END IF;"
        )
    if name == "fact_ads_listing_economics_daily":
        return exists(
            "biz_ads_listing_goal_version g",
            """g.id=NEW.goal_version_id
          AND g.currency_code=NEW.currency_code AND (g.item_id IS NULL OR g.item_id=NEW.item_id)""",
        )
    if name == "audit_ads_operation_event":
        return (
            "IF NEW.operation_id IS NOT NULL THEN "
            + exists("biz_ads_operation o", "o.id=NEW.operation_id AND o.scope_key=NEW.scope_key")
            + " END IF;"
        )
    return publication(name)


def rules(name: str) -> str:
    body = extra(name)
    if name in APPEND_ONLY or name == "fact_ads_delivery_daily":
        return "IF TG_OP<>'INSERT' THEN " + ERROR + " END IF;" + body
    if name in CLOSE_ONLY:
        excluded = (
            "ARRAY['valid_until','released_by']" if name == "biz_ads_control" else "'valid_until'"
        )
        return (
            "IF TG_OP='UPDATE' THEN "
            + require(f"""
        (OLD.valid_until IS NULL OR NEW.valid_until<=OLD.valid_until)
        AND NEW.valid_until IS NOT NULL AND to_jsonb(OLD)-{excluded}=to_jsonb(NEW)-{excluded}
        """)
            + " END IF;"
            + body
        )
    if name in IMMUTABLE:
        body = (
            "IF TG_OP='UPDATE' THEN "
            + require(same("source_account_ref id " + IMMUTABLE[name]))
            + " END IF;"
            + body
        )
    return body


def functions() -> Iterator[tuple[str, str]]:
    for t in TABLES:
        body = rules(t.name)
        if body:
            yield t.name, body


def install() -> Iterator[str]:
    # Native GiST ranges avoid CREATE EXTENSION. A hash collision can only
    # reject an unrelated interval, never permit an overlap for equal keys.
    for name, keys in WINDOWS.items():
        key = " || ".join(
            f"coalesce(length({k}::text)::text || '/' || {k}::text,'-')" for k in keys
        )
        yield f"""ALTER TABLE {name} ADD CONSTRAINT ex_{name}_window EXCLUDE USING gist
          (int8range(hashtextextended({key},0),NULL,'[)') WITH =,
           tstzrange(valid_from,valid_until,'[)') WITH &&)"""
    for name, body in functions():
        yield f"""CREATE FUNCTION guard_0158_{name}() RETURNS trigger LANGUAGE plpgsql
        SET search_path FROM CURRENT AS $guard$
        BEGIN
        IF TG_OP IN ('DELETE','TRUNCATE') THEN {ERROR} END IF;
        {body}
        RETURN NEW;
        END; $guard$"""
        yield f"""CREATE TRIGGER check_0158 BEFORE INSERT OR UPDATE OR DELETE ON {name}
         FOR EACH ROW EXECUTE FUNCTION guard_0158_{name}()"""
        yield f"""CREATE TRIGGER truncate_0158 BEFORE TRUNCATE ON {name}
         FOR EACH STATEMENT EXECUTE FUNCTION guard_0158_{name}()"""


def uninstall() -> Iterator[str]:
    for name, _ in functions():
        yield f"DROP FUNCTION guard_0158_{name}()"
