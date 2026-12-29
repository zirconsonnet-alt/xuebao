"""从明确的群聊请求提取业务名和参数。注册表负责定位处理器，业务层负责验权。"""

import re
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Request:
    command: str
    argument: str = ""
    desired: bool | None = None
    tool: str = ""


@dataclass(frozen=True)
class TextClassification:
    request: Request | None = None
    functional: bool = False


@dataclass(frozen=True)
class RequestSubmission:
    raw: str
    text: str
    request: Request | None = None
    functional: bool = False


_PARTICIPATION_MEDIA_LABELS = {
    "image": "图片",
    "video": "视频",
    "music": "音乐卡片",
    "record": "语音",
}


def participation_already_recorded(bot_id, scope_type, scope_id, message_id):
    """同一平台消息只允许形成一条待总结的参与事实。"""
    if not message_id:
        return False
    try:
        from ._memory.runtime import get_memory_db

        rows = get_memory_db().get_summary_inputs(
            str(bot_id),
            str(scope_type),
            str(scope_id),
            limit=200,
        )
    except Exception:
        return False
    target = str(message_id)
    return any(str(row.get("message_id") or "") == target for row in rows)


def record_participation_once(assistant, *, text, reply, message_id=0, user_id=None):
    """按消息 ID 幂等记录一次真实交付，兼容独立原生入口与 AI 回复收尾。"""
    if not str(reply or "").strip():
        return False
    from ._memory.runtime import assistant_bot_id, record_participation

    bot_id = assistant_bot_id(assistant)
    scope_type = "group" if getattr(assistant, "server_type", "") == "group" else "private"
    scope_id = str(getattr(assistant, "server_id", "default"))
    if participation_already_recorded(bot_id, scope_type, scope_id, message_id):
        return True
    record_participation(
        assistant,
        text=text,
        reply=reply,
        message_id=message_id,
        user_id=user_id,
    )
    return True


def delivery_participation_fact(
    result=None,
    deliveries=None,
    *,
    extra_media=(),
    confirmed=False,
):
    """把无最终文本的成功交付记录成事实标签，不伪造助手正文。"""
    rows = list(deliveries or ())
    if not rows and isinstance(result, dict):
        rows = list(result.get("delivery") or ())
    media = []
    has_final_text = False
    has_final_row = False
    for row in rows:
        if not isinstance(row, dict) or row.get("progress"):
            continue
        has_final_row = True
        for kind in row.get("media") or ():
            label = _PARTICIPATION_MEDIA_LABELS.get(str(kind), str(kind))
            if label and label not in media:
                media.append(label)
        if row.get("has_text"):
            has_final_text = True
    for kind in extra_media or ():
        label = _PARTICIPATION_MEDIA_LABELS.get(str(kind), str(kind))
        if label and label not in media:
            media.append(label)
    facts = []
    if media:
        facts.append("媒体=" + "、".join(media))
    if has_final_text:
        facts.append("文字结果")
    if facts:
        return "[交付事实：" + "；".join(facts) + "]"
    if confirmed and (has_final_row or not rows):
        return "[交付事实：已确认交付]"
    return ""


def participation_result_complete(result):
    if not isinstance(result, dict):
        return False
    if result.get("success") is False or result.get("status") is False:
        return False
    if any(result.get(key) for key in (
        "pending",
        "waiting_confirmation",
        "partial",
        "parameter_error",
        "not_submitted",
    )):
        return False
    if (
        result.get("success") is not True
        and result.get("status") is not True
        and result.get("delivered") is not True
    ):
        return False
    return True


# 这些入口只打开对应服务页，不直接调用各服务早期的独立设置流程。
SERVICE_PAGES = {
    "文件服务": "群文件|文件管理|文件",
    "入群管理服务": "入群管理|入群审核|入群",
    "活动服务": "群活动|活动管理|活动",
    "聊天互动服务": "互动|聊天互动",
    "作品发布服务": "发布作品|作品发布",
    "定时服务": "定时|定时任务|定时提醒",
    "B话榜服务": "B话榜",
    "Emoji合成服务": "表情合成|Emoji合成",
    "AI助手服务": "AI助手|聊天助手|AI",
    "Bison订阅服务": "Bison|Bison订阅|动态订阅",
    "链接解析服务": "链接解析|网址解析",
}

