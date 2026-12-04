"""Match and squad data models."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.models.game_config import GameConfig


@dataclass
class Match:
    date: date
    opponent: str = ""
    quarters: int = 4
    quarter_length_mins: float = 10  # float to allow e.g. 12.5-min quarters
    game_config: GameConfig | None = None  # None → DEFAULT_CONFIG
    fairness: str = "equal"  # "equal" or "competitive"
    fairness_value: int = 0  # 0-100 slider value
    rotation_intensity: int = 50  # 0 = specialist, 100 = all-rounder
    # Specialist-GK time sharing: True = keeper rotates out for equal time,
    # False = keeper in goal all match, None = legacy squad-size heuristic.
    share_gk: bool | None = None
    # Squad toggle: read position picks granularly (LB ≠ RB). See models.rotation.
    granular_positions: bool = False

    @property
    def half_quarters(self) -> int:
        """Backward-compatible slot count. Prefer game_config.total_slots."""
        if self.game_config:
            return self.game_config.total_slots
        from backend.models.game_config import DEFAULT_SLOTS_PER_PERIOD
        return self.quarters * DEFAULT_SLOTS_PER_PERIOD


@dataclass
class Squad:
    players: list = field(default_factory=list)  # list[Player]

    @property
    def available(self) -> list:
        return list(self.players)

    def __len__(self) -> int:
        return len(self.players)
