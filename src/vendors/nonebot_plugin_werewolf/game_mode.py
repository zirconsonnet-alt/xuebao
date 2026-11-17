from .enum import Mode, Role
from .player_manager import PlayerManager
from .strategy import StandardStrategy, SuperRiderStrategy, SuperHunterStrategy


class GameMode:
    STRATEGIES = {
        Mode.STANDARD: StandardStrategy,
        Mode.SUPER_RIDER: SuperRiderStrategy,
        Mode.SUPER_HUNTER: SuperHunterStrategy,
    }

    def __init__(self, game_mode: Mode, num_players: int, medium_role=None, weak_role=None):
        if num_players not in self.supported_counts(game_mode):
            raise ValueError('玩家数量不符合该模式的配置。')
        self.game_mode = game_mode
        self.num_players = num_players
        self.medium_role = medium_role
        self.weak_role = weak_role
        self.role_list = []
        self.strategy = self.STRATEGIES[game_mode]()

    @classmethod
    def supported_counts(cls, game_mode):
        return tuple(cls.STRATEGIES[game_mode].TEMPLATES)

    @property
    def template(self):
        return self.strategy.TEMPLATES[self.num_players]

    @property
    def has_sheriff(self):
        return self.game_mode == Mode.STANDARD and self.num_players >= 8

    def check_victory(self, player_manager: PlayerManager):
        return self.strategy.check_victory(player_manager)

    def generate_role_list(self) -> list[Role]:
        self.role_list = self.strategy.generate_role_list(self.num_players, self.medium_role, self.weak_role)
        return self.role_list

    def display_role_list(self) -> str:
        if not self.role_list:
            return "角色列表为空"
        role_count = {}
        for role in self.role_list:
            role_name = role.value
            role_count[role_name] = role_count.get(role_name, 0) + 1
        sorted_roles = sorted(role_count.items(), key=lambda x: x[0])
        return "，\n".join([f"{role}*{count}" for role, count in sorted_roles])
