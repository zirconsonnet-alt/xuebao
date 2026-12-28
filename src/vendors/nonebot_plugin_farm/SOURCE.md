# 上游来源

- 项目：`Shu-Ying/nonebot_plugin_farm`
- 版本：`2.0.6`
- 来源包：`nonebot_plugin_farm-2.0.6-py3-none-any.whl`
- 许可证：GPL-3.0-or-later，见 `LICENSE`
- 素材与字体说明：见 `ASSET-NOTICE.md` 和 `_vendor/farm_render/data/`

雪豹接入修改：

- 根 `__init__.py` 不再注册上游 NoneBot 命令。
- 关闭虫害事件生成和减产，并在下一次生长推进时清除已有虫害状态。
- 偷菜和虫害命令不由雪豹服务入口暴露。
- 使用共享资源和数据库运行时，通过包含群号的 Identity 隔离每个群的农场。
