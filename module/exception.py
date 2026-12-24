class CampaignEnd(Exception):
    pass


class MapDetectionError(Exception):
    pass


class MapWalkError(Exception):
    pass


class MapEnemyMoved(Exception):
    pass


class CampaignNameError(Exception):
    pass


class ScriptError(Exception):
    # This is likely to be a mistake of developers, but sometimes a random issue
    pass


class ScriptEnd(Exception):
    pass


class GameStuckError(Exception):
    pass


class FosterPreflightUnclear(GameStuckError):
    """尚未点击任何式神，不能安全完成本轮寄养准备。"""


class GameBugError(Exception):
    # An error has occurred in Azur Lane game client. Alas is unable to handle.
    # A restart should fix it.
    pass


class GameTooManyClickError(Exception):
    pass


class EmulatorNotRunningError(Exception):
    pass


class GameNotRunningError(Exception):
    pass


class GamePageUnknownError(Exception):
    pass


class RequestHumanTakeover(Exception):
    # Request human takeover
    # Alas is unable to handle such error, probably because of wrong settings.
    pass


class TaskEnd(Exception):
    pass


class OrchestratorSignalError(RuntimeError):
    """Base class for orchestrator runtime signals (displacement, offline, entry block)."""


class RotationError(RuntimeError):
    """Error raised while switching accounts or verifying role identity."""


class HardStopError(RotationError):
    """Unrecoverable identity or account ambiguity error that must hard-stop the role."""


class IdentityMismatchError(HardStopError):
    """Observed in-game role UID conflicts with the persisted role identity."""


class AmbiguousAccountError(HardStopError):
    """Duplicate account display names prevent safe account selection."""


# Exceptions that task recovery / cleanup blocks MUST NEVER swallow.
CRITICAL_TASK_EXCEPTIONS = (
    TaskEnd,
    RequestHumanTakeover,
    GameNotRunningError,
    EmulatorNotRunningError,
    OrchestratorSignalError,
    HardStopError,
)

