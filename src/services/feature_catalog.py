"""面向群友的统一功能目录：菜单、开关和实际调用共用。"""

from dataclasses import dataclass
import re

from src.support.core import Services


@dataclass(frozen=True)
class Feature:
    key: str
    title: str
    example: str
    category: str
    service: Services
    actions: tuple = ()


FEATURES = (
    Feature('music', '点歌', '放一首晴天', '音乐创作', Services.Multincm),
    Feature('song_file', '下载歌曲', '下载歌曲 1901371647', '音乐创作', Services.Multincm, ('upload_song', 'download_song_command')),
    Feature('composition', '作品发布', '上传自己的音乐作品', '音乐创作', Services.Composition),
    Feature('audio2midi', '扒谱', '音频转 MIDI', '音乐创作', Services.Audio2Midi),
    Feature('suno', 'AI 作曲', '帮我写一首歌', '音乐创作', Services.Suno),
    Feature('chat_ai', '和雪豹聊天', '雪豹，今天怎么样', '聊天图像', Services.AI),
    Feature('voice', '语音朗读', '说 你好呀', '聊天图像', Services.AI, ('speak',)),
    Feature('image_analysis', '识图', '看看这张图片', '聊天图像', Services.Vision, ('describe_image_cmd', 'describe_avatar_core', 'describe_image_core', 'describe_video_core')),
    Feature(
        'image_generation',
        '画图',
        '画一只雪豹（每张1积分）',
        '聊天图像',
        Services.Vision,
        ('generate_image_cmd', 'generate_image_core', 'get_image_generation_progress_core'),
    ),
    Feature('emojimix', '表情合成', '把这两个表情合成一下 😭😭', '聊天图像', Services.Emojimix),
    Feature('meme', '制作表情包', '看看有哪些表情包', '聊天图像', Services.Meme),
    Feature('chat', '群聊互动', '聊天互动', '游戏娱乐', Services.Chat),
    Feature('tarot', '塔罗牌', '帮我抽一张牌', '游戏娱乐', Services.Tarot),
    Feature('werewolf', '雪豹杀', '雪豹杀', '游戏娱乐', Services.Werewolf),
    Feature('math_game', '24 点', '24点', '游戏娱乐', Services.MathGame),
    Feature('turtle_soup', '海龟汤', '海龟汤', '游戏娱乐', Services.TurtleSoup),
    Feature('farm', '农场', '/我的农场', '游戏娱乐', Services.Farm, ('farm_menu', 'query_farm_core')),
    Feature('who_is_spy', '谁是卧底', '谁是卧底', '游戏娱乐', Services.WhoIsSpy, ('start_who_is_spy', 'start_spy_core')),
    Feature('logic_bingo', '逻辑Bingo', '逻辑Bingo', '游戏娱乐', Services.LogicBingo, ('start_bingo', 'start_bingo_core')),
    Feature(
        'wordle_handle',
        '汉字 Wordle',
        '猜成语',
        '游戏娱乐',
        Services.Wordle,
        ('chinese_wordle', 'start_chinese_wordle_core', 'show_chinese_wordle_help_core'),
    ),
    Feature(
        'wordle_en',
        '英语 Wordle',
        '英语Wordle 开始 5',
        '游戏娱乐',
        Services.Wordle,
        ('english_wordle', 'start_english_wordle_core', 'show_english_wordle_help_core'),
    ),
    Feature('whateat', '吃喝推荐', '今天吃什么', '游戏娱乐', Services.Whateat),
    Feature('info', '群与成员信息', '查看群信息', '群聊记录', Services.Info),
    Feature('sign_in', '签到与积分', '签到', '群聊记录', Services.SignIn),
    Feature('wordcloud', '群聊词云', '今日词云', '群聊记录', Services.Wordcloud),
    Feature('dialectlist', '发言排行', '今日B话榜', '群聊记录', Services.Dialectlist),
    Feature('schedule', '定时任务', '两分钟后放一首晴天', '实用订阅', Services.Schedule),
    Feature('reminder', '提醒', '十分钟后提醒我休息', '实用订阅', Services.Reminder),
    Feature('bison', '动态订阅', '订阅动态', '实用订阅', Services.Bison),
    Feature(
        'resolver',
        'B站与链接解析',
        '/B站搜索 雪豹 纪录片',
        '实用订阅',
        Services.Resolver,
    ),
    Feature('file', '群文件管理', '查看群文件', '群管理与活动', Services.File),
    Feature('request', '入群管理', '管理员管理入群申请', '群管理与活动', Services.Request),
    Feature(
        'vote',
        '群议题与治理',
        '/群管理',
        '群管理与活动',
        Services.Vote,
    ),
    Feature('title', '群头衔', '设置头衔', '群管理与活动', Services.Title),
    Feature('activity', '群活动', '查看群活动', '群管理与活动', Services.Activity),
)
CATEGORIES = tuple(dict.fromkeys(item.category for item in FEATURES))
COMMON_FEATURES = ('music', 'emojimix', 'tarot')
PROTECTED_FEATURE_KEYS = ('vote', 'request')


def feature_for_action(service_type, action):
    choices = [item for item in FEATURES if item.service == service_type]
    if len(choices) == 1:
        return choices[0]
    exact = next((item for item in choices if action in item.actions), None)
    return exact or next((item for item in choices if not item.actions), None)


