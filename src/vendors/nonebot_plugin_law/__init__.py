"""投票与群法律相关的 vendored 核心实现。

此包仅保留无副作用的包元信息。业务模块由 services 层按需显式导入。
"""

from nonebot.plugin import PluginMetadata


__help__version__ = "1.0.0"
__help__plugin__name__ = "nonebot_plugin_law"
__usage__ = "群法律与投票运行时由 services 层显式接入。"

__plugin_meta__ = PluginMetadata(
    name="群法律与投票",
    description="群法律治理与投票核心实现",
    usage=__usage__,
    type="application",
    config=None,
    supported_adapters=None,
    extra={"version": __help__version__},
)

__all__ = [
    "__help__plugin__name__",
    "__help__version__",
    "__plugin_meta__",
    "__usage__",
]
