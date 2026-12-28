import random
from dataclasses import dataclass

from .enum import Kind, Role


MEDIUM_ROLES = (Role.GUARD, Role.RIDER, Role.HUNTER)
WEAK_ROLES = (Role.NERD, Role.EXPLORER)
CIVILIAN_EDGE_ROLES = frozenset((Role.VILLAGER, Role.NERD, Role.EXPLORER))


@dataclass(frozen=True)
class RoleTemplate:
    fixed_roles: dict[Role, int]
    medium_count: int = 0
    weak_count: int = 0


class Strategy:
    TEMPLATES: dict[int, RoleTemplate] = {}

    def generate_role_list(self, num_players, medium_role=None, weak_role=None, medium_roles=None):
        if num_players not in self.TEMPLATES:
            raise ValueError('玩家数量不符合该模式的配置。')
        template = self.TEMPLATES[num_players]
        roles = [role for role, count in template.fixed_roles.items() for _ in range(count)]
        selected_mediums = (
            list(medium_roles) if medium_roles is not None
            else ([medium_role] if medium_role is not None else [])
        )
        if template.medium_count:
            if (len(selected_mediums) != template.medium_count
                    or len(set(selected_mediums)) != template.medium_count
                    or any(selected not in MEDIUM_ROLES for selected in selected_mediums)):
                if template.medium_count == 1:
                    raise ValueError('请选择本局的中神。')
                raise ValueError(f'请选择本局{template.medium_count}个不同的中神。')
            roles.extend(selected_mediums)
        elif selected_mediums:
            raise ValueError('本局没有中神席位。')
        if template.weak_count:
            if weak_role not in WEAK_ROLES:
                raise ValueError('请选择本局的弱神。')
            roles.extend([weak_role] * template.weak_count)
        elif weak_role is not None:
            raise ValueError('本局没有弱神席位。')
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
        10: RoleTemplate({Role.WEREWOLF: 3, Role.VILLAGER: 2, Role.SEER: 1, Role.WITCH: 1}, 2, 1),
        11: RoleTemplate({
            Role.WEREWOLF: 2,
            Role.WHITE_WOLF: 1,
            Role.VILLAGER: 3,
            Role.SEER: 1,
            Role.WITCH: 1,
        }, 2, 1),
    }

    @staticmethod
    def check_victory(player_manager):
        # 标准模式采用屠边；all_players 保留出局者的固定座位和最终状态。
        players = list(getattr(player_manager, 'all_players', player_manager.player_list))
        alive = [player for player in players if not player.dead]
        if not alive:
            return True, 'None'

        alive_wolves = [player for player in alive if player.kind == Kind.WEREWOLF]
        alive_villagers = [
            player for player in alive
            if player.kind == Kind.VILLAGER and player.role in CIVILIAN_EDGE_ROLES
        ]
        alive_gods = [
            player for player in alive
            if player.kind == Kind.VILLAGER and player.role not in CIVILIAN_EDGE_ROLES
        ]
        if not alive_wolves:
            return True, Kind.VILLAGER
        if not alive_villagers or not alive_gods:
            return True, Kind.WEREWOLF
        return False, None


class SuperHunterStrategy(Strategy):
    TEMPLATES = {
        5: RoleTemplate({Role.WEREWOLF: 2, Role.HUNTER: 3}),
        6: RoleTemplate({Role.WEREWOLF: 2, Role.HUNTER: 4}),
        7: RoleTemplate({Role.WEREWOLF: 3, Role.HUNTER: 4}),
        8: RoleTemplate({Role.WEREWOLF: 3, Role.HUNTER: 5}),
        9: RoleTemplate({Role.WEREWOLF: 4, Role.HUNTER: 5}),
        10: RoleTemplate({
            Role.WEREWOLF: 3,
            Role.WHITE_WOLF: 1,
            Role.HUNTER: 5,
            Role.SEER: 1,
        }),
        11: RoleTemplate({
            Role.WEREWOLF: 3,
            Role.WHITE_WOLF: 1,
            Role.HUNTER: 5,
            Role.SEER: 1,
            Role.WITCH: 1,
        }),
    }


class SuperRiderStrategy(Strategy):
    # 成功决斗消耗技能并立即入夜，狼队可优先刀尚未用技能的骑士。
    # 五人单狼可被连续试错决斗穷尽，双狼又能控票，故仅开放六至九人。
    TEMPLATES = {
        count: RoleTemplate({Role.WEREWOLF: wolves, Role.RIDER: count - wolves})
        for count, wolves in ((6, 2), (7, 2), (8, 3), (9, 3))
    }
