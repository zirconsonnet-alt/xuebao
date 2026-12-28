"""雪豹杀当前实际可用职业的权威能力目录。"""

from .enum import Role


ROLE_CATALOG = {
    Role.VILLAGER.value: {
        'camp': '雪豹阵营',
        'available': True,
        'summary': '没有主动技能，依靠发言和投票帮助好人。',
        'public_reveal': '不会自动公开身份。',
        'phases': {
            'MORNING': ['按顺序公开发言'],
            'DAY': ['投票放逐一名存活玩家，或弃权'],
        },
        'abilities': [],
    },
    Role.WEREWOLF.value: {
        'camp': '猎豹人阵营',
        'available': True,
        'summary': '夜间与狼队共同选择刀口，白天伪装好人。',
        'public_reveal': '不会因普通出局自动公开身份。',
        'phases': {
            'NIGHT': ['与存活狼队友私聊', '与狼队共同选择一名存活玩家杀害', '跳过'],
            'MORNING': ['公开发言'],
            'DAY': ['投票放逐一名存活玩家，或弃权'],
        },
        'abilities': [{
            'name': '夜间猎杀',
            'phase': 'NIGHT',
            'commands': ['chat 内容', '杀害 玩家序号', '跳过'],
            'effect': '目标死亡；若目标是首次遭狼刀的寻宝士，寻宝士可选择收买自救。',
            'public_result': '只公开次日死亡结果，不公开狼人身份。',
            'limit': '每晚狼队共同完成一次行动。',
        }],
    },
    Role.WHITE_WOLF.value: {
        'camp': '猎豹人阵营',
        'available': True,
        'summary': '参与狼人夜间行动，并可在自己的发言阶段自爆带走一人。',
        'public_reveal': '自爆时公开白狼王身份。',
        'phases': {
            'NIGHT': ['与狼队私聊并共同杀人'],
            'MORNING': ['正常发言或在自己的发言阶段自爆', '白天发言结束后投票'],
            'DAY': ['投票放逐一名存活玩家，或弃权'],
        },
        'abilities': [{
            'name': '自爆',
            'phase': 'MORNING',
            'commands': ['自爆 玩家序号'],
            'effect': '白狼王与目标同时出局；立即结束当天剩余流程。',
            'public_result': '公开白狼王身份和目标；若目标是猎人，猎人仍可发动技能。',
            'limit': '整局一次，只能在自己的白天发言阶段使用，不能选择自己。',
        }],
    },
    Role.SEER.value: {
        'camp': '雪豹阵营',
        'available': True,
        'summary': '每晚查验一名玩家的阵营，白天决定是否公开报验。',
        'public_reveal': '不会自动公开身份，公开报验也只是玩家声明。',
        'phases': {
            'NIGHT': ['查验一名存活玩家'],
            'MORNING': ['公开发言，可报验人或隐藏'],
            'DAY': ['投票或弃权'],
        },
        'abilities': [{
            'name': '查验',
            'phase': 'NIGHT',
            'commands': ['预言 玩家序号'],
            'effect': '本人得知目标属于雪豹阵营或猎豹人阵营。',
            'public_result': '结果只发送给预言家本人，不会自动公开。',
            'limit': '每晚查验一次。',
        }],
    },
    Role.WITCH.value: {
        'camp': '雪豹阵营',
        'available': True,
        'summary': '拥有一瓶解药和一瓶毒药，每晚最多使用一种。',
        'public_reveal': '不会自动公开身份。',
        'phases': {
            'NIGHT': ['治疗狼刀目标、毒害一名玩家或跳过'],
            'MORNING': ['公开发言'],
            'DAY': ['投票或弃权'],
        },
        'abilities': [
            {
                'name': '解药',
                'phase': 'NIGHT',
                'commands': ['治疗 玩家序号'],
                'effect': '救活当晚被狼人杀害的目标。',
                'public_result': '次日可能表现为平安夜。',
                'limit': '整局一次；仅首夜可以自救；与毒药不能同夜使用。',
            },
            {
                'name': '毒药',
                'phase': 'NIGHT',
                'commands': ['毒害 玩家序号'],
                'effect': '目标死亡；若目标是猎人，猎人不可以开枪。',
                'public_result': '次日公开死亡结果。',
                'limit': '整局一次；与解药不能同夜使用。',
            },
        ],
    },
    Role.GUARD.value: {
        'camp': '雪豹阵营',
        'available': True,
        'summary': '夜间守护一名玩家，抵挡狼刀。',
        'public_reveal': '不会自动公开身份。',
        'phases': {
            'NIGHT': ['守护一名其他玩家或跳过'],
            'MORNING': ['公开发言'],
            'DAY': ['投票或弃权'],
        },
        'abilities': [{
            'name': '守护',
            'phase': 'NIGHT',
            'commands': ['守护 玩家序号'],
            'effect': '目标当晚遭狼刀时不会死亡。',
            'public_result': '不自动公开守护对象或身份。',
            'limit': '不能自守，不能连续两晚守护同一人，不能抵挡毒药。',
        }],
    },
    Role.HUNTER.value: {
        'camp': '雪豹阵营',
        'available': True,
        'summary': '出局后可肘击一名存活玩家；被毒杀时不能开枪。',
        'public_reveal': '开枪或放弃开枪后公开猎人身份。',
        'phases': {
            'MORNING': ['存活时正常公开发言'],
            'DAY': ['存活时投票或弃权'],
            'NIGHT': ['因狼刀、猎人枪击等方式出局后选择肘击目标或跳过'],
            'DUSK': ['因放逐或猎人枪击出局后选择肘击目标或跳过'],
        },
        'abilities': [{
            'name': '肘击',
            'phase': 'NIGHT/DUSK',
            'commands': ['肘击 玩家序号', '跳过'],
            'effect': '目标死亡；若目标也是猎人，其满足条件时可继续开枪。',
            'public_result': '公开猎人身份、目标和开枪结果。',
            'limit': '整局一次；中毒不能开枪；不能选择已出局玩家或自己。',
        }],
    },
    Role.RIDER.value: {
        'camp': '雪豹阵营',
        'available': True,
        'summary': '只能在自己的白天发言阶段决斗一次。',
        'public_reveal': '决斗成功或失败都会公开骑士身份。',
        'phases': {
            'MORNING': ['在自己的发言阶段决斗一名存活玩家或正常发言'],
            'DAY': ['若未决斗，参与投票或弃权'],
        },
        'abilities': [{
            'name': '决斗',
            'phase': 'MORNING',
            'commands': ['决斗 玩家序号', '戳 玩家序号'],
            'effect': '目标是狼人时目标死亡；目标不是狼人时骑士死亡、目标存活。',
            'public_result': '成功表示骑士为真且目标为狼人；失败表示骑士为真且目标不是狼人。',
            'limit': '整局一次，只能在自己的发言阶段行动，不能选择自己或已出局玩家。',
        }],
    },
    Role.NERD.value: {
        'camp': '雪豹阵营',
        'available': True,
        'summary': '第一次因白天投票出局时可以翻牌免死并留场。',
        'public_reveal': '翻牌时公开白痴身份。',
        'phases': {
            'MORNING': ['公开发言'],
            'DAY': ['投票或弃权'],
            'DUSK': ['首次被投票放逐时选择自爆翻牌留场或跳过'],
        },
        'abilities': [{
            'name': '翻牌免死',
            'phase': 'DUSK',
            'commands': ['自爆', '跳过'],
            'effect': '撤销本次投票出局并留在场。',
            'public_result': '公开白痴身份；之后不再拥有投票资格和再次翻牌机会。',
            'limit': '整局一次，只对白天投票出局生效。',
        }],
    },
    Role.EXPLORER.value: {
        'camp': '雪豹阵营',
        'available': True,
        'summary': '第一次遭遇狼刀时可以用财富自救。',
        'public_reveal': '不会自动公开身份。',
        'phases': {
            'NIGHT': ['首次遭狼刀后可选择收买自救或跳过'],
            'MORNING': ['存活时公开发言'],
            'DAY': ['投票或弃权'],
        },
        'abilities': [{
            'name': '收买',
            'phase': 'NIGHT',
            'commands': ['收买', '跳过'],
            'effect': '撤销本次狼刀造成的死亡。',
            'public_result': '不自动公开身份或自救行为。',
            'limit': '整局一次，只对狼刀生效。',
        }],
    },
    Role.CUPID.value: {
        'camp': '由连接结果决定',
        'available': True,
        'summary': '第一夜连接两名玩家，并改变相关玩家的阵营关系。',
        'public_reveal': '不会自动公开身份。',
        'phases': {
            'NIGHT': ['第一夜连接两名玩家或跳过'],
            'MORNING': ['公开发言'],
            'DAY': ['投票或弃权'],
        },
        'abilities': [{
            'name': '连接',
            'phase': 'NIGHT',
            'commands': ['连接 玩家序号+玩家序号', '跳过'],
            'effect': '目标成为情侣；双方都为好人时丘比特保持好人，双方都为狼人时丘比特归狼人，否则丘比特与情侣形成独立阵营。',
            'public_result': '不会自动公开连接对象或身份。',
            'limit': '整局一次。',
        }],
    },
}


def role_guide(role):
    item = ROLE_CATALOG.get(getattr(role, 'value', str(role)))
    if item is None:
        return f'本局角色：{getattr(role, "value", role)}。'
    return item['summary']


def compact_role_catalog(catalog, self_role):
    """本人职业保留完整定义，其他在场职业仅保留决策摘要。"""
    self_value = getattr(self_role, 'value', str(self_role))
    compact = {}
    for role, definition in catalog.items():
        if role == self_value:
            compact[role] = definition
            continue
        compact[role] = {
            'camp': definition.get('camp', ''),
            'summary': definition.get('summary', ''),
            'public_reveal': definition.get('public_reveal', ''),
            'abilities': [
                ability.get('name', '')
                for ability in definition.get('abilities', [])
                if ability.get('name')
            ],
        }
    return compact
