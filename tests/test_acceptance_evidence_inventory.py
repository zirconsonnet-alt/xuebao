from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "planning-artifacts"
DECISIONS = DOCS / "online-feedback-interaction-decisions-20261227.md"
COMMANDS = DOCS / "natural-language-command-matrix-20261226.md"
EXPECTED_BUSINESS_TOOLS = frozenset("""
ai_reset_conversation ask_turtle_soup_host audio2midi_transcribe
bison_list_subscriptions bison_subscribe bison_unsubscribe
cancel_scheduled_tool_job create_reminder describe_image describe_user_avatar
describe_video dialectlist_kkb dialectlist_rank dialectlist_rank_history
dialectlist_rank_last_month dialectlist_rank_last_week
dialectlist_rank_this_month dialectlist_rank_this_week dialectlist_rank_today
dialectlist_rank_year dialectlist_rank_yesterday discover_operations
draw_tarot_card emojimix file_arrange_files file_organize_files find_messages
forget_long_term_memory generate_image generate_meme
get_friend_verification_password get_game_settlement_record get_group_honor
get_group_info get_group_member_list get_image_generation_progress get_user_info
inspect_message_media list_memes list_reminders manage_reminder
multincm_get_song_url multincm_search_song multincm_upload_song
perform_operation plan_farm play_turtle_soup query_farm query_law_docs
recommend_drink recommend_food remember_long_term_memory reminder_collect_task
reminder_edit_reminder_tasks reminder_save_goal reminder_set_target_user
reminder_show_reminder_status reminder_solve_problem reminder_view_task
resolver_download_bilibili_search_result resolver_search_bilibili_videos save_meme
schedule_tool_call search_chat_history search_game_knowledge
search_long_term_memory search_memes send_meme show_chinese_wordle_help
show_english_wordle_help show_feature_help show_feature_menu show_math24_help
show_turtle_soup_help show_werewolf_help start_chinese_wordle start_english_wordle
start_logic_bingo start_math24_game start_turtle_soup start_werewolf_game
start_who_is_spy suno_generate_lyrics suno_generate_music
suno_get_generation_progress suno_get_limit tarot_fortune tarot_reading
update_long_term_memory vote_community_admin_kick vote_community_admin_mute
vote_show_community_governance vote_show_reputation vote_start_topic_vote
wordcloud_wordcloud_history wordcloud_wordcloud_last_month
wordcloud_wordcloud_last_week wordcloud_wordcloud_this_month
wordcloud_wordcloud_this_week wordcloud_wordcloud_today
wordcloud_wordcloud_year wordcloud_wordcloud_yesterday
""".split())
LOCAL_PYTEST_LEVELS = frozenset({"已有基础", "本地实现", "隔离验证"})
MANUAL_EXTERNAL_LEVELS = frozenset({"外部实测", "线上复核"})


def _padded(prefix, count, width=2):
    return {f"{prefix}{index:0{width}d}" for index in range(1, count + 1)}


def test_frozen_documents_have_110_decisions_160_scenarios_and_192_commands():
    decisions_text = DECISIONS.read_text(encoding="utf-8")
    decisions = re.findall(
        r"^\| ((?:B|TA|TB|TC|AR|M|VI|CO)\d{2})(?:\s|\|)",
        decisions_text,
        re.MULTILINE,
    )
    expected_decisions = (
        _padded("B", 18)
        | _padded("TA", 7)
        | _padded("TB", 10)
        | _padded("TC", 3)
        | _padded("AR", 6)
        | _padded("M", 18)
        | _padded("VI", 24)
        | _padded("CO", 24)
    )
    assert len(decisions) == len(set(decisions)) == 110
    assert set(decisions) == expected_decisions

    scenarios = re.findall(r"^\| (R\d{2,3}) \|", decisions_text, re.MULTILINE)
    expected_scenarios = (
        _padded("R", 99)
        | {f"R{index:03d}" for index in range(100, 161)}
    )
    assert len(scenarios) == len(set(scenarios)) == 160
    assert set(scenarios) == expected_scenarios

    commands_text = COMMANDS.read_text(encoding="utf-8")
    commands = re.findall(r"^\| (\d+) \|", commands_text, re.MULTILINE)
    assert commands == [str(index) for index in range(1, 193)]
    assert len(commands) == len(set(commands)) == 192


def test_pytest_levels_cannot_be_promoted_to_external_or_online_evidence():
    decisions_text = DECISIONS.read_text(encoding="utf-8")
    assert LOCAL_PYTEST_LEVELS <= {
        "已有基础",
        "本地实现",
        "隔离验证",
        "外部实测",
        "线上复核",
    }
    assert LOCAL_PYTEST_LEVELS.isdisjoint(MANUAL_EXTERNAL_LEVELS)
    for level in LOCAL_PYTEST_LEVELS | MANUAL_EXTERNAL_LEVELS:
        assert level in decisions_text


def test_current_business_tool_inventory_is_exact_unique_and_fully_cataloged():
    import bot  # noqa: F401
    from src.services import load_internal_services
    from src.services._ai.tool_catalog import (
        NAV_TOOL_NAMES,
        TOOL_CATEGORIES,
        TOOL_CATEGORY_MAP,
        ensure_tool_catalog_tools,
    )
    from src.support.core import service_bridge, tool_registry

    load_internal_services()
    service_bridge.init_service_tools()
    ensure_tool_catalog_tools()

    business = set(tool_registry.tools) - set(NAV_TOOL_NAMES) - {"get_current_time"}
    catalog_entries = [name for category in TOOL_CATEGORIES for name in category.tools]
    assert len(catalog_entries) == len(set(catalog_entries))
    assert business == EXPECTED_BUSINESS_TOOLS
    assert len(business) == 102
    assert business == set(TOOL_CATEGORY_MAP)
    assert len(TOOL_CATEGORIES) == 9
    assert all(category.tools for category in TOOL_CATEGORIES)
