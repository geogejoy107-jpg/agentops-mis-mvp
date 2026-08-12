"""Shared contracts for the AgentOps MIS Template Platform."""

from .contracts import (
    CORE_AUTHORITY_OBJECTS,
    CORE_AUTHORITY_IDS,
    EVENT_SCHEMA_VERSION,
    MANIFEST_SCHEMA_VERSION,
    MIGRATION_CONTRACT_VERSION,
    PROFILE_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    SHARED_API_VERSION,
    TEMPLATE_LIFECYCLE_TRANSITIONS,
    ContractViolation,
    canonical_json_sha256,
    manifest_content_sha256,
    normalize_template_id,
    validate_lifecycle_transition,
    validate_event_envelope,
    validate_product_profile,
    validate_template_manifest,
)
from .adapters import TemplateLifecycleAdapter, TemplateRegistryAdapter
from .openjiuwen_runtime import OpenJiuwenRuntimeService
from .openjiuwen_provider import OpenJiuwenGatewayProvider
from .migration import TemplateMigrationAdapter
from .outbox import CoreTransactionalOutboxAdapter
from .platform import TemplatePlatformError, TemplatePlatformService
from .protocols import CoreReceiptVerifierPort
from .sdk import (
    DEFAULT_TEMPLATE_ENTRYPOINTS,
    TemplateEntrypointRegistry,
    TemplateSDK,
    TemplateSDKRegistrationError,
)
from .trust import (
    TrustedCoreReceiptVerifier,
    TrustedManifestVerifier,
    build_core_receipt_verifier,
)

__all__ = [
    "CORE_AUTHORITY_OBJECTS",
    "CORE_AUTHORITY_IDS",
    "EVENT_SCHEMA_VERSION",
    "MANIFEST_SCHEMA_VERSION",
    "MIGRATION_CONTRACT_VERSION",
    "PROFILE_CONTRACT_VERSION",
    "RUNTIME_CONTRACT_VERSION",
    "SHARED_API_VERSION",
    "TEMPLATE_LIFECYCLE_TRANSITIONS",
    "ContractViolation",
    "CoreReceiptVerifierPort",
    "OpenJiuwenRuntimeService",
    "OpenJiuwenGatewayProvider",
    "TemplateMigrationAdapter",
    "CoreTransactionalOutboxAdapter",
    "TemplatePlatformError",
    "TemplatePlatformService",
    "TemplateLifecycleAdapter",
    "TemplateRegistryAdapter",
    "TemplateSDK",
    "TemplateEntrypointRegistry",
    "DEFAULT_TEMPLATE_ENTRYPOINTS",
    "TemplateSDKRegistrationError",
    "TrustedManifestVerifier",
    "TrustedCoreReceiptVerifier",
    "build_core_receipt_verifier",
    "canonical_json_sha256",
    "manifest_content_sha256",
    "normalize_template_id",
    "validate_lifecycle_transition",
    "validate_event_envelope",
    "validate_product_profile",
    "validate_template_manifest",
]
