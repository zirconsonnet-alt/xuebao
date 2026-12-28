from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.game_knowledge import search_game_knowledge
from src.services import game_records
from src.services.game_records import _GameRecordStore


def test_game_knowledge_returns_relevant_section_without_side_effect():
    result = search_game_knowledge("werewolf", "费用")
    assert result["success"]
    assert "费用" in result["data"]["content"] or "积分" in result["data"]["content"]


def test_game_record_store_is_scoped_and_expires(tmp_path):
    store = _GameRecordStore(tmp_path / "records.db")
    try:
        store.save(
            record_id="game-1",
            bot_id="99",
            group_id="123",
            game="werewolf",
            payload={"result": {"winner": "好人"}},
            now=100,
        )
        assert store.list(bot_id="99", group_id="123", now=101)[0]["result"]["winner"] == "好人"
        assert store.list(bot_id="99", group_id="456", now=101) == []
        assert store.list(bot_id="99", group_id="123", now=100 + 24 * 3600) == []
    finally:
        store.close()


def test_recent_game_context_keeps_roles_and_compact_result(tmp_path, monkeypatch):
    store = _GameRecordStore(tmp_path / "records.db")
    monkeypatch.setattr(game_records, "_store", store)
    try:
        store.save(
            record_id="werewolf-1",
            bot_id="99",
            group_id="123",
            game="werewolf",
            payload={
                "participants": [
                    {
                        "seat": 3,
                        "name": "唐豪瑟",
                        "role": "牢大(猎人)",
                        "camp": "雪豹阵营",
                        "dead": False,
                        "winner": True,
                    }
                ],
                "result": {"winner": "雪豹阵营"},
                "key_events": ["唐豪瑟（牢大(猎人)）肘击了猎豹人"],
                "details": {"mode": "超级牢大模式", "players": 9},
            },
            now=100,
        )

        context = game_records.build_recent_game_context(
            bot_id="99",
            group_id=123,
            now=101,
        )

        assert context[0]["mode"] == "超级牢大模式"
        assert context[0]["participants"][0]["role"] == "牢大(猎人)"
        assert context[0]["result"]["winner"] == "雪豹阵营"
        assert "肘击" in context[0]["key_events"][0]
    finally:
        store.close()


def test_peek_recent_game_context_is_read_only_scoped_and_compact(tmp_path):
    from src.services.game_records import peek_recent_game_context

    path = tmp_path / "records.db"
    assert peek_recent_game_context(bot_id="99", group_id=123, path=path) == []
    assert not path.exists()
    store = _GameRecordStore(path)
    try:
        store.save(
            record_id="werewolf-readonly",
            bot_id="99",
            group_id="123",
            game="werewolf",
            payload={
                "participants": [{
                    "seat": 1,
                    "name": "群友",
                    "role": "牢大(猎人)",
                    "camp": "雪豹阵营",
                    "winner": True,
                }],
                "result": {"winner": "雪豹阵营"},
                "key_events": ["猎人带走了最后一狼"],
                "details": {"mode": "标准模式", "players": 9},
            },
            now=100,
        )
        record = peek_recent_game_context(
            bot_id="99",
            group_id="123",
            now=101,
            path=path,
        )
        assert record == [{
            "record_id": "werewolf-readonly",
            "game": "werewolf",
            "created_at": "1970-01-01T08:01:40+08:00",
            "mode": "标准模式",
            "player_count": 9,
            "result": {"winner": "雪豹阵营"},
            "participants": [{
                "seat": 1,
                "name": "群友",
                "role": "牢大(猎人)",
                "camp": "雪豹阵营",
                "winner": True,
            }],
            "key_events": ["猎人带走了最后一狼"],
        }]
        assert peek_recent_game_context(
            bot_id="99", group_id="456", now=101, path=path,
        ) == []
        assert peek_recent_game_context(
            bot_id="99", group_id="123", now=100 + 24 * 3600, path=path,
        ) == []
    finally:
        store.close()