_PERIODS = {
    "今天": "今日", "今日": "今日", "昨天": "昨日", "昨日": "昨日",
    "这周": "本周", "这星期": "本周", "本周": "本周", "上周": "上周", "上星期": "上周",
    "本月": "本月", "这个月": "本月", "上个月": "上月", "上月": "上月",
    "今年": "年度", "年度": "年度", "历史": "历史", "所有时间": "历史", "全部": "历史",
}
_SWITCHES = {
    "语音回复": "语音开关", "语音": "语音开关", "背景音乐": "BGM开关", "bgm": "BGM开关",
    "工具调用": "工具开关", "工具": "工具开关", "深度思考": "思考模式", "思考模式": "思考模式",
    "聊天限频": "限频开关", "限频": "限频开关",
    "自动表情": "自动表情回复", "自动表情回复": "自动表情回复", "自动贴表情": "自动表情回复",
    "自动点赞": "自动点赞", "自动点赞开关": "自动点赞",
}
# 无参数的明确请求。仅匹配整句，避免从讨论、转述或长消息中截取命令。
_PHRASES = {
    "整理文件": "整理(?:一下)?(?:本群|群里)?的?群?文件|把群文件整理一下",
    "删除重名文件": "(?:删除|清理|删掉)(?:群里的?|群文件里)?(?:同名|重名)(?:的)?文件",
    "修改文件服务背景": "(?:修改|更换|替换)(?:群文件|文件服务)(?:的)?背景(?:图|图片)?",
    "设置欢迎内容": "(?:修改|设置|更换)(?:入群|新人)?欢迎(?:语|词|内容|消息)",
    "创建活动申请": "(?:申请举办|申请创建|提交)(?:一个|一场|新的?)?群?活动(?:申请)?",
    "发起活动": "(?:发起|举办|创建)(?:一个|一场|新的?)?群?活动",
    "我的活动": "我(?:发起|参加|报名|创建)的(?:群)?活动|我的活动(?:列表)?",
    "查看议题": "群(?:里)?(?:有哪(?:些|几个)|当前的?)议题|(?:本群|群里)?的?议题(?:列表|记录)?",
    "声望": "(?:我的?)?(?:群|本群)?声望(?:多少|是多少|有多少)?",
    "佩戴声望头衔": "(?:戴上|换回|换成|佩戴)(?:我的?)?声望头衔",
    "群管理": "(?:本群|群里)?(?:当前的)?管理员(?:名单|列表|任期)|群管理(?:情况|状态)",
    "支持换届": "(?:怎样|怎么|如何)(?:才能)?支持(?:管理员)?换届",
    "竞选管理员": "(?:参加|报名|参与)?竞选(?:本群|群)?管理员",
    "支持结束争议": "(?:怎样|怎么|如何)(?:才能)?支持结束争议",
    "雪豹成就": "我的(?:雪豹)?成就|成就中心|已解锁的成就",
    "卸下成就": "(?:卸下|摘掉|取下)(?:我的?|当前的?)?成就(?:头衔)?",
    "重置点赞列表": "(?:重置|清空)(?:本群|群里)?的?点赞(?:名单|列表|记录)",
    "定时服务": "进入提醒管理",
    "添加定时消息": "(?:新增|添加|创建|设置)(?:一个|一条)?(?:定时消息|定时提醒|文字提醒)",
    "查看定时任务": "(?:本群|我的?|群里)?(?:有哪些|所有的?)?定时(?:任务|消息|提醒)(?:列表|有哪些)?",
    "删除定时任务": "(?:删除|移除|取消)(?:一个|一条)?定时(?:任务|消息|提醒)",
    "切换定时任务": "(?:切换|调整)(?:一个)?定时任务(?:的)?(?:状态|开关)",
    "设置词云形状": "(?:把这张图设为|用这张图做|修改|更换|设置)(?:本群)?词云(?:的)?形状",
    "删除词云形状": "(?:删除|移除|清除)(?:本群)?(?:自定义)?词云(?:的)?形状",
    "词云每日定时发送状态": "(?:每日|每天)?词云(?:的)?定时(?:发送)?状态|每天几点发词云",
    "关闭词云每日定时发送": "(?:关闭|取消|停止)(?:每天|每日)的?(?:定时)?(?:发送|推送)?词云(?:推送)?",
    "B话榜": "(?:本群|群里的?)?B话(?:榜|排行|排行榜)",
    "重置对话": "(?:重置|清空)(?:本群|当前|这段)?(?:的)?(?:对话|聊天上下文)",
    "查看限频": "(?:当前|本群)?(?:的)?(?:聊天)?限频(?:设置|状态|是多少)?|每小时能聊几次",
    "今日运势": "(?:我)?(?:今天|今日)(?:的)?运势(?:如何|怎么样)?|今天运气怎么样",
    "塔罗占卜": "(?:做|来|进行)(?:个|一次)?塔罗(?:牌)?占卜",
    "表情包列表": "(?:可用的?|全部)?(?:表情包|表情)模板(?:列表|有哪些)?|有哪些表情包",
    "表情库": "(?:本群|群里)?(?:的)?(?:表情库|收藏的表情包)",
    "随机表情包": "(?:来|发|给)(?:一个|一张)?随机表情包|随机发(?:一个|一张)表情包",
    "识别图片": "(?:识别|描述|分析|解释)(?:一下)?(?:这张|这幅|引用的|回复的)?(?:图片|照片|图)",
    "签到": "(?:今天)?签(?:个|一下)?到(?:一下)?|打个卡",
    "个人中心": "(?:我(?:的)?)?(?:个人中心|积分余额|余额|积分|签到状态|连续签到天数|等级)(?:还剩多少|有多少|是多少)?",
    "好感度": "(?:我的?)?(?:好感度|签到倍率)(?:是多少|有多少)?",
    "提醒状态": "(?:学习)?提醒(?:服务)?(?:的)?绑定(?:状态|情况|了谁)",
    "问题解决": "(?:开启|进入|打开|启动)(?:学习)?问题(?:诊断|解决)(?:系统)?",
    "日志": "(?:打开|编辑|管理|修改)(?:我的?)?学习日志",
    "下载歌曲": "(?:把)?(?:这首歌|引用的歌曲)(?:上传|保存)到群文件|上传这首歌到群文件",
    "扒谱": "(?:给|把)?(?:这段|这条|引用的)?(?:音频|录音)(?:转成|转换为|转为|转)?(?:MIDI|扒谱)",
    "Suno额度": "(?:我(?:的)?)?Suno(?:的)?(?:剩余)?(?:额度|配额)(?:还剩多少|是多少)?",
    "农场": "(?:进入|打开|去)(?:我的)?农场(?:菜单|主页)?",
    "开通农场": "(?:注册|开通|创建)(?:一个|我的)?农场",
    "我的农场": "我的农场(?:情况|状态)?|农场近况|(?:我(?:的)?(?:农场(?:里|的)?)?)?(?:作物|庄稼|菜)(?:成熟|熟)(?:了没|了吗|没|了么)[？?]?|(?:我的?)?(?:作物|庄稼|菜)还(?:要|有|需)?多久(?:才|能)?(?:成熟|熟)[？?]?",
    "农场地块": "(?:我(?:的)?)?农场(?:的|里)?(?:地块|田地)(?:编号|列表)?",
    "种子商店": "(?:打开|逛逛)?(?:农场的?|农场里的?)?种子(?:商店|商场|店)",
    "收获": "(?:收获|收割|收一下)(?:一下)?(?:农场里)?(?:所有|全部|已经)?(?:成熟的?)?(?:作物|庄稼)",
    "清理枯株": "(?:清理|铲除|清除)(?:农场里)?(?:所有|全部)?(?:枯死的作物|枯萎的作物|枯株)",
    "我的种子": "我的种子(?:库存)?|种子库存|我有哪些种子",
    "我的作物": "我的作物(?:库存)?|作物库存|农场库存|我有哪些作物",
    "开垦农场": "(?:开垦|扩建|扩充)(?:我的?)?农场|再开一块地",
    "农场帮助": "农场(?:怎么用|怎么玩|玩法|说明|帮助)",
    "谁是卧底": "(?:玩|开|来)(?:个|一局|一把)?谁是卧底",
    "报名卧底": "(?:参加|加入|报名)(?:这局|本局)?(?:谁是)?卧底(?:游戏)?",
    "开始卧底": "(?:开始|启动)(?:这局|本局)(?:谁是)?卧底(?:游戏)?",
    "结束卧底": "(?:结束|终止)(?:这局|本局)?(?:谁是)?卧底(?:游戏)?",
    "逻辑Bingo": "(?:玩|开|来)(?:个|一局|一把)?逻辑(?:Bingo|宾果)",
    "汉字Wordle": "(?:玩|开|来)(?:个|一局|一把)?(?:汉字|中文|成语)(?:Wordle|猜词)",
    "英语Wordle": "(?:玩|开|来)(?:个|一局|一把)?(?:英语|英文)(?:Wordle|猜词)",
}


