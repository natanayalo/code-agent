"""Repository interfaces backed by SQLAlchemy sessions."""

from repositories.session import (
    create_engine_from_url,
    create_session_factory,
    session_scope,
)
from repositories.sqlalchemy import (
    ArtifactRepository,
    HumanInteractionRepository,
    InboundDeliveryRepository,
    MemoryAdmissionDecisionRepository,
    MemoryProposalRepository,
    ObservationRepository,
    OperationalHealthRepository,
    PersonalMemoryRepository,
    ProjectMemoryRepository,
    ProposalRepository,
    RuntimeCutoverRepository,
    SessionRepository,
    SessionStateRepository,
    TaskRepository,
    TaskTimelineRepository,
    TemporalCommandRepository,
    TemporalTaskStateRepository,
    UserRepository,
    WorkerNodeRepository,
    WorkerRunRepository,
)
from repositories.sqlalchemy_bridge_tasks import (
    BridgeObservedTaskRecord,
    BridgeTaskAttributionRecord,
    BridgeTaskObservationRepository,
)
from repositories.sqlalchemy_capacity import ExecutionCapacityPermitRepository
from repositories.sqlalchemy_client_tokens import (
    ScopedClientTokenAlreadyRevokedError,
    ScopedClientTokenRepository,
)
from repositories.sqlalchemy_plan import ExecutionPlanRepository
from repositories.sqlalchemy_readiness_alerts import ReadinessAlertRepository
from repositories.worker_reliability import WorkerReliabilityRepository

__all__ = [
    "ArtifactRepository",
    "BridgeObservedTaskRecord",
    "BridgeTaskAttributionRecord",
    "BridgeTaskObservationRepository",
    "ExecutionPlanRepository",
    "ExecutionCapacityPermitRepository",
    "HumanInteractionRepository",
    "InboundDeliveryRepository",
    "MemoryAdmissionDecisionRepository",
    "MemoryProposalRepository",
    "ObservationRepository",
    "OperationalHealthRepository",
    "ReadinessAlertRepository",
    "WorkerReliabilityRepository",
    "ScopedClientTokenAlreadyRevokedError",
    "ScopedClientTokenRepository",
    "PersonalMemoryRepository",
    "ProjectMemoryRepository",
    "ProposalRepository",
    "RuntimeCutoverRepository",
    "SessionRepository",
    "SessionStateRepository",
    "TaskRepository",
    "TemporalTaskStateRepository",
    "TemporalCommandRepository",
    "TaskTimelineRepository",
    "UserRepository",
    "WorkerNodeRepository",
    "WorkerRunRepository",
    "create_engine_from_url",
    "create_session_factory",
    "session_scope",
]
