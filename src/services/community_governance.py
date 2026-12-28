"""简化群治理：管理员任期、换届、争议和私聊表决。"""

from dataclasses import dataclass
import math
import re
import time
from typing import Any, Optional

from src.services.private_votes import (
    ActivePrivateVote,
    is_group_member,
    register_private_vote,
    unregister_private_vote,
)
from src.support.reputation import (
    ADMIN_CANDIDATE_REPUTATION,
    reputation_title,
)


COMMUNITY_ADMIN_SEATS = 3
COMMUNITY_TERM_SECONDS = 30 * 24 * 60 * 60
COMMUNITY_REVIEW_SECONDS = 24 * 60 * 60
COMMUNITY_ELECTION_SECONDS = 24 * 60 * 60
COMMUNITY_ELECTION_COOLDOWN_SECONDS = 7 * 24 * 60 * 60
COMMUNITY_DISPUTE_SECONDS = 60 * 60
COMMUNITY_LONG_MUTE_SECONDS = 24 * 60 * 60
COMMUNITY_MIN_SUPPORTERS = 5
COMMUNITY_SUPPORTER_RATIO = 0.1


def _term_dict(row) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    keys = (
        "term_id",
        "status",
        "started_at",
        "ends_at",
        "review_ends_at",
    )
    return dict(zip(keys, row))


async def bot_is_group_owner(bot, group) -> bool:
    try:
        member = await bot.get_group_member_info(
            group_id=group.group_id,
            user_id=group.self_id,
        )
    except Exception:
        return False
    return str((member or {}).get("role") or "").lower() == "owner"


def get_current_community_term(group) -> Optional[dict[str, Any]]:
    db = getattr(group, "db", None)
    conn = getattr(db, "conn", None)
    if conn is None or not hasattr(conn, "execute"):
        return None
    row = conn.execute(
        """
        SELECT term_id, status, started_at, ends_at, review_ends_at
        FROM community_terms
        WHERE status != 'ended'
        ORDER BY term_id DESC
        LIMIT 1
        """
    ).fetchone()
    return _term_dict(row)


def get_community_admins(
    group,
    *,
    include_frozen: bool = True,
) -> list[dict[str, Any]]:
    term = get_current_community_term(group)
    if not term:
        return []
    statuses = ["active"]
    if include_frozen:
        statuses.extend(["frozen", "temporary_revoked"])
    placeholders = ",".join("?" for _ in statuses)
    rows = group.db.conn.execute(
        f"""
        SELECT user_id, seat, status, dispute_ends_at
        FROM community_admins
        WHERE term_id=? AND status IN ({placeholders})
        ORDER BY seat, user_id
        """,
        (int(term["term_id"]), *statuses),
    ).fetchall()
    return [
        {
            "user_id": int(row[0]),
            "seat": int(row[1]),
            "status": str(row[2]),
            "dispute_ends_at": row[3],
        }
        for row in rows
    ]


def is_effective_community_admin(group, user_id: int) -> bool:
    term = get_current_community_term(group)
    if not term or term["status"] == "ended":
        return False
    row = group.db.conn.execute(
        """
        SELECT 1
        FROM community_admins
        WHERE term_id=? AND user_id=? AND status='active'
        """,
        (int(term["term_id"]), int(user_id)),
    ).fetchone()
    return row is not None


def _insert_admin(group, term_id: int, user_id: int, seat: int) -> None:
    group.db.conn.execute(
        """
        INSERT INTO community_admins (term_id, user_id, seat)
        VALUES (?, ?, ?)
        ON CONFLICT(term_id, user_id) DO UPDATE SET
            seat=excluded.seat,
            status='active',
            dispute_ends_at=NULL,
            updated_at=CURRENT_TIMESTAMP
        """,
        (int(term_id), int(user_id), int(seat)),
    )


