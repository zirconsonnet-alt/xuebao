from .enum import Mode, Role, role_emojis
from .player_manager import PlayerManager
from .strategy import StandardStrategy, SuperRiderStrategy, SuperHunterStrategy


class GameMode:
    STRATEGIES = {
        Mode.STANDARD: StandardStrategy,
        Mode.SUPER_RIDER: SuperRiderStrategy,
        Mode.SUPER_HUNTER: SuperHunterStrategy,
    }

    def __init__(
            self,
            game_mode: Mode,
            num_players: int,
            medium_role=None,
            weak_role=None,
            medium_roles=None,
    ):
        if num_players not in self.supported_counts(game_mode):
            raise ValueError('玩家数量不符合该模式的配置。')
        self.game_mode = game_mode
        self.num_players = num_players
        self.medium_roles = (
            list(medium_roles) if medium_roles is not None
            else ([medium_role] if medium_role is not None else [])
        )
        self.medium_role = (
            medium_role if medium_role is not None
            else (self.medium_roles[0] if len(self.medium_roles) == 1 else None)
        )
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
        selected_mediums = (
            list(self.medium_roles)
            if self.medium_roles
            else ([self.medium_role] if self.medium_role is not None else [])
        )
        self.role_list = self.strategy.generate_role_list(
            self.num_players,
            weak_role=self.weak_role,
            medium_roles=selected_mediums,
        )
        return self.role_list

    def display_role_list(self) -> str:
        if not self.role_list:
            return "角色列表为空"
        role_count = {}
        for role in self.role_list:
            role_name = role.value
            role_count[role_name] = role_count.get(role_name, 0) + 1
        sorted_roles = sorted(role_count.items(), key=lambda x: x[0])
        return "，\n".join([
            f"{role_emojis[Role(role)]} {role}*{count}"
            for role, count in sorted_roles
        ])