_ARGUMENTS = {
    "设置入群答案": r"(?:把)?入群(?:问题的?)?答案(?:设为|换成|改成|改为)(.+)",
    "审批活动": r"(?:审批|审核)(?:编号为?)?(\d+)号?活动(?:申请)?",
    "通过活动": r"(?:同意|通过)(?:编号为?)?(\d+)号?活动(?:申请)?",
    "我要参加": r"(?:参加|加入)(?:第|编号为?)?(\d+)号?活动",
    "报名活动": r"报名(?:参加)?(?:第|编号为?)?(\d+)号?活动",
    "发起议题": r"(?:发起|新建|提出)(?:一个)?(?:群)?议题[，,:： ]+(.+)",
    "管理员禁言": r"(?:将|把)?(?:成员|他|她)?\s*(\d{5,12})?\s*禁言\s*(\d+(?:秒|分钟|小时|天))[ ，,：:]*(.*)",
    "管理员放逐": r"(?:从本群)?(?:放逐|踢出)(?:成员)?\s*(\d{5,12})?[ ，,：:]*(.*)",
    "设置头衔": r"(?:把)?(?:我的?)?(?:群)?头衔(?:改成|设为|换成|设置成)(.+)",
    "佩戴成就": r"(?:戴上|佩戴|换上)(?:我的?)?成就(?:头衔)?[：: ]*(.+)",
    "设置头衔等级门槛": r"(?:把)?(?:自动)?头衔(?:的)?等级(?:要求|门槛)(?:调整到|改成|设为)(\d+)级?",
    "看看B话": r"(?:翻翻|查查|看看)(?:群友)?\s*(\d{5,12})?\s*(?:的|说的)?B话(?:记录)?",
    "设置限频": r"(?:把)?(?:聊天)?(?:限频|次数上限)(?:改成|设为|调整到)?每小时(\d+)次",
    "拉黑": r"(?:拉黑|加入黑名单)(?:成员)?\s*(\d{5,12})?",
    "解除黑名单": r"(?:解除拉黑|移出黑名单|取消拉黑)(?:成员)?\s*(\d{5,12})?",
    "说": r"(?:朗读|念出|读出|念一下)(?:这段话|引用的消息|这句话)?[：: ]*(.*)",
    "塔罗牌": r"(?:抽|来)(?:一张|张)塔罗牌[：: ]*(.*)",
    "塔罗牌解读": r"(?:解读|解释)(?:一下)?塔罗牌[：: ]*(.+)",
    "表情包搜索": r"(?:搜索|搜一下|找找|找)(?:一下)?(?:表情包|表情)模板[：: ]*(.+)",
    "表情包详情": r"(?:查看|看看)?(?:表情包|表情)模板[：: ]*(.+?)的?(?:详情|用法)",
    "表情库搜索": r"(?:在|从)?(?:本群|群)?表情库(?:中|里)?(?:搜一下|搜索|查找|找)[：: ]*(.+)",
    "表情库添加": r"(?:把)?(?:这张|这个|引用的)?(?:图片|图|表情包|表情)(?:保存|加入|收藏|存)到(?:群)?表情库(?:[，, ]*(?:标签|关键词)(?:是|为)?[：: ]*(.+))?",
    "表情库删除": r"(?:删除|移除|删掉)(?:群)?表情库(?:里|中)?(?:的)?第?(\d+)(?:号|个|张)?(?:表情包|表情)?",
    "表情库发送": r"(?:发|发送|发一下)(?:群)?表情库(?:里|中)?(?:的)?第?(\d+)(?:号|个|张)?(?:表情包|表情)?",
    "表情包": r"(?:生成|制作|做)(?:一张|一个)?表情包[：: ]+(.+)",
    "生成图片": r"(?:画|绘制|生成)(?:一张|一幅)(?:图片|图)?[：: ]*(.+)",
    "设置好感度": r"(?:把)?\s*(?:这位成员|他|她)?的?好感度(?:设置为|改成|设为|调到)(\d{1,3})",
    "绑定提醒用户": r"(?:把)?(?:学习)?提醒(?:服务)?(?:用户)?绑定(?:到|为|给)?\s*(\d{5,12})?",
    "任务收集": r"(?:收集|提交)第?([一二三四五六1-6])个?学习周期的?(?:任务|记录)",
    "任务查看": r"(?:查看|看看|看)第?([一二三四五六1-6])个?学习周期的?(?:任务|记录)",
    "B站搜索": r"(?:在|去)?(?:B站|哔哩哔哩)(?:搜索|搜一下|查找|搜)(?:视频)?[：: ]*(.+)",
    "B站下载": r"下载(?:刚才)?(?:B站|哔哩哔哩)(?:搜索结果中|搜索结果里)?的?第(\d+)个(?:视频|结果)?",
    "生成音乐": r"(?:创作|生成|做)(?:一首|一段)(?:原创)?(?:音乐|歌曲)[，,：: ]+(.+)",
    "生成纯音乐": r"(?:创作|生成|做)(?:一首|一段)(?:原创)?纯音乐[，,：: ]+(.+)",
    "写歌词": r"(?:创作|写)(?:一首|一段|一份)?(?:原创)?歌词[，,：: ]+(.+)",
    "农场详述": r"(?:查看|看看)?(?:农场)?第?(\d+)号?(?:地块|地)的?(?:详情|详细情况)",
    "土地升级": r"(?:升级|提升)(?:农场)?第?(\d+)号?(?:地块|地)(?:的等级)?",
}

