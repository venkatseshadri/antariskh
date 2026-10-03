from enum import Enum


class DeskPhase(Enum):
    PREPARATION = "preparation"  # Scout + Researcher
    VALIDATION = "validation"  # PM capital check
    ACTION = "action"  # Executioner places orders
    MAINTENANCE = "maintenance"  # Risk Agent + Shifter monitor
    CLOSED = "closed"  # All positions squared off
