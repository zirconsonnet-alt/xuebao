"""狼人杀 AI 决策前的明确游戏规则校验。"""

from .enum import Kind, Phase


class DecisionPolicy:
    def __init__(self, context):
        self.context = context

    def validate_public_speech(self, player, phase, speech, manager=None):
        self.validate_wolf_public_speech(player, phase, speech)

    @staticmethod
    def validate_wolf_public_speech(player, phase, speech):
        if player.kind != Kind.WEREWOLF or phase not in (Phase.MORNING, Phase.DAWN):
            return
        text = str(speech or '')
        forbidden = (
            '我是狼', '我是狼人', '我是猎豹人', '我是白狼王',
            '我的狼队友', '我狼队友', '是我狼队友', '也是我队友',
            '我们狼队', '我狼队',
        )
        if any(marker in text for marker in forbidden):
            raise ValueError('狼人公开发言不得承认自己或队友的狼人身份')
