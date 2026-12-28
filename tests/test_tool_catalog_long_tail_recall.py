"""139 条通用原话的分层工具目录长尾召回回归。"""

import asyncio
import re
from pathlib import Path
import sys

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DOCS = Path(__file__).resolve().parents[1] / "docs" / "planning-artifacts"
MATRIX_PATH = DOCS / "natural-language-command-matrix-20261226.md"
MATRIX = MATRIX_PATH.read_text(encoding="utf-8")
ROWS = [
    [cell.strip() for cell in line.strip("|").split("|")]
    for line in MATRIX.splitlines()
    if re.match(r"\| \d+ \|", line)
]
UNIVERSAL = {
    int(row[0]): row[4]
    for row in ROWS
    if row[3] == "通用"
}

NATIVE = ("discover_operations", "perform_operation")

# 目标来自原矩阵的指令语义、工具说明及现有直接绑定；通用服务动作没有专用工具时，
# 必须能同时召回 discover_operations 与 perform_operation 才能完成下一步办理。
EXPECTED_TOOLS = {
    1: NATIVE,
    2: ("file_organize_files",),
    3: ("file_arrange_files",),
    4: NATIVE,
    5: NATIVE,
    6: NATIVE,
    7: NATIVE,
    8: NATIVE,
    9: NATIVE,
    10: NATIVE,
    11: NATIVE,
    12: NATIVE,
    13: NATIVE,
    15: NATIVE,
    16: NATIVE,
    17: ("vote_start_topic_vote",),
    25: NATIVE,
    26: ("vote_show_reputation",),
    27: NATIVE,
    28: ("vote_show_community_governance",),
    29: NATIVE,
    30: NATIVE,
    31: NATIVE,
    32: ("vote_community_admin_mute",),
    33: ("vote_community_admin_kick",),
    70: NATIVE,
    71: NATIVE,
    72: NATIVE,
    73: NATIVE,
    74: NATIVE,
    75: NATIVE,
    76: NATIVE,
    77: NATIVE,
    78: NATIVE,
    79: ("create_reminder",),
    80: ("list_reminders",),
    81: ("cancel_scheduled_tool_job",),
    82: ("manage_reminder",),
    83: ("wordcloud_wordcloud_today",),
    84: ("wordcloud_wordcloud_yesterday",),
    85: ("wordcloud_wordcloud_this_week",),
    86: ("wordcloud_wordcloud_last_week",),
    87: ("wordcloud_wordcloud_this_month",),
    88: ("wordcloud_wordcloud_last_month",),
    89: ("wordcloud_wordcloud_year",),
    90: ("wordcloud_wordcloud_history",),
    91: NATIVE,
    92: NATIVE,
    95: NATIVE,
    96: NATIVE,
    97: NATIVE,
    98: ("dialectlist_rank_today",),
    99: ("dialectlist_rank_yesterday",),
    100: ("dialectlist_rank_this_week",),
    101: ("dialectlist_rank_last_week",),
    102: ("dialectlist_rank_this_month",),
    103: ("dialectlist_rank_last_month",),
    104: ("dialectlist_rank_year",),
    105: ("dialectlist_rank_history",),
    106: ("dialectlist_rank",),
    107: ("dialectlist_kkb",),
    108: NATIVE,
    109: NATIVE,
    110: NATIVE,
    111: ("ai_reset_conversation",),
    113: NATIVE,
    114: NATIVE,
    115: NATIVE,
    116: NATIVE,
    117: NATIVE,
    118: NATIVE,
    119: NATIVE,
    120: NATIVE,
    121: NATIVE,
    122: NATIVE,
    123: NATIVE,
    124: ("draw_tarot_card",),
    125: ("tarot_fortune",),
    126: ("tarot_reading",),
    127: ("draw_tarot_card",),
    128: ("list_memes",),
    129: ("search_memes",),
    130: NATIVE,
    131: NATIVE,
    132: ("search_memes",),
    133: ("save_meme",),
    134: NATIVE,
    135: ("send_meme",),
    136: ("generate_meme",),
    137: NATIVE,
    138: ("describe_image",),
    139: ("generate_image",),
    140: NATIVE,
    141: NATIVE,
    142: NATIVE,
    143: NATIVE,
    144: ("start_werewolf_game",),
    145: ("start_math24_game",),
    148: ("start_turtle_soup",),
    149: ("reminder_set_target_user",),
    150: ("reminder_show_reminder_status",),
    151: ("reminder_solve_problem",),
    152: ("reminder_edit_reminder_tasks",),
    153: ("reminder_collect_task",),
    154: ("reminder_view_task",),
    155: ("reminder_save_goal",),
    160: NATIVE,
    161: ("multincm_upload_song",),
    162: ("resolver_search_bilibili_videos",),
    163: ("resolver_download_bilibili_search_result",),
    164: NATIVE,
    165: ("audio2midi_transcribe",),
    166: ("suno_generate_music",),
    167: ("suno_generate_music",),
    168: ("suno_generate_lyrics",),
    169: ("suno_get_limit",),
    170: NATIVE,
    171: NATIVE,
    172: ("query_farm",),
    173: ("query_farm",),
    174: ("query_farm",),
    175: ("query_farm",),
    176: ("plan_farm",),
    177: ("plan_farm",),
    178: ("plan_farm",),
    179: ("plan_farm",),
    180: ("query_farm",),
    181: ("query_farm",),
    182: ("plan_farm",),
    183: ("plan_farm",),
    184: ("plan_farm",),
    185: ("query_farm",),
    186: ("start_who_is_spy",),
    187: NATIVE,
    188: NATIVE,
    189: NATIVE,
    190: ("start_logic_bingo",),
    191: ("start_chinese_wordle",),
    192: ("start_english_wordle",),
}

