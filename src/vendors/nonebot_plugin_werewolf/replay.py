"""狼人杀脱敏回放与可见性/一致性审计。

只输出匿名化席位与公开时间线；每位玩家的私密事件仅出现在该玩家自己的视图，
用于本地复盘和构造回归，不改变角色策略、计费或正式游戏私密规则。
"""

import re

from .enum import Phase

_NON_EXECUTED = {"suggested", "attempt", "not_executed"}
_NUMBER = re.compile(r"(?<!\d)\d{5,12}(?!\d)")
_ALL_PLAYERS = None


def _roster(context, manager):
    roster = list(getattr(manager, "all_players", None) or context.players.values())
    roster.sort(key=lambda item: (int(getattr(item, "seat", 0) or 0), int(getattr(item, "id", 0) or 0)))
    return roster


def _labels(roster):
    mapping = {}
    seats = []
    for index, player in enumerate(roster, 1):
        seat = int(getattr(player, "seat", 0) or index)
        label = f"玩家{seat}" if seat else f"玩家{index}"
        mapping[str(getattr(player, "name", "") or "")] = label
        seats.append({
            "label": label,
            "seat": seat,
            "role": getattr(getattr(player, "role", None), "value", str(getattr(player, "role", ""))),
            "camp": getattr(getattr(player, "kind", None), "value", str(getattr(player, "kind", ""))),
            "is_ai": bool(getattr(player, "is_ai", False)),
            "alive": not bool(getattr(player, "dead", False)),
        })
    return mapping, seats


def _clean_text(text, mapping):
    value = str(text or "")
    for name in sorted((key for key in mapping if key), key=len, reverse=True):
        value = value.replace(name, mapping[name])
    value = _NUMBER.sub("【号码已脱敏】", value)
    return value


def _clean_value(value, mapping):
    if isinstance(value, str):
        return _clean_text(value, mapping)
    if isinstance(value, dict):
        return {key: _clean_value(item, mapping) for key, item in value.items()}
    if isinstance(value, list):
        return [_clean_value(item, mapping) for item in value]
    return value


def _label_for(name, mapping):
    if not name:
        return ""
    return mapping.get(str(name), _clean_text(name, mapping))


def _collect_events(context, mapping):
    events = {}
    for player_id, messages in (context.messages or {}).items():
        label = _label_for(getattr(context.players.get(player_id), "name", ""), mapping) or f"席位{player_id}"
        for item in messages:
            channel = str(item.get("channel") or "")
            text = _clean_text(item.get("text", ""), mapping)
            signature = (
                item.get("round_id"), item.get("phase"), channel, item.get("kind"),
                _label_for(item.get("speaker"), mapping), text,
            )
            entry = events.setdefault(signature, {
                "round_id": int(item.get("round_id") or 0),
                "phase": item.get("phase"),
                "channel": channel,
                "kind": item.get("kind"),
                "speaker": _label_for(item.get("speaker"), mapping),
                "text": text,
                "visible_to": [],
            })
            if channel == "public":
                if "全部" not in entry["visible_to"]:
                    entry["visible_to"] = ["全部"]
            elif label not in entry["visible_to"]:
                entry["visible_to"].append(label)
    ordered = sorted(events.values(), key=lambda row: (row["round_id"], row["phase"] or "", row["channel"], row["text"]))
    for entry in ordered:
        if entry["channel"] == "public":
            entry["visible_to"] = ["全部"]
    return ordered


def _snippet(text, limit=80):
    value = str(text or "")
    return value if len(value) <= limit else value[:limit] + "…"


def _action_issues(label, action, mapping):
    issues = []
    command = str(action.get("command") or "")
    target = str(action.get("target_name") or "")
    status = str(action.get("status") or "")
    outcome = str(action.get("outcome") or "")
    target_label = _label_for(target, mapping)
    if status == "executed" and target_label:
        match = re.search(r"玩家\s*(\d+)", target_label)
        seat = match.group(1) if match else ""
        if target_label not in command and (not seat or seat not in command):
            issues.append({
                "type": "target_mismatch",
                "player": label,
                "detail": f"执行动作的目标为{target_label}，但指令文本未指向该目标：{_snippet(command)}",
            })
    if status == "executed" and re.search(r"(失败|未执行|not_executed|rejected)", outcome, re.I):
        issues.append({
            "type": "outcome_mismatch",
            "player": label,
            "detail": f"动作标记已执行，但结果记录为失败：{_snippet(outcome)}",
        })
    if status in _NON_EXECUTED and action.get("visibility") != "wolf_team" and outcome:
        issues.append({
            "type": "unexecuted_with_outcome",
            "player": label,
            "detail": f"未执行动作带有结果描述：{_snippet(outcome)}",
        })
    return issues


