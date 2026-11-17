import random
from dataclasses import dataclass

from .enum import Role


MEDIUM_ROLES = (Role.GUARD, Role.RIDER, Role.HUNTER)
WEAK_ROLES = (Role.NERD, Role.EXPLORER)


@dataclass(frozen=True)
class RoleTemplate:
    fixed_roles: dict[Role, int]
    medium_count: int = 0
    weak_count: int = 0


class Strategy:
    TEMPLATES: dict[int, RoleTemplate] = {}

    def generate_role_list(self, num_players, medium_role=None, weak_role=None):
        if num_players not in self.TEMPLATES:
            raise ValueError('玩家数量不符合该模式的配置。')
        template = self.TEMPLATES[num_players]
        roles = [role for role, count in template.fixed_roles.items() for _ in range(count)]
        for count, selected, pool, label in (
            (template.medium_count, medium_role, MEDIUM_ROLES, '中神'),
            (template.weak_count, weak_role, WEAK_ROLES, '弱神'),
        ):
            if count:
                if selected not in pool:
                    raise ValueError(f'请选择本局的{label}。')
                roles.extend([selected] * count)
            elif selected is not None:
                raise ValueError(f'本局没有{label}席位。')
        if len(roles) != num_players:
            raise ValueError('角色配置与目标人数不一致。')
        random.shuffle(roles)
        return roles

    @staticmethod
    def check_victory(player_manager):
        alive = [player for player in player_manager.player_list if not player.dead]
        if not alive:
            return True, 'None'
        kinds = {player.kind for player in alive}
        if len(kinds) == 1:
            return True, next(iter(kinds))
        return False, None


class StandardStrategy(Strategy):
    TEMPLATES = {
        5: RoleTemplate({Role.WEREWOLF: 1, Role.VILLAGER: 3, Role.SEER: 1}),
        6: RoleTemplate({Role.WEREWOLF: 2, Role.VILLAGER: 2, Role.SEER: 1, Role.WITCH: 1}),
        7: RoleTemplate({Role.WEREWOLF: 2, Role.VILLAGER: 2, Role.SEER: 1, Role.WITCH: 1}, 1),
        8: RoleTemplate({Role.WEREWOLF: 2, Role.VILLAGER: 2, Role.SEER: 1, Role.WITCH: 1}, 1, 1),
        9: RoleTemplate({Role.WEREWOLF: 3, Role.VILLAGER: 2, Role.SEER: 1, Role.WITCH: 1}, 1, 1),
    }


class SuperHunterStrategy(Strategy):
    TEMPLATES = {
        count: RoleTemplate({Role.WEREWOLF: wolves, Role.HUNTER: count - wolves})
        for count, wolves in ((5, 2), (6, 2), (7, 3), (8, 3), (9, 4))
    }


class SuperRiderStrategy(Strategy):
    # 成功决斗消耗技能并立即入夜，狼队可优先刀尚未用技能的骑士。
    # 五人单狼可被连续试错决斗穷尽，双狼又能控票，故仅开放六至九人。
    TEMPLATES = {
        count: RoleTemplate({Role.WEREWOLF: wolves, Role.RIDER: count - wolves})
        for count, wolves in ((6, 2), (7, 2), (8, 3), (9, 3))
    }
