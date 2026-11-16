from functools import lru_cache
from pathlib import Path
from typing import Any, Dict

import yaml


LAW_SPEC_RELATIVE_PATH = Path("laws") / "laws.spec.v0.yaml"
LAW_FALLBACK_SOURCE_RELATIVE_PATH = Path("laws") / "群宪法及治理条例.md"

IMPLEMENTED_GOVERNANCE_CASE_TYPES = (
    "ordinary_proposal",
    "honor_owner_election",
    "elder_election",
    "honor_owner_impeachment",
    "elder_impeachment",
    "elder_reboot",
    "daily_management",
    "emergency_protection",
    "formal_discipline",
    "formal_discipline_review",
    "active_confirmation",
    "voter_roster_confirmation",
    "migration_succession",
    "technical_custodian_registration",
    "technical_handover_request",
)

CASE_TYPE_LABELS = {
    "ordinary_proposal": "提案/立规",
    "honor_owner_election": "荣誉群主选举",
    "elder_election": "元老选举",
    "honor_owner_impeachment": "荣誉群主弹劾",
    "elder_impeachment": "元老弹劾",
    "elder_reboot": "重组元老会",
    "daily_management": "日常管理",
    "emergency_protection": "紧急防护",
    "formal_discipline": "正式处分",
    "formal_discipline_review": "处分复核",
    "active_confirmation": "活跃确认",
    "voter_roster_confirmation": "名册确认",
    "migration_succession": "迁移/备份承接",
    "technical_custodian_registration": "技术保管登记",
    "technical_handover_request": "技术交接请求",
}

GOVERNANCE_DEFAULT_CONFIG = {
    "governance_law_effective_at": "",
    "governance_nomination_publicity_hours": 24,
    "governance_questioning_hours": 12,
    "governance_impeachment_response_hours": 12,
    "governance_formal_acceptance_hours": 48,
    "governance_formal_notice_dm_hours": 6,
    "governance_formal_notice_offgroup_hours": 12,
    "governance_formal_defense_hours": 12,
    "governance_formal_severe_defense_hours": 24,
    "governance_formal_review_start_hours": 48,
    "governance_formal_default_long_mute_days": 7,
    "governance_formal_default_restrict_days": 30,
    "governance_vote_duration_seconds": 300,
    "governance_elder_impeach_ratio": 0.1,
    "governance_reboot_supporters": 7,
    "governance_reboot_cooldown_hours": 12,
    "governance_reboot_approval_ratio": 2 / 3,
    "governance_emergency_supporters": 5,
    "governance_default_ban_minutes": 60,
    "governance_max_ban_minutes": 1440,
    "governance_active_confirmation_hours": 48,
    "governance_roster_publicity_hours": 48,
    "governance_roster_objection_hours": 12,
    "governance_roster_recovery_extension_ratio": 0.1,
    "governance_migration_vote_duration_seconds": 24 * 3600,
    "governance_technical_custodian_update_days": 90,
}

CLOSURE_PAYLOAD_KEY = "closure"
CLOSURE_SECTION_DEADLINES = "deadlines"
CLOSURE_SECTION_REMINDERS = "reminders"
CLOSURE_SECTION_DELIVERIES = "deliveries"
CLOSURE_SECTION_FALLBACK_SUPPLEMENTS = "fallback_supplements"
CLOSURE_SECTION_ANONYMOUS_AUDITS = "anonymous_audits"
CLOSURE_SECTION_ELDER_COUNCIL_RECORDS = "elder_council_records"
CLOSURE_AUDIT_ACTION = "governance_closure_summary_recorded"

CLOSURE_DUE_STATUSES = (
    "pending",
    "due_soon",
    "due",
    "advanced",
    "blocked",
    "handoff_required",
    "closed",
)

CLOSURE_DUE_OUTCOME_LABELS = {
    "remind_only": "只提醒",
    "auto_progress_allowed": "可自动推进",
    "blocked": "需补正",
    "handoff_required": "需人工接力",
}

CLOSURE_FORBIDDEN_AUTOMATIC_EFFECTS = (
    "最终移出",
    "长期禁言",
    "限制政治权利",
    "迁移/正当性转移",
    "平台最高控制权转移",
)

CLOSURE_DEADLINE_REASON_LABELS = {
    "nomination_publicity_elapsed": "提名公示期届满",
    "questioning_elapsed": "陈述与质询期届满",
    "runoff_ready": "复选/加投待启动",
    "proposal_review_due": "提案程序审查期限届满",
    "proposal_discussion_elapsed": "讨论期届满",
    "response_window_elapsed": "回应期届满",
    "cooling_elapsed": "冷却期届满",
    "honor_owner_response_elapsed": "紧急响应期限届满",
    "temporary_measure_elapsed": "临时措施期限届满",
    "formal_bridge_due": "紧急措施转正式期限届满",
    "initial_review_due": "紧急初步复核期限届满",
    "acceptance_due": "正式处分受理审查期限届满",
    "notice_ready": "正式处分待送达",
    "notice_due": "送达视为完成期限届满",
    "defense_due": "申辩期届满",
    "review_start_due": "处分复核启动审查期限届满",
    "reopened_followup": "复核重启后续待处理",
    "denied_followup": "复核驳回后续待处理",
    "migration_ratification_due": "迁移/备份追认期限届满",
    "technical_handover_due": "技术交接响应期限届满",
}