_BOOTED = False


@pytest.fixture(scope="module", autouse=True)
def _reset_vendor_activation_flags_after_module():
    yield
    import src.services.bison as bison_module
    import src.services.multincm as multincm_module
    import src.services.resolver as resolver_module

    bison_module._RUNTIME_ACTIVATED = False
    multincm_module._RUNTIME_ACTIVATED = False
    resolver_module._RUNTIME_ACTIVATED = False


def _boot():
    global _BOOTED
    if _BOOTED:
        return
    import bot  # noqa: F401
    from src.services import load_internal_services
    from src.services._ai.tool_catalog import ensure_tool_catalog_tools
    from src.support.core import service_bridge

    load_internal_services()
    service_bridge.init_service_tools()
    ensure_tool_catalog_tools()
    _BOOTED = True


def test_long_tail_mapping_covers_exactly_the_139_universal_matrix_rows():
    assert len(ROWS) == 192
    assert len(UNIVERSAL) == 139
    assert set(EXPECTED_TOOLS) == set(UNIVERSAL)


def test_long_tail_targets_are_registered_business_tools_in_catalog_categories():
    _boot()
    from src.services._ai.tool_catalog import TOOL_CATEGORY_MAP
    from src.support.core import tool_registry

    targets = {name for names in EXPECTED_TOOLS.values() for name in names}
    assert targets <= set(tool_registry.tools)
    assert targets <= set(TOOL_CATEGORY_MAP)


def _case_id(number):
    return f"{number:03d}-{UNIVERSAL[number]}"


@pytest.mark.parametrize("number", sorted(UNIVERSAL), ids=_case_id)
def test_universal_phrase_search_recalls_and_loads_expected_tools(number):
    _boot()
    from src.services._ai.tool_catalog import available_names, search_tool_names

    query = UNIVERSAL[number]
    expected = EXPECTED_TOOLS[number]
    names = available_names({})
    matches = search_tool_names(query, names, {}, limit=12)
    recalled = [row["name"] for row in matches]

    missing = set(expected) - set(recalled)
    assert not missing, {
        "row": number,
        "query": query,
        "expected": expected,
        "recalled": recalled,
    }


@pytest.mark.parametrize("number", sorted(UNIVERSAL), ids=_case_id)
def test_universal_phrase_search_handler_loader_exposes_full_schemas(number):
    _boot()
    from src.services._ai.tool_catalog import search_tools_handler
    from src.services._ai.tool_schema import ToolSchemaMixin
    from src.support.core import tool_registry

    query = UNIVERSAL[number]
    expected = set(EXPECTED_TOOLS[number])
    context = {}
    result = asyncio.run(search_tools_handler({"query": query, "limit": 12}, context))
    assert result["success"] is True
    assert expected <= {row["name"] for row in result["data"]["matches"]}, (
        number,
        query,
        expected,
        [row["name"] for row in result["data"]["matches"]],
    )

    schemas = ToolSchemaMixin()._get_openai_tools_schema(
        exclude_categories=[], tools_enable=True, context=context,
    )
    by_name = {item["function"]["name"]: item["function"] for item in schemas}
    for name in expected:
        assert name in by_name, (number, query, name, sorted(by_name))
        assert by_name[name]["parameters"] == tool_registry.get_tool(name).parameters
        assert by_name[name]["parameters"].get("type") == "object"


@pytest.mark.parametrize("number", sorted(UNIVERSAL), ids=_case_id)
def test_universal_phrase_category_open_loads_expected_tools(number):
    _boot()
    from src.services._ai.tool_catalog import (
        TOOL_CATEGORY_MAP,
        open_tool_category_handler,
    )
    from src.services._ai.tool_schema import ToolSchemaMixin
    from src.support.core import tool_registry

    expected = set(EXPECTED_TOOLS[number])
    categories = sorted({TOOL_CATEGORY_MAP[name] for name in expected})
    context = {}
    result = asyncio.run(open_tool_category_handler({"categories": categories}, context))
    assert result["success"] is True
    assert result["data"]["opened"] == categories
    loaded_rows = {row["name"]: row for row in result["data"]["tools"]}
    assert expected <= set(loaded_rows), (
        number,
        categories,
        expected,
        sorted(loaded_rows),
    )
    assert all(loaded_rows[name]["category"] == TOOL_CATEGORY_MAP[name] for name in expected)

    schemas = ToolSchemaMixin()._get_openai_tools_schema(
        exclude_categories=[], tools_enable=True, context=context,
    )
    by_name = {item["function"]["name"]: item["function"] for item in schemas}
    for name in expected:
        assert name in by_name, (number, name, sorted(by_name))
        assert by_name[name]["parameters"] == tool_registry.get_tool(name).parameters