def build_replay(context, manager, *, max_events=240):
    """从 GameContext 生成脱敏回放、逐席位可见视图与审计结果。"""
    roster = _roster(context, manager)
    mapping, seats = _labels(roster)
    events = _collect_events(context, mapping)[:max_events]
    public_events = [
        {
            "round_id": row["round_id"],
            "phase": row["phase"],
            "kind": row["kind"],
            "speaker": row["speaker"],
            "text": row["text"],
        }
        for row in events if row["channel"] == "public"
    ]
    public_texts = {row["text"] for row in public_events}
    private_by_label = {}
    for row in events:
        if row["channel"] != "private":
            continue
        for label in row["visible_to"]:
            private_by_label.setdefault(label, []).append({
                "round_id": row["round_id"],
                "phase": row["phase"],
                "kind": row["kind"],
                "text": row["text"],
            })
    for label in private_by_label:
        private_by_label[label].sort(key=lambda row: (row["round_id"], row["phase"] or "", row["text"]))
    issues = []
    checked = {"players": len(roster), "events": len(events), "public_events": len(public_events)}
    views = {}
    by_label = {}
    for player in roster:
        label = mapping.get(str(getattr(player, "name", "") or ""), "")
        if not label:
            continue
        own_messages = context.messages.get(player.id, [])
        own_private = []
        for item in own_messages:
            if str(item.get("channel") or "") == "public":
                continue
            text = _clean_text(item.get("text", ""), mapping)
            if text in public_texts:
                continue
            entry = {
                "round_id": int(item.get("round_id") or 0),
                "phase": item.get("phase"),
                "kind": item.get("kind"),
                "text": text,
            }
            if entry not in own_private:
                own_private.append(entry)
        # 公开安全视图只能包含公开事件与角色规则，不得混入任何私密事件。
        try:
            public_snapshot = context.snapshot(player.id, manager, Phase.DAY, public_safe=True)
        except Exception:
            public_snapshot = {}
        public_snapshot_texts = [
            _clean_text(item.get("text", ""), mapping)
            for item in public_snapshot.get("messages", [])
            if item.get("channel") == "public"
        ]
        for other_label, entries in private_by_label.items():
            if other_label == label:
                continue
            for entry in entries:
                if entry["text"] in public_texts or not entry["text"]:
                    continue
                if any(entry["text"] in text for text in public_snapshot_texts):
                    issues.append({
                        "type": "private_leak",
                        "player": label,
                        "detail": f"玩家{label}的公开安全视图出现其他席位私密内容。",
                    })
                    break
                if any(item.get("text") == entry["text"] for item in own_messages
                       if str(item.get("channel") or "") != "public"):
                    issues.append({
                        "type": "private_cross_visible",
                        "player": label,
                        "detail": f"玩家{label}的消息仓库出现其他席位私密事件。",
                    })
                    break
        safe_actions = public_snapshot.get("actions", [])
        raw_actions = context.actions.get(player.id, [])
        safe_signatures = {(a.get("phase"), a.get("round_id"), a.get("command"), a.get("status"))
                           for a in safe_actions}
        for action in raw_actions:
            signature = (action.get("phase"), action.get("round_id"), action.get("command"), action.get("status"))
            if action.get("status") in _NON_EXECUTED or action.get("visibility") == "wolf_team":
                if signature in safe_signatures:
                    issues.append({
                        "type": "unexecuted_or_secret_action_exposed",
                        "player": label,
                        "detail": f"公开安全视图暴露了未执行或狼队动作：{_snippet(action.get('command'))}",
                    })
            issues.extend(_action_issues(label, action, mapping))
        views[label] = {
            "seat": label,
            "private_events": private_by_label.get(label, []),
            "public_safe_messages": public_snapshot_texts,
            "action_count": len(raw_actions),
            "answer_channel": "赛后复盘可用于解释已公开结果；游戏进行中仍按原阶段与私密渠道。",
        }
        by_label[label] = {
            "seat": label,
            "private_count": len(private_by_label.get(label, [])),
            "public_event_count": len(public_events),
        }
        checked["public_safe_messages"] = checked.get("public_safe_messages", 0) + len(public_snapshot_texts)
    public_actions = []
    for player in roster:
        label = mapping.get(str(getattr(player, "name", "") or ""), "")
        for action in context.actions.get(player.id, []):
            if action.get("visibility") == "wolf_team" or action.get("status") in _NON_EXECUTED:
                continue
            public_actions.append({
                "player": label,
                "phase": action.get("phase"),
                "round_id": action.get("round_id"),
                "command": _clean_text(action.get("command", ""), mapping),
                "status": action.get("status"),
                "outcome": _clean_text(action.get("outcome", ""), mapping),
                "target": _label_for(action.get("target_name", ""), mapping),
            })
    return {
        "notice": "已脱敏：昵称替换为席位，长号码已遮蔽；角色配置与公私可见信息分开记录。",
        "seats": seats,
        "public": {
            "events": public_events,
            "actions": public_actions,
            "claims": [
                _clean_value(claim, mapping)
                for claim in list(context.public_claims or [])[-32:]
                if isinstance(claim, dict)
            ],
            "role_facts": [
                {"name": _label_for(name, mapping), "role": role}
                for name, role in (context.public_role_proofs or {}).items()
            ],
        },
        "views": views,
        "audit": {
            "ok": not issues,
            "issues": issues,
            "checked": checked,
            "view_counts": by_label,
            "summary": (
                "未发现公私信息串用或已执行动作矛盾。"
                if not issues else f"发现 {len(issues)} 项需人工复核的可见性或一致性记录。"
            ),
        },
    }


def public_report(replay):
    """可写入 24 小时结算记录的脱敏公开部分，绝不包含私密事件。"""
    return {
        "notice": replay.get("notice", ""),
        "seats": replay.get("seats", []),
        "public": replay.get("public", {}),
        "audit": replay.get("audit", {}),
    }