async def ensure_community_term(bot, group) -> dict[str, Any]:
    term = get_current_community_term(group)
    if term:
        return term
    if not await bot_is_group_owner(bot, group):
        return {}
    now = time.time()
    with group.db.conn:
        cursor = group.db.conn.execute(
            """
            INSERT INTO community_terms (
                status, started_at, ends_at
            ) VALUES ('active', ?, ?)
            """,
            (now, now + COMMUNITY_TERM_SECONDS),
        )
        term_id = int(cursor.lastrowid)

    admins: list[int] = []
    try:
        members = await bot.get_group_member_list(
            group_id=group.group_id
        )
    except Exception:
        members = []
    for member in members or []:
        user_id = int(member.get("user_id") or 0)
        role = str(member.get("role") or "").lower()
        if (
            user_id > 0
            and user_id != int(group.self_id)
            and role in {"owner", "admin"}
            and user_id not in admins
        ):
            admins.append(user_id)
        if len(admins) >= COMMUNITY_ADMIN_SEATS:
            break
    with group.db.conn:
        for seat, user_id in enumerate(admins, 1):
            _insert_admin(group, term_id, user_id, seat)
    return get_current_community_term(group)


async def _eligible_member_ids(bot, group) -> list[int]:
    try:
        members = await bot.get_group_member_list(
            group_id=group.group_id
        )
    except Exception:
        members = []
    ids = []
    for member in members or []:
        user_id = int(member.get("user_id") or 0)
        if user_id > 0 and user_id != int(group.self_id):
            ids.append(user_id)
    return list(dict.fromkeys(ids))


async def support_threshold(bot, group) -> int:
    eligible = await _eligible_member_ids(bot, group)
    return max(
        COMMUNITY_MIN_SUPPORTERS,
        math.ceil(len(eligible) * COMMUNITY_SUPPORTER_RATIO),
    )


async def add_term_review_support(
    bot,
    group,
    user_id: int,
) -> str:
    term = await ensure_community_term(bot, group)
    if term["status"] != "review":
        return "当前不在换届意见征集期。"
    with group.db.conn:
        group.db.conn.execute(
            """
            INSERT OR IGNORE INTO community_term_supporters (
                term_id, user_id
            ) VALUES (?, ?)
            """,
            (int(term["term_id"]), int(user_id)),
        )
        count = group.db.conn.execute(
            """
            SELECT COUNT(*)
            FROM community_term_supporters
            WHERE term_id=?
            """,
            (int(term["term_id"]),),
        ).fetchone()[0]
    threshold = await support_threshold(bot, group)
    if int(count) >= threshold:
        election_id = await start_community_election(bot, group)
        if election_id is None:
            return "已达到支持门槛，但当前没有有效候选人。"
        return "已达到换届支持门槛，管理员选举已开始。"
    return f"已支持换届：{count}/{threshold}。"


async def register_community_candidate(
    group,
    user_id: int,
) -> str:
    term = get_current_community_term(group)
    if not term or term["status"] != "review":
        return "只能在换届意见征集期报名管理员竞选。"
    reputation = group.db.get_balance(
        user_id=int(user_id),
        currency="honor",
    )
    if reputation < ADMIN_CANDIDATE_REPUTATION:
        return (
            f"竞选管理员至少需要 {ADMIN_CANDIDATE_REPUTATION} 声望，"
            f"你当前有 {reputation}。"
        )
    with group.db.conn:
        group.db.conn.execute(
            """
            INSERT OR IGNORE INTO community_nominations (
                term_id, user_id
            ) VALUES (?, ?)
            """,
            (int(term["term_id"]), int(user_id)),
        )
    return "已登记管理员竞选。"


class CommunityElectionVoteManager:
    def __init__(
        self,
        group,
        election_id: int,
        candidates: list[int],
    ):
        self.group = group
        self.election_id = int(election_id)
        self.candidates = list(candidates)

    @property
    def options(self) -> dict[int, str]:
        return {
            index: f"候选人 QQ {user_id}"
            for index, user_id in enumerate(self.candidates, 1)
        }

    def vote(self, user_id: int, choice: int) -> bool:
        if choice < 1 or choice > len(self.candidates):
            return False
        candidate_id = int(self.candidates[choice - 1])
        with self.group.db.conn:
            cursor = self.group.db.conn.execute(
                """
                INSERT OR IGNORE INTO community_election_ballots (
                    election_id, voter_id, candidate_id
                ) VALUES (?, ?, ?)
                """,
                (
                    self.election_id,
                    int(user_id),
                    candidate_id,
                ),
            )
            return cursor.rowcount == 1


