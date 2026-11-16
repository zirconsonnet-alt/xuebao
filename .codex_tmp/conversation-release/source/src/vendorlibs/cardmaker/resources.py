"""解析原有卡片资源目录，不用其他图片冒充缺失的专属背景。"""

from pathlib import Path


def resolve_card_resource(filename):
    if not filename:
        return ''
    requested = Path(filename)
    roots = [Path('data/nonebot_plugin_cardmaker'), Path('data/nonebot_plugin_cardmaker/data'),
             Path('data/nonebot_plugin_html_card'), Path('data/nonebot_plugin_html_card/data')]
    candidates = [requested] if requested.is_absolute() else [root / requested for root in roots]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    return str(candidates[0])
