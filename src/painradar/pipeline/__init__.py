"""Etapas del pipeline de PainRadar."""

from painradar.pipeline.dedupe import existing_keys, filter_new
from painradar.pipeline.ingest import IngestResult, ingest_source, persist
from painradar.pipeline.process import (
    ProcessStats,
    process_pending_opportunities,
    select_pending_opportunities,
)
from painradar.pipeline.rules import (
    GithubRepoCache,
    RuleDecision,
    RuleFilter,
    record_rule_decision,
)

__all__ = [
    "GithubRepoCache",
    "IngestResult",
    "ProcessStats",
    "RuleDecision",
    "RuleFilter",
    "existing_keys",
    "filter_new",
    "ingest_source",
    "persist",
    "process_pending_opportunities",
    "record_rule_decision",
    "select_pending_opportunities",
]
