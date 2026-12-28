"""识别明确的海龟汤开局请求，不把讨论玩法当成开局。"""

import re


def source_text(event) -> str:
    message = getattr(event, 'original_message', None)
    return (message if message is not None else event.get_message()).extract_plain_text().strip()


def requested_mode(text: str) -> str:
    """只读取用户明确选择；没有选择时交回入口询问。"""
    if re.search(r'陪.{0,8}(?:玩|猜)|(?:不要|别|不用|不是).{0,8}(?:你|雪豹).{0,6}主持', text):
        return 'companion'
    if re.search(r'(?:你|雪豹)(?:自己|亲自)?(?:来|当|做)?主持|你来(?:出题|当主持)', text):
        return 'host'
    return ''


def is_question(text: str) -> bool:
    text = text.strip()
    return bool(re.sub(r'[?？\s]', '', text) and (
        text.endswith(('?', '？', '吗', '么', '呢')) or re.search(r'是否|是不是|有没有|会不会|能不能|^请问|^我想问', text)))


def is_start_request(text: str) -> bool:
    if '海龟汤' in text and requested_mode(text):
        return not re.search(r'如果|假如|他说|她说|不想玩|不玩海龟汤', text)
    text = re.sub(r"^雪豹[，,\s]*", "", text.strip())
    return bool(re.fullmatch(
        r"(?:(?:我(?:们)?(?:想要|想|要)?|请|帮我|给我)?(?:一个人|单人)?"
        r"(?:玩(?:一局)?|来(?:一|1)?(?:局|个|道)|开(?:一|个|一局|局)?|出(?:一|个|一题|题)?|开始(?:一局)?|启动(?:一局)?)海龟汤"
        r"|海龟汤(?:开始|启动|走起))(?:吧|呀|啊|好吗|可以吗)?[。！!？?\s]*", text,
    ))