CLOSURE_AUTO_PROGRESS_REASONS = (
    "nomination_publicity_elapsed",
    "questioning_elapsed",
    "runoff_ready",
    "proposal_review_due",
    "proposal_discussion_elapsed",
    "response_window_elapsed",
    "cooling_elapsed",
)

CLOSURE_HANDOFF_REQUIRED_REASONS = (
    "temporary_measure_elapsed",
    "formal_bridge_due",
    "initial_review_due",
    "notice_due",
    "defense_due",
    "review_start_due",
    "reopened_followup",
    "denied_followup",
    "migration_ratification_due",
    "technical_handover_due",
)

CLOSURE_BLOCKED_REASONS = (
    "acceptance_due",
    "notice_ready",
    "honor_owner_response_elapsed",
)


def get_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def get_law_spec_path() -> Path:
    return get_repo_root() / LAW_SPEC_RELATIVE_PATH


@lru_cache(maxsize=1)
def load_law_spec() -> Dict[str, Any]:
    spec_path = get_law_spec_path()
    if not spec_path.exists():
        return {}
    payload = yaml.safe_load(spec_path.read_text(encoding="utf-8")) or {}
    return payload if isinstance(payload, dict) else {}


def _iter_source_path_candidates(raw_source_path: Any) -> tuple[Path, ...]:
    repo_root = get_repo_root()
    candidates: list[Path] = []
    if raw_source_path:
        normalized = str(raw_source_path).replace("\\", "/").strip()
        if normalized:
            candidates.append(repo_root / normalized)
            candidates.append(repo_root / "laws" / Path(normalized).name)
    candidates.append(repo_root / LAW_FALLBACK_SOURCE_RELATIVE_PATH)
    return tuple(candidates)


def get_law_source_path() -> Path:
    source_of_truth = load_law_spec().get("meta", {}).get("source_of_truth", {})
    raw_source_path = source_of_truth.get("file") if isinstance(source_of_truth, dict) else None
    for candidate in _iter_source_path_candidates(raw_source_path):
        if candidate.exists():
            return candidate
    return get_repo_root() / LAW_FALLBACK_SOURCE_RELATIVE_PATH


def get_law_template_dir() -> Path:
    return get_law_source_path().parent


def get_supported_workflow_specs() -> Dict[str, Dict[str, Any]]:
    workflow_fsm = load_law_spec().get("workflow_fsm") or {}
    if not isinstance(workflow_fsm, dict):
        return {}
    supported: Dict[str, Dict[str, Any]] = {}
    for case_type in IMPLEMENTED_GOVERNANCE_CASE_TYPES:
        case_spec = workflow_fsm.get(case_type)
        if isinstance(case_spec, dict):
            supported[case_type] = case_spec
    return supported


__all__ = [
    "CASE_TYPE_LABELS",
    "CLOSURE_AUDIT_ACTION",
    "CLOSURE_AUTO_PROGRESS_REASONS",
    "CLOSURE_BLOCKED_REASONS",
    "CLOSURE_DEADLINE_REASON_LABELS",
    "CLOSURE_DUE_OUTCOME_LABELS",
    "CLOSURE_DUE_STATUSES",
    "CLOSURE_FORBIDDEN_AUTOMATIC_EFFECTS",
    "CLOSURE_HANDOFF_REQUIRED_REASONS",
    "CLOSURE_PAYLOAD_KEY",
    "CLOSURE_SECTION_DEADLINES",
    "CLOSURE_SECTION_DELIVERIES",
    "CLOSURE_SECTION_FALLBACK_SUPPLEMENTS",
    "CLOSURE_SECTION_ANONYMOUS_AUDITS",
    "CLOSURE_SECTION_ELDER_COUNCIL_RECORDS",
    "CLOSURE_SECTION_REMINDERS",
    "GOVERNANCE_DEFAULT_CONFIG",
    "IMPLEMENTED_GOVERNANCE_CASE_TYPES",
    "LAW_FALLBACK_SOURCE_RELATIVE_PATH",
    "LAW_SPEC_RELATIVE_PATH",
    "get_law_source_path",
    "get_law_spec_path",
    "get_law_template_dir",
    "get_repo_root",
    "get_supported_workflow_specs",
    "load_law_spec",
]