_PREFIX = re.compile(r"^(?:雪豹[，, ]*)?(?:(?:请|麻烦|劳驾|帮我|帮忙|给我|替我|我想要|我想|我要|能不能帮我|能帮我|可以帮我)\s*)*")
_QUERIES = re.compile(r"^(?:查看|查一下|查查|看看|看下|看一下|查询|看一看|看)")
_CONTROL = re.compile(r"^(?:怎么|如何|能否|是否|能不能|可以吗|如果|假如|要是|别人|他说|她说|他说要|先别|先不|别|请勿|不|据说|假设|举例|比如)")
_HAS_NUMBER = r"[零一二两三四五六七八九十\d]+"
_PLAIN_PREFIX = re.compile(
    r"^(?:雪豹[，, ]*)?(?:请|麻烦|给我|帮我|替我|我要|我想|查一下|看看|看下|查询|看一下|查看|看|一下)*"
)
_FUNCTIONAL_PREFIX = re.compile(
    r"^(?:雪豹[，, ]*)?(?:请|麻烦|能不能|可以|帮我|给我|替我|我想|我要|再)*"
)
_FUNCTIONAL = re.compile(
    r"^(?:签到|来[一两]?首|点歌|提醒我|每天|每周|明[早晚天]|画[一两三四五六七八九十\d张幅只个]|"
    r"(?:查查|查一下|查询|看看|看下|看一下|打开|开启|关闭|改成|设置|取消|删除|暂停|恢复|添加|报名|创建|发起|播放|生成|开一局|来一局)"
    r".{0,16}(?:游戏|菜单|词云|余额|好感|积分|提醒|任务|头衔|成就|农场|榜|订阅|议题|群规|群管理|记录|活动|图片|音乐|语音|海龟汤|卧底|狼人杀|24点|雪豹杀|Wordle|Bingo))",
    re.I,
)
_UNSET = object()
_DIALECTLIST_QUERY_PREFIX = re.compile(
    r"^(?:(?:麻烦|请|帮我|劳驾|给我)?\s*(?:看看|看一下|查看|查询|查一下|查查|翻翻)\s*)+"
)
_DIALECTLIST_RANGE = re.compile(
    r"(?:从\s*)?(?P<start>\d{4}-\d{2}-\d{2})\s*(?:到|至|~|～|—)\s*"
    r"(?P<end>\d{4}-\d{2}-\d{2})"
)
_DIALECTLIST_DATE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_DIALECTLIST_GROUP_FLAG = re.compile(r"(?:^|\s)(?:-g|--group_id)\s+(\d{5,12})\b")
_DIALECTLIST_GROUP_WORD = re.compile(r"群号?\s*(?:是|为|[:：])?\s*(\d{5,12})\b")
_DIALECTLIST_PERIOD_ITEMS = tuple(
    sorted(_PERIODS.items(), key=lambda item: len(item[0]), reverse=True)
)