def _election_candidates(group, election_id: int) -> list[int]:
    rows = group.db.conn.execute(
        """
        SELECT user_id
        FROM community_election_candidates
        WHERE election_id=?
        ORDER BY position
        """,
        (int(election_id),),
    ).fetchall()
    return [int(row[0]) for row in rows]


def _register_election_private_vote(
    group,
    election: dict[str, Any],
) -> None:
    candidates = _election_candidates(
        group,
        int(election["election_id"]),
    )
    manager = CommunityElectionVoteManager(
        group,
        int(election["election_id"]),
        candidates,
    )
    register_private_vote(
        ActivePrivateVote(
            vote_id=(
                f"community-election:{group.group_id}:"
                f"{election['election_id']}"
            ),
            group_id=group.group_id,
            title="管理员换届选举",
            options=manager.options,
            vote_manager=manager,
        )
    )


async def start_community_election(bot, group) -> Optional[int]:
    term = get_current_community_term(group)
    if not term or term["status"] != "review":
        return None
    current_admins = [
        admin["user_id"]
        for admin in get_community_admins(
            group,
            include_frozen=False,
        )
    ]
    nomination_rows = group.db.conn.execute(
        """
        SELECT user_id
        FROM community_nominations
        WHERE term_id=?
        ORDER BY created_at, user_id
        """,
        (int(term["term_id"]),),
    ).fetchall()
    candidates = list(
        dict.fromkeys(
            current_admins + [int(row[0]) for row in nomination_rows]
        )
    )
    if not candidates:
        return None
    now = time.time()
    with group.db.conn:
        cursor = group.db.conn.execute(
            """
            INSERT INTO community_elections (
                term_id, status, starts_at, ends_at
            ) VALUES (?, 'voting', ?, ?)
            """,
            (
                int(term["term_id"]),
                now,
                now + COMMUNITY_ELECTION_SECONDS,
            ),
        )
        election_id = int(cursor.lastrowid)
        for position, user_id in enumerate(candidates, 1):
            group.db.conn.execute(
                """
                INSERT INTO community_election_candidates (
                    election_id, user_id, position
                ) VALUES (?, ?, ?)
                """,
                (election_id, int(user_id), position),
            )
        group.db.conn.execute(
            """
            UPDATE community_terms
            SET status='election', review_ends_at=NULL
            WHERE term_id=?
            """,
            (int(term["term_id"]),),
        )
    election = {
        "election_id": election_id,
        "ends_at": now + COMMUNITY_ELECTION_SECONDS,
    }
    _register_election_private_vote(group, election)
    lines = [
        "🗳️ 管理员换届选举已开始，投票持续 24 小时。",
        "请私聊雪豹发送“投票 序号”：",
    ]
    for index, user_id in enumerate(candidates, 1):
        lines.append(f"{index}. QQ {user_id}")
    lines.append(
        f"至少 {await support_threshold(bot, group)} 人参与才有效。"
    )
    await group.send_msg("\n".join(lines))
    return election_id


def _active_admin_dispute(group, user_id: int) -> Optional[dict[str, Any]]:
    term = get_current_community_term(group)
    if not term:
        return None
    row = group.db.conn.execute(
        """
        SELECT d.dispute_id, d.admin_id, d.status, d.ends_at
        FROM community_disputes d
        WHERE d.term_id=? AND d.admin_id=? AND d.status='active'
        ORDER BY d.dispute_id DESC
        LIMIT 1
        """,
        (int(term["term_id"]), int(user_id)),
    ).fetchone()
    if row is None:
        return None
    return {
        "dispute_id": int(row[0]),
        "admin_id": int(row[1]),
        "status": str(row[2]),
        "ends_at": float(row[3]),
    }