def feature_for_tool(tool):
    if not getattr(tool, 'service_type', None):
        return None
    from src.support.core import service_bridge
    meta = service_bridge._service_tools.get(tool.name)
    if meta is None:
        return None
    return feature_for_action(Services(meta.service_type), meta.method_name)


def feature_enabled(group, feature, manager):
    if feature.key in PROTECTED_FEATURE_KEYS:
        return True
    db = getattr(group, 'db', None)
    if db is None:
        return True
    get_service_config = getattr(db, 'get_service_config', None)
    config = (
        get_service_config(feature.service.value) or {}
        if callable(get_service_config)
        else {}
    )
    cls = getattr(manager, '_service_classes', {}).get(feature.service)
    parent = config.get('enabled', getattr(cls, 'default_config', {}).get('enabled', False))
    get_state_entry = getattr(db, 'get_service_state_entry', None)
    value = (
        get_state_entry(feature.service.value, 'features', feature.key)
        if callable(get_state_entry)
        else None
    )
    if value is None:
        flags = config.get('feature_flags') or {}
        value = any(flags.get(action, True) for action in feature.actions) if feature.actions else True
    if not bool(parent and value):
        return False
    from .feature_hierarchy import category_enabled

    return category_enabled(group, feature.category)


def feature_status(group, feature, manager):
    from .feature_hierarchy import category_enabled

    category_ready = category_enabled(group, feature.category)
    enabled = feature_enabled(group, feature, manager)
    dependency = feature.service in manager._service_classes
    health = group.db.get_service_state_entry(feature.service.value, 'feature_health', feature.key) or {}
    return dict(enabled=enabled, dependency_ready=dependency, health=health.get('status', 'unknown'),
                fault=str(health.get('fault') or ''),
                label='依赖未就绪' if not dependency else ('上级未开启' if not category_ready else ('未开启' if not enabled else ('已知故障' if health.get('status') == 'failed' else '已开启'))))


async def set_feature_enabled(group, feature, enabled, manager, *, self_id=None):
    if feature.service not in manager._service_classes:
        return False, '依赖未就绪，暂时无法开启。'
    service = await manager.get_service(group.group_id, feature.service, self_id=self_id)
    siblings = [item for item in FEATURES if item.service == feature.service]
    states = {item.key: feature_enabled(group, item, manager) for item in siblings}
    states[feature.key] = bool(enabled)
    if enabled and not service.enabled:
        if not await service.toggle_service(True, check_admin=service.enable_requires_bot_admin, notify=False):
            return False, '未能开启，请确认雪豹拥有所需群权限。'
    if not enabled and service.enabled and not any(states.values()):
        if not await service.toggle_service(False, check_admin=service.disable_requires_bot_admin, notify=False):
            return False, '未能关闭，请确认雪豹拥有所需群权限。'
    # 迁移同一能力的旧子开关，之后只保留目录里的一个用户开关。
    for command in manager.get_service_commands(feature.service):
        if feature_for_action(feature.service, command.handler_name) == feature:
            service.set_feature_enabled(command.handler_name, bool(enabled))
    for item in siblings:
        group.db.upsert_service_state_entry(item.service.value, 'features', item.key, states[item.key])
    return True, f'{feature.title}已{"开启" if enabled else "关闭"}。'


def record_feature_health(group, feature, *, success, error=''):
    # 权限、积分或用户参数问题不能被误标成整个服务故障。
    if not success and any(word in str(error) for word in ('权限', '积分', '未开启', '未提供', '未找到', '参数', '不支持', '无效')):
        return
    group.db.upsert_service_state_entry(feature.service.value, 'feature_health', feature.key,
                                       {'status': 'ok' if success else 'failed', 'fault': '' if success else '暂时无法完成，请稍后再试'})


def is_menu_question(text):
    value = re.sub(r'[\s，,。.!！?？~～呀啊呢嘛吧喵]', '', str(text or ''))
    value = re.sub(r'^(?:雪豹|小雪豹|笑天豹|请问|请|你好|你|您)+', '', value)
    return value in {'有什么功能', '有哪些功能', '会什么', '能做什么', '能干什么', '功能', '功能菜单', '功能列表', '菜单', '群服务', '都有哪些功能', '可以做什么', '有什么用'}


def register_menu_tool():
    from .operations import register_operations
    register_operations()
    from src.support.core import ToolDefinition, tool_registry
    async def show(arguments, context):
        from src.services.registry import service_manager
        from src.services.menu_navigation import open_service_navigation
        manager = context.get('service_manager') or service_manager
        origin = context.get('event')
        if not getattr(origin, 'group_id', None):
            return {'success': False, 'message': '请在群里打开功能菜单。'}
        sent = await open_service_navigation(manager, origin, context.get('matcher'), detach=True)
        return {'success': bool(sent), 'message': '功能菜单已发送' if sent else '菜单暂时无法打开', 'delivered': bool(sent), 'terminal': bool(sent)}
    tool_registry.register(ToolDefinition(name='show_feature_menu', description='用户询问雪豹有哪些功能、会什么、能做什么时必须打开真实功能菜单，禁止自行编造介绍。', parameters={'type': 'object', 'properties': {}, 'required': []}, handler=show, category='menu', triggers=['功能菜单', '有哪些功能', '你会什么']))