def _quantity(raw):
    if raw.isdecimal():
        return raw
    digits = "零一二三四五六七八九"
    raw = raw.replace("两", "二")
    if len(raw) == 1 and raw in digits:
        return str(digits.index(raw))
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", raw):
        left, _, right = raw.partition("十")
        return str(10 * digits.index(left or "一") + digits.index(right or "零"))
    return ""


def _extract_dialectlist_keyword(text):
    patterns = (
        r"(?:^|\s)(?:-k|--keyword)\s+(?P<value>.+?)(?=\s+(?:-g|--group_id)\b|$)",
        (
            r"(?:关键词|关键字)(?:是|为|[:：])?\s*(?P<value>.+?)"
            r"(?=$|[，,。；;\n]|\s+(?:-g|--group_id)\b|\s*(?:的)?(?:B话|记录|榜|排行))"
        ),
        r"(?:带|包含|含有|提到)(?:着|有)?\s*(?P<value>.+?)(?=\s*(?:的)?(?:B话|记录|榜|排行)|[，,。；;\n]|$)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if not match:
            continue
        value = match["value"].strip().strip("“”\"'‘’「」《》").strip(" ，,：:")
        value = re.sub(r"\s*(?:这个|这些)?(?:关键词|关键字)$", "", value).strip()
        if value:
            probe = text[: match.start()] + (" " * (match.end() - match.start())) + text[match.end() :]
            return value, probe
    return None, text


def _parse_dialectlist_request(text):
    value = _DIALECTLIST_QUERY_PREFIX.sub("", str(text or "").strip()).strip()
    if not value or not re.search(r"B话|废话", value, re.I):
        return None

    keyword, probe = _extract_dialectlist_keyword(value)
    group_id = None
    for pattern in (_DIALECTLIST_GROUP_FLAG, _DIALECTLIST_GROUP_WORD):
        if match := pattern.search(probe):
            group_id = match.group(1)
            break

    period = None
    for alias, mapped in _DIALECTLIST_PERIOD_ITEMS:
        if alias in probe:
            period = mapped
            break

    range_match = _DIALECTLIST_RANGE.search(probe)
    date_match = None if range_match else _DIALECTLIST_DATE.search(probe)
    has_rank_marker = bool(re.search(r"榜|排行", probe))
    if not any((period, range_match, date_match, keyword, group_id, has_rank_marker)):
        return None

    flags = []
    command = "B话榜"
    if range_match:
        command = "历史B话榜"
        flags.append(f"{range_match['start']}~{range_match['end']}")
    elif date_match:
        command = "历史B话榜"
        flags.append(date_match.group(1))
    elif period:
        command = f"{period}B话榜"
    if group_id:
        flags.extend(["-g", group_id])
    if keyword:
        flags.extend(["-k", keyword])
    return Request(command, " ".join(flags))


def _parse_body(text):
    for command, pattern in SERVICE_PAGES.items():
        if re.fullmatch(rf"(?:进入|打开|查看|看看|调出)(?:{pattern})(?:服务|功能)?(?:菜单|主页|面板|页面)", text, re.I):
            return Request(command)
    if match := re.fullmatch(r"(?:把)?(打开|开启|启用|关闭|关掉|停用|恢复)(.+)", text):
        switch = _SWITCHES.get(match[2].lower())
        if switch:
            return Request(switch, desired=match[1] not in {"关闭", "关掉", "停用"})
    if match := re.fullmatch(r"(?:把)?(.+?)(?:设置为|改成|切换到|调成|设为)?(打开|开启|启用|关闭|关掉|停用)", text):
        if switch := _SWITCHES.get(match[1].lower()):
            return Request(switch, desired=match[2] not in {"关闭", "关掉", "停用"})
    if match := re.fullmatch(r"(?:把聊天模式)?(?:设置为|开启|切换到|切换成|改成|进入|恢复)(安静|自然)(?:聊天)?模式", text):
        return Request("聊天模式", desired=match[1] == "自然")
    if match := re.fullmatch(r"(每天.+?)(?:自动)?(?:发送|发|推送)(?:一下|一份)?(?:本群|今日|今天的)?词云", text):
        from .local_interactions import reminder_time
        when = reminder_time(match[1])
        return Request("开启词云每日定时发送", when["time"]) if when else None
    if match := re.fullmatch(r"(?:设定|设置|创建)(数学|计算机)学习目标[：: ]*从(\d{4}-\d\d-\d\d)第?([1-6])周期到(\d{4}-\d\d-\d\d)第?([1-6])周期[，,：: ]+(.+)", text):
        return Request("目标", " ".join(["math" if match[1] == "数学" else "cs", *match.groups()[1:]]))
    if match := re.fullmatch(r"(?:玩|开|来|开始)(?:个|一局|一把)?(狼人杀|雪豹杀|24点|二十四点)", text):
        return Request("雪豹杀" if match[1].endswith("杀") else "24点", "启动")
    if re.fullmatch(r"(?:开一局|玩|来一局)海龟汤[，, ]*我来主持|我来主持(?:一局)?海龟汤", text):
        return Request("海龟汤", "启动")
    if re.fullmatch(r"(?:开|玩|来|开始)(?:一局|一把|个)?(?:单人|AI)?海龟汤(?:[，, ]*(?:雪豹|你)(?:来主持|主持|陪我玩|陪我一起猜))?", text, re.I):
        return Request("海龟汤", tool="start_turtle_soup")
    if match := re.fullmatch(r"(?:看看|查看|给我|给个|来个|回顾一下)?(?:本局|这局)?海龟汤的?(汤面|线索|提示|记录)|(?:结束|终止)(?:本局|这局)海龟汤", text):
        action = {"汤面": "surface", "线索": "records", "提示": "hint", "记录": "records", None: "end"}
        return Request("海龟汤", action[match[1]], tool="play_turtle_soup")
    if match := re.fullmatch(rf"(买|购买|种|种下|播种|出售|卖掉|卖出)({_HAS_NUMBER})(?:份|包|袋|个|块|株|颗|棵)([\u4e00-\u9fff]{{1,8}}?)(?:种子)?", text):
        action = "购买种子" if match[1] in {"买", "购买"} else "播种" if match[1] in {"种", "播种", "种下"} else "出售作物"
        if number := _quantity(match[2]):
            return Request(action, f"{match[3]} {number}")
    for name, pattern in _ARGUMENTS.items():
        if match := re.fullmatch(pattern, text, re.I):
            arg = " ".join(part.strip() for part in match.groups() if part and part.strip())
            return Request(name, arg)
    if dialectlist_request := _parse_dialectlist_request(text):
        return dialectlist_request
    if match := re.fullmatch(r"(.{1,5}?)的?(词云|B话榜|B话排行榜)", text, re.I):
        if period := _PERIODS.get(match[1]):
            return Request(period + ("词云" if match[2] == "词云" else "B话榜"))
    if match := re.fullmatch(r"(?:从)?(\d{4}-\d{2}-\d{2})\s*(?:到|至|~)\s*(\d{4}-\d{2}-\d{2})的?(词云|B话榜)", text, re.I):
        return Request("历史" + ("词云" if match[3] == "词云" else "B话榜"), f"{match[1]}~{match[2]}")
    for name, pattern in _PHRASES.items():
        if re.fullmatch(pattern, text, re.I):
            return Request(name)
    return None


def _interpret_text(raw, *, addressed=False):
    """仅解析整句明确委托。复合、否定或有歧义的请求留给原会话和模型。"""
    from .operations import category, discussion
    if not raw or len(raw) > 1200 or raw.startswith(("/", "／", "*")):
        return None
    body = _PREFIX.sub("", raw).strip()
    # 自由文本参数保留末尾语气词及标点。
    original = body
    body = body.rstrip("。！! ").removesuffix("吧")
    if _CONTROL.match(body) and not re.fullmatch(r"(?:如何|怎么)支持(?:管理员换届|换届|结束争议)", body):
        return None
    lookup = _QUERIES.match(body)
    request = _parse_body(body)
    if request and original != body and request.command in {
        "说", "发起议题", "设置入群答案", "设置头衔", "写歌词", "生成图片", "生成音乐", "生成纯音乐", "目标",
    }:
        request = _parse_body(original) or request
    if lookup and body[lookup.end():].strip() in {"签到", "签到状态"}:
        return Request("个人中心")
    if not request and lookup:
        request = _parse_body(body[lookup.end():].strip())
    if not request:
        return None
    read_only = (category(request.command) == 1 or request.command in SERVICE_PAGES or
                 request.command in {"今日运势", "支持换届", "支持结束争议"} or
                 request.tool == "play_turtle_soup" and request.argument != "end")
    if not read_only:
        if discussion(raw) or body.endswith(("吗", "么", "呢", "?", "？")):
            return None
        if lookup and request.command != "任务查看" and not body.endswith(("菜单", "面板", "主页", "页面")):
            return None
    if request.command == "生成图片" and re.search(r"(?:再画|各一张|另[一两]张|还要一张|再来一张|另一幅)", request.argument):
        return None
    if (
        not addressed
        and not _PREFIX.match(raw).end()
        and not lookup
        and not request.command.endswith("B话榜")
        and not re.match(
            r"^(?:打开|开启|关闭|取消|设置|更换|进入|切换|报名|参加|加入|来一|开一|每天|我来主持|收集第)",
            body,
        )
    ):
        return None
    return request


def _looks_functional(raw):
    normalized = _FUNCTIONAL_PREFIX.sub("", raw).strip()
    return bool(_FUNCTIONAL.match(normalized))


@lru_cache(maxsize=512)
def _classify_text(raw, addressed=False):
    request = _interpret_text(raw, addressed=addressed)
    return TextClassification(request=request, functional=bool(request) or _looks_functional(raw))


def interpret(text, *, addressed=False):
    raw = str(text or "").strip()
    if not raw:
        return None
    return _classify_text(raw, bool(addressed)).request


def is_functional_request(text, *, request=_UNSET):
    raw = str(text or "").strip()
    if not raw:
        return False
    if request is not _UNSET:
        return bool(request) or _looks_functional(raw)
    return _classify_text(raw, True).functional


def _plain_text(event, message, raw):
    original = getattr(event, "original_message", None) or message
    if any(seg.type == "at" and str(seg.data.get("qq")) != str(event.self_id) for seg in original):
        return ""
    value = raw
    if value.startswith(("/", "／", "*")) or any(seg.type not in {"text", "at", "reply"} for seg in original):
        return ""
    if re.search(r"(?:查|看).*签到(?:状态)?[吧。！! ]*$", value):
        value = re.sub(r"签到(?:状态)?", "个人中心", value)
    value = _PLAIN_PREFIX.sub("", value)
    return value.rstrip("。！! ").removesuffix("吧").replace("农场里的种子商店", "种子商店")


def plain(event):
    message = event.get_message()
    raw = message.extract_plain_text().strip()
    return _plain_text(event, message, raw)


def _request_from_message(event, message, raw):
    request = _classify_text(raw, bool(getattr(event, "to_me", False))).request
    if not request:
        return None
    for segment in message:
        if segment.type == "at" and str(segment.data.get("qq")) != str(event.self_id):
            if request.command not in {"管理员禁言", "管理员放逐", "设置好感度", "绑定提醒用户", "拉黑", "解除黑名单", "看看B话", "发起议题", "表情包"}:
                return None
        elif segment.type not in {"at", "text", "reply"} and request.command not in {
            "识别图片", "生成图片", "修改文件服务背景", "设置词云形状", "表情库添加", "表情包", "扒谱", "下载歌曲",
        }:
            return None
    return request


def request_for_event(event):
    message = event.get_message()
    raw = message.extract_plain_text().strip()
    return _request_from_message(event, message, raw)


def message_request(event, *, resolve_commands=True):
    """读取一次消息，返回统一入口与后续分发共用的分类结果。"""
    message = event.get_message()
    raw = message.extract_plain_text().strip()
    text = _plain_text(event, message, raw)
    classification = _classify_text(raw, bool(getattr(event, "to_me", False)))
    return RequestSubmission(
        raw=raw,
        text=text,
        request=classification.request if resolve_commands else None,
        functional=classification.functional if resolve_commands else False,
    )


async def dispatch(manager, bot, event, matcher, group, request, *, on_match=None):
    from .operations import invoke_command
    for kind in manager._service_classes:
        for command in manager.get_service_commands(kind):
            if command.cmd != request.command:
                continue
            if on_match is not None:
                on_match()
            else:
                matcher.stop_propagation()
            context = {
                "event": event, "bot": bot, "matcher": matcher,
                "user_id": event.user_id, "self_id": event.self_id, "group_id": event.group_id,
                "message": event.get_message().extract_plain_text(),
                "service_manager": manager, "message_id": event.message_id,
                "_request": request,
            }
            from src.support.tool_delivery import capture_delivery, has_answer
            with capture_delivery() as receipts:
                result = await invoke_command(manager, kind, command.handler_name, {}, context)
            if receipts:
                result = {**result, "delivery": receipts, "delivered": True}
            try:
                from ._ai.model_requests import current_model_run
                in_model_run = current_model_run() is not None
            except Exception:
                in_model_run = False
            if not in_model_run and participation_result_complete(result):
                fact = delivery_participation_fact(
                    result,
                    confirmed=bool(result.get("delivered")),
                )
                if (
                    fact
                    and not participation_already_recorded(
                        event.self_id,
                        "group",
                        event.group_id,
                        event.message_id,
                    )
                ):
                    try:
                        service = await manager.get_service(
                            event.group_id,
                            kind,
                            self_id=event.self_id,
                        )
                        from ._memory.runtime import record_native_participation

                        record_native_participation(
                            service,
                            event,
                            command.handler_name,
                            {"success": True, "message": fact},
                            label=command.cmd,
                        )
                    except Exception:
                        pass
            if result.get("delivery") and not has_answer(result):
                reply = await _relay_native_result(manager, event, result)
                if reply:
                    await group.send_msg(reply)
            if not result.get("success") and not result.get("delivered") and not result.get("terminal"):
                await group.send_msg(result["message"])
            return True
    return False


async def _relay_native_result(manager, event, result):
    """用主模型把原生业务的真实回执自然转述；不再发送固定模板补答句。"""
    try:
        import json
        from ._ai.model_requests import ModelRun, create_completion, model_run, task_id_for_event
        from src.support.core import Services, make_dict

        ai_service = await manager.get_service(event.group_id, Services.AI, self_id=event.self_id)
        if not getattr(ai_service, "enabled", False):
            return ""
        assistant = ai_service.get_ai_assistant(event)
        client_getter = getattr(assistant, "_get_client_for_model", None)
        if not callable(client_getter) or not getattr(assistant, "model", None):
            return ""
        message = str(result.get("message") or "").strip()
        if any(marker in message for marker in ("Traceback", "request_id", "Error code:", "❌", "base64://")):
            message = ""
        media = sorted({
            str(kind)
            for row in result.get("delivery") or ()
            if isinstance(row, dict)
            for kind in row.get("media") or ()
        })
        facts = {
            "用户原话": event.get_message().extract_plain_text(),
            "业务是否成功": bool(result.get("success")),
            "可核实的业务说明": message[:300],
            "实际已交付媒体": media,
            "仍在处理中或待确认": bool(result.get("pending") or result.get("waiting_confirmation")),
        }
        state = getattr(assistant, "_conversation_state", None)
        run = ModelRun(state, "simple", facts["用户原话"], allow_tools=False,
                       task_id=task_id_for_event("chat", event))
        run.user_id, run.bot_id = event.user_id, event.self_id
        messages = [
            make_dict("system",
                "你是群聊机器人雪豹。根据已核实的业务执行事实，用自然口吻给用户一条简短中文回复。"
                "只能陈述事实，不得声称未成功的操作已完成，不得虚构数字、对象或附件；"
                "如果媒体已发出但事实不足，就说明已经发出什么、哪些仍无法核实。"
                "不要提工具名、内部字段、错误码或系统模板，不要追加继续聊天邀请。"),
            make_dict("user", json.dumps(facts, ensure_ascii=False)),
        ]
        with model_run(run):
            response = await create_completion(
                client_getter(assistant.model),
                model=assistant.model,
                messages=messages,
                temperature=0.4,
                max_tokens=180,
                extra_body={"thinking": {"type": "disabled"}},
            )
        return str(response.choices[0].message.content or "").strip()[:400]
    except Exception:
        return ""


def message_image(event):
    for source in (event, getattr(event, "reply", None)):
        if source is None:
            continue
        message = source.get_message() if source is event else source.message
        for segment in message:
            if segment.type == "image":
                return segment, source.message_id
    return None, None