def _set_admin_status(
    group,
    term_id: int,
    user_id: int,
    status: str,
    *,
    dispute_ends_at=None,
) -> None:
    with group.db.conn:
        group.db.conn.execute(
            """
            UPDATE community_admins
            SET status=?, dispute_ends_at=?, updated_at=CURRENT_TIMESTAMP
            WHERE term_id=? AND user_id=?
            """,
            (
                str(status),
                dispute_ends_at,
                int(term_id),
                int(user_id),
            ),
        )


async def perform_community_admin_action(
    bot,
    group,
    *,
    admin_id: int,
    target_id: int,
    action_type: str,
    duration_seconds: int = 0,
) -> tuple[bool, str]:
    if not await bot_is_group_owner(bot, group):
        return False, "该治理功能仅在雪豹为群主的群生效。"
    term = await ensure_community_term(bot, group)
    if not is_effective_community_admin(group, admin_id):
        admin_record = group.db.conn.execute(
            """
            SELECT status
            FROM community_admins
            WHERE term_id=? AND user_id=?
            """,
            (int(term["term_id"]), int(admin_id)),
        ).fetchone()
        if admin_record and admin_record[0] == "frozen":
            _set_admin_status(
                group,
                int(term["term_id"]),
                int(admin_id),
                "temporary_revoked",
            )
            return False, "争议期内再次尝试使用权力，已临时撤销管理员职务。"
        if admin_record and admin_record[0] == "temporary_revoked":
            return False, "管理员职务已被临时撤销，等待争议表决恢复。"
        return False, "你当前不是有效管理员。"

    if action_type == "kick" and term["status"] == "election":
        return False, "换届投票期间管理员不能踢人。"
    if action_type == "kick":
        try:
            await group.kick(int(target_id))
        except Exception:
            return False, "放逐失败，请确认雪豹拥有管理员权限。"
    elif action_type == "mute":
        duration_seconds = int(duration_seconds)
        if duration_seconds <= 0:
            return False, "禁言时长必须大于 0 秒。"
        try:
            await group.ban(int(target_id), duration_seconds)
        except Exception:
            return False, "禁言失败，请确认雪豹拥有管理员权限。"
    else:
        return False, "不支持的管理员动作。"

    dangerous = (
        action_type == "kick"
        or (
            action_type == "mute"
            and duration_seconds > COMMUNITY_LONG_MUTE_SECONDS
        )
    )
    if dangerous:
        dispute_ends_at = time.time() + COMMUNITY_DISPUTE_SECONDS
        with group.db.conn:
            group.db.conn.execute(
                """
                INSERT INTO community_disputes (
                    term_id, admin_id, action_type, target_id,
                    duration_seconds, ends_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    int(term["term_id"]),
                    int(admin_id),
                    action_type,
                    int(target_id),
                    int(duration_seconds),
                    dispute_ends_at,
                ),
            )
        _set_admin_status(
            group,
            int(term["term_id"]),
            int(admin_id),
            "frozen",
            dispute_ends_at=dispute_ends_at,
        )
        await group.send_msg(
            f"⚠️ 管理员已执行危险操作，进入 1 小时争议期。"
            f"\n争议期内管理员权力冻结；群友可私聊雪豹发送“支持结束争议”。"
        )
    return True, "管理员操作已执行"


async def support_end_dispute(
    bot,
    group,
    *,
    user_id: int,
) -> str:
    term = get_current_community_term(group)
    if not term:
        return "当前没有进行中的争议。"
    row = group.db.conn.execute(
        """
        SELECT dispute_id, admin_id
        FROM community_disputes
        WHERE term_id=? AND status='active'
        ORDER BY dispute_id DESC
        LIMIT 1
        """,
        (int(term["term_id"]),),
    ).fetchone()
    if row is None:
        return "当前没有进行中的争议。"
    dispute_id, admin_id = int(row[0]), int(row[1])
    with group.db.conn:
        group.db.conn.execute(
            """
            INSERT OR IGNORE INTO community_dispute_supporters (
                dispute_id, user_id
            ) VALUES (?, ?)
            """,
            (dispute_id, int(user_id)),
        )
        count = group.db.conn.execute(
            """
            SELECT COUNT(*)
            FROM community_dispute_supporters
            WHERE dispute_id=?
            """,
            (dispute_id,),
        ).fetchone()[0]
    threshold = await support_threshold(bot, group)
    if int(count) >= threshold:
        _resolve_dispute(group, dispute_id, term["term_id"], admin_id)
        return "争议已提前结束，管理员权力恢复。"
    return f"已支持结束争议：{count}/{threshold}。"


def _resolve_dispute(
    group,
    dispute_id: int,
    term_id: int,
    admin_id: int,
) -> None:
    with group.db.conn:
        group.db.conn.execute(
            """
            UPDATE community_disputes
            SET status='confirmed', resolved_at=CURRENT_TIMESTAMP
            WHERE dispute_id=? AND status='active'
            """,
            (int(dispute_id),),
        )
        group.db.conn.execute(
            """
            UPDATE community_admins
            SET status='active', dispute_ends_at=NULL,
                updated_at=CURRENT_TIMESTAMP
            WHERE term_id=? AND user_id=?
            """,
            (int(term_id), int(admin_id)),
        )


async def _finish_community_election(
    bot,
    group,
    term: dict[str, Any],
    election: dict[str, Any],
) -> None:
    election_id = int(election["election_id"])
    ballots = group.db.conn.execute(
        """
        SELECT c.user_id, COUNT(b.voter_id) AS votes
        FROM community_election_candidates c
        LEFT JOIN community_election_ballots b
          ON b.election_id=c.election_id
         AND b.candidate_id=c.user_id
        WHERE c.election_id=?
        GROUP BY c.user_id, c.position
        ORDER BY votes DESC, c.position
        """,
        (election_id,),
    ).fetchall()
    voter_count = int(
        group.db.conn.execute(
            """
            SELECT COUNT(*)
            FROM community_election_ballots
            WHERE election_id=?
            """,
            (election_id,),
        ).fetchone()[0]
    )
    threshold = await support_threshold(bot, group)
    now = time.time()
    if voter_count < threshold:
        with group.db.conn:
            group.db.conn.execute(
                """
                UPDATE community_elections
                SET status='cancelled', finished_at=CURRENT_TIMESTAMP
                WHERE election_id=?
                """,
                (election_id,),
            )
            group.db.conn.execute(
                """
                UPDATE community_terms
                SET status='active', ends_at=?
                WHERE term_id=?
                """,
                (
                    now + COMMUNITY_ELECTION_COOLDOWN_SECONDS,
                    int(term["term_id"]),
                ),
            )
        unregister_private_vote(
            f"community-election:{group.group_id}:{election_id}"
        )
        await group.send_msg(
            f"管理员换届投票人数不足 {threshold}，本次换届取消，"
            "7 天内不会再次发起。"
        )
        return

    winners = [int(row[0]) for row in ballots[:COMMUNITY_ADMIN_SEATS]]
    if not winners:
        return
    with group.db.conn:
        group.db.conn.execute(
            """
            UPDATE community_elections
            SET status='finished', finished_at=CURRENT_TIMESTAMP
            WHERE election_id=?
            """,
            (election_id,),
        )
        group.db.conn.execute(
            """
            UPDATE community_terms SET status='ended'
            WHERE term_id=?
            """,
            (int(term["term_id"]),),
        )
        cursor = group.db.conn.execute(
            """
            INSERT INTO community_terms (
                status, started_at, ends_at
            ) VALUES ('active', ?, ?)
            """,
            (now, now + COMMUNITY_TERM_SECONDS),
        )
        new_term_id = int(cursor.lastrowid)
        for seat, user_id in enumerate(winners, 1):
            _insert_admin(group, new_term_id, user_id, seat)
    unregister_private_vote(
        f"community-election:{group.group_id}:{election_id}"
    )
    await _sync_platform_admins(bot, group, winners)
    await group.send_msg(
        "✅ 新一届雪豹管理员已产生："
        + "、".join(f"QQ {user_id}" for user_id in winners)
    )


async def _sync_platform_admins(
    bot,
    group,
    winners: list[int],
) -> None:
    try:
        bot_info = await bot.get_group_member_info(
            group_id=group.group_id,
            user_id=group.self_id,
        )
    except Exception:
        return
    if str((bot_info or {}).get("role") or "").lower() != "owner":
        await group.send_msg(
            "雪豹不是平台群主，无法自动同步 QQ 管理员。"
            "请平台群主按选举结果调整管理员。"
        )
        return
    try:
        members = await bot.get_group_member_list(
            group_id=group.group_id
        )
    except Exception:
        return
    for member in members or []:
        user_id = int(member.get("user_id") or 0)
        role = str(member.get("role") or "").lower()
        if (
            user_id > 0
            and user_id != int(group.self_id)
            and role == "admin"
            and user_id not in winners
        ):
            try:
                await group.set_group_admin(user_id, False)
            except Exception:
                pass
    for user_id in winners:
        try:
            await group.set_group_admin(int(user_id), True)
        except Exception:
            pass


async def tick_community_governance(bot, group) -> None:
    if not await bot_is_group_owner(bot, group):
        return
    term = await ensure_community_term(bot, group)
    now = time.time()
    if term["status"] == "active" and now >= float(term["ends_at"]):
        review_ends_at = now + COMMUNITY_REVIEW_SECONDS
        with group.db.conn:
            group.db.conn.execute(
                """
                UPDATE community_terms
                SET status='review', review_ends_at=?
                WHERE term_id=?
                """,
                (review_ends_at, int(term["term_id"])),
            )
        threshold = await support_threshold(bot, group)
        await group.send_msg(
            "🗳️ 本届管理员任期已满。"
            f"达到 {threshold} 名群友私聊雪豹发送“支持换届”后，"
            "将开启 24 小时管理员选举。"
        )
        return

    if (
        term["status"] == "review"
        and term.get("review_ends_at")
        and now >= float(term["review_ends_at"])
    ):
        with group.db.conn:
            group.db.conn.execute(
                """
                UPDATE community_terms
                SET status='active', ends_at=?
                WHERE term_id=?
                """,
                (
                    now + COMMUNITY_ELECTION_COOLDOWN_SECONDS,
                    int(term["term_id"]),
                ),
            )
        await group.send_msg(
            "换届支持人数不足，本届管理员继续履职，7 天后才会再次征询。"
        )

    election = group.db.conn.execute(
        """
        SELECT election_id, ends_at
        FROM community_elections
        WHERE term_id=? AND status='voting'
        ORDER BY election_id DESC
        LIMIT 1
        """,
        (int(term["term_id"]),),
    ).fetchone()
    if election:
        election_data = {
            "election_id": int(election[0]),
            "ends_at": float(election[1]),
        }
        _register_election_private_vote(group, election_data)
        if now >= election_data["ends_at"]:
            await _finish_community_election(
                bot,
                group,
                term,
                election_data,
            )

    active_disputes = group.db.conn.execute(
        """
        SELECT dispute_id, admin_id, term_id
        FROM community_disputes
        WHERE status='active' AND ends_at <= ?
        """,
        (now,),
    ).fetchall()
    for dispute_id, admin_id, term_id in active_disputes:
        _resolve_dispute(
            group,
            int(dispute_id),
            int(term_id),
            int(admin_id),
        )
def format_community_status(group) -> str:
    term = get_current_community_term(group)
    if not term:
        return "群治理尚未初始化。"
    admins = get_community_admins(group)
    status_labels = {
        "active": "履职中",
        "frozen": "争议冻结",
        "temporary_revoked": "临时撤职",
    }
    lines = ["群管理："]
    if admins:
        for admin in admins:
            title = reputation_title(
                group.db.get_balance(
                    user_id=admin["user_id"],
                    currency="honor",
                )
            )
            lines.append(
                f"{admin['seat']}. QQ {admin['user_id']} "
                f"[{status_labels.get(admin['status'], admin['status'])}]"
                f"（{title}）"
            )
    else:
        lines.append("当前暂无管理员。")
    if term["status"] == "active":
        remaining = max(0, int(float(term["ends_at"]) - time.time()))
        lines.append(f"本届剩余：{math.ceil(remaining / 86400)} 天")
    elif term["status"] == "review":
        lines.append("当前处于换届意见征集期。")
    elif term["status"] == "election":
        lines.append("当前正在举行管理员换届选举。")
    lines.append("换届支持、选举投票和争议表决请私聊雪豹完成。")
    return "\n".join(lines)


def compact_rules_text() -> str:
    return (
        "雪豹群简明规则\n"
        "1. 每届 3 名管理员，任期 30 天。\n"
        "2. 管理员负责入群审核、功能开关和不超过 24 小时的禁言。\n"
        "3. 放逐和超过 24 小时的禁言会进入 1 小时争议期。\n"
        "4. 换届投票 24 小时；普通议题和争议表决 1 小时。\n"
        "5. 群议题、换届和争议支持请私聊雪豹表决。\n"
        "6. 禁言不影响私聊投票。\n"
        "7. 修改群名、群头像、解散群聊、转让群主和雪豹自行退群永久禁止。\n"
        "8. 声望来自有效邀请和议题参与；5 可提出议题，20 可竞选管理员。"
    )


async def handle_private_community_support(
    bot,
    event,
    groups,
) -> bool:
    text = event.get_message().extract_plain_text().strip()
    match = re.fullmatch(
        r"(支持换届|支持结束争议)(?:\s+(\d{5,12}))?",
        text,
    )
    if not match:
        return False
    support_type = match.group(1)
    requested_group_id = int(match.group(2) or 0)
    candidates = []
    for group in groups:
        if requested_group_id and group.group_id != requested_group_id:
            continue
        if not await is_group_member(bot, group.group_id, event.user_id):
            continue
        if not await bot_is_group_owner(bot, group):
            continue
        if support_type == "支持换届":
            term = get_current_community_term(group)
            if term and term["status"] == "review":
                candidates.append(group)
        else:
            term = get_current_community_term(group)
            if term and group.db.conn.execute(
                """
                SELECT 1 FROM community_disputes
                WHERE term_id=? AND status='active'
                LIMIT 1
                """,
                (int(term["term_id"]),),
            ).fetchone():
                candidates.append(group)
    if not candidates:
        return False
    if len(candidates) > 1:
        await bot.send_private_msg(
            user_id=event.user_id,
            message=(
                f"你有多个群正在进行该表决，请发送"
                f"“{support_type} 群号”。"
            ),
        )
        return True
    group = candidates[0]
    from src.support.authorization import offer
    original = get_current_community_term(group)

    async def submit_support():
        current = get_current_community_term(group)
        if (not current or current["term_id"] != original["term_id"]
                or not await is_group_member(bot, group.group_id, event.user_id)
                or not await bot_is_group_owner(bot, group)):
            return {"message": "任期或资格变化，未提交。"}
        if support_type == "支持换届":
            message = await add_term_review_support(
                bot,
                group,
                event.user_id,
            )
        else:
            message = await support_end_dispute(
                bot,
                group,
                user_id=event.user_id,
            )
        return {"message": f"【{group.group_id}】{message}"}

    await offer(bot, event, support_type, f"群 {group.group_id} · 任期 {original['term_id']}", submit_support)
    return True


__all__ = [
    "COMMUNITY_ADMIN_SEATS",
    "COMMUNITY_DISPUTE_SECONDS",
    "COMMUNITY_ELECTION_SECONDS",
    "COMMUNITY_LONG_MUTE_SECONDS",
    "COMMUNITY_TERM_SECONDS",
    "add_term_review_support",
    "ensure_community_term",
    "compact_rules_text",
    "format_community_status",
    "get_community_admins",
    "get_current_community_term",
    "bot_is_group_owner",
    "handle_private_community_support",
    "is_effective_community_admin",
    "perform_community_admin_action",
    "register_community_candidate",
    "start_community_election",
    "support_end_dispute",
    "tick_community_governance",
]
