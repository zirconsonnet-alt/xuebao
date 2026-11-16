# Quickstart: 机器人治理闭环补齐

## Scope

This feature implements the governance closure automation pass for periodic reminders, delivery records, manual fallback supplements, anonymous audit lifecycle records, and elder council procedural records.

## Preconditions

- Current branch: `004-governance-bot-closure`.
- Feature spec: `specs/004-governance-bot-closure/spec.md`.
- Implementation plan: `specs/004-governance-bot-closure/plan.md`.
- Existing governance runtime tests should continue to pass.

## Manual Runtime Checks After Implementation

1. Create or reuse a governance case with a response, review, discussion, or voting deadline.
2. Run `治理巡检`.
3. Confirm the bot reports due, overdue, blocked, and handoff-required items separately.
4. Confirm blocked high-risk outcomes do not become valid decisions.
5. Register a delivery attempt with `登记送达` and confirm the case/status output includes method, result, deemed-delivery time when applicable, and review channel.
6. Register a manual fallback supplement with `补录备援` and confirm anonymous vote direction or sensitive evidence is not exposed.
7. Open and close an anonymous audit lifecycle with `登记匿名审计`; confirm public output contains only statistics and lifecycle status.
8. Register an elder council matter with `登记元老会议事`; confirm the bot distinguishes valid collective decision, timeout, no quorum, and transfer.
9. Run `治理状态` and confirm all open closure obligations are visible in one summary.

## Runtime Scheduling

- `governance_closure_scan_enabled` defaults to `False`; when enabled, the service registers a daily governance closure scan through the existing scheduler facade.
- `governance_closure_scan_time` controls the daily scan time and defaults to `09:00`.
- The scheduled scan only sends a group message when due, blocked, handoff, or periodic obligation items exist.

## Suggested Test Commands After Implementation

```powershell
poetry run pytest tests/test_governance_bot_closure_deadline_runtime.py
poetry run pytest tests/test_governance_bot_closure_delivery_runtime.py
poetry run pytest tests/test_governance_bot_closure_audit_runtime.py
poetry run pytest tests/test_governance_bot_closure_elder_runtime.py
poetry run pytest tests/test_governance_runtime_gap_*.py tests/test_governance_*_runtime.py
```

If the project is not using Poetry in the current environment, run the equivalent existing pytest command used for governance runtime tests.
