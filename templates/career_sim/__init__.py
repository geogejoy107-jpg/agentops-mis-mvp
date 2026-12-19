"""Career Sim Template v1 candidate.

The package owns only Career domain state. MIS Core remains authoritative for
workspace, task, plan, run, approval, evidence, memory review and audit IDs.
"""

from .errors import CareerError, ErrorCode, IntegrationUnavailable
from .models import (
    CareerAction,
    CareerProfile,
    CareerReceipt,
    CareerState,
    CareerStateSnapshot,
    StateSnapshot,
)
from .service import CareerSimService
from .simulator import (
    CareerReplayExecutor,
    CareerReferenceReplayExecutor,
    OfficialCareerSimulatorAdapter,
    ReferenceCareerSimulator,
    VerifiedOfficialSimulatorComposition,
)

__all__ = [
    "CareerAction",
    "CareerError",
    "CareerProfile",
    "CareerReplayExecutor",
    "CareerReferenceReplayExecutor",
    "CareerReceipt",
    "CareerSimService",
    "CareerState",
    "CareerStateSnapshot",
    "ErrorCode",
    "IntegrationUnavailable",
    "OfficialCareerSimulatorAdapter",
    "ReferenceCareerSimulator",
    "VerifiedOfficialSimulatorComposition",
    "StateSnapshot",
]

__version__ = "1.0.0"
