# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Read-only fishing intelligence primitives."""

__version__ = "1.0.6"

from .session import (
    FishingEvent,
    FishingSession,
    ObservationConfidence,
)
from .observer import (
    CaptureFrame,
    CaptureProvider,
    FixtureCaptureProvider,
    FixtureExhausted,
    FixtureOcrProvider,
    FixtureProviders,
    FixtureVisionProvider,
    FishingObservation,
    FishingObserver,
    LiveObserver,
    OCRProvider,
    OCRResult,
    OcrProvider,
    OcrResult,
    ObserverStatus,
    VisionProvider,
    VisionResult,
)
from .database import (
    CURRENT_SCHEMA_VERSION,
    VERIFICATION_STATUSES,
    CATALOG_DOMAINS,
    Database,
    LocalDatabase,
    PetitPlanetDatabase,
    active_fish,
    active_catch_entities,
    catalog_entities,
    catalog_entity_availability, catalog_entity_quality, catalog_quality_tiers,
    catalog_inventory,
    catalog_zones,
    canonical_id_for,
    catch_history,
    initialize_database,
    open_database,
    stamina_food_roi,
)
from .catch_panel import CatchPanelEvent, CatchPanelFrame, CatchPanelRecognizer, PanelOwnership, normalize_ocr_text
from .importer import CatalogCompletenessReport, CatalogImportReport, CatalogImporter, ImportIssue, validate_catalog
from .web_importer import BoundedFetcher, SourceBlocked, WebCatalogImporter, WebImportReport
from .state import FishingState, TransitionEvidence, StateTransition, StateSnapshot, FishingStateMachine, InvalidTransition
from .context import WaterContext, ContextClassifierConfig, VisualContextEvidence, ContextClassification, ContextClassifier
from .evidence import (
    ROI as EvidenceROI, VisualFrame, EvidenceDetection, EvidenceProvider, FixtureEvidenceProvider,
    OptionalOnnxEvidenceProvider, StabilizerConfig, TemporalStabilizer, ShadowShorelineDetector,
)
from .planner import ObservedFishingContext, TargetCandidate, TargetPlan, TargetPlanner
from .persistence import IntelligenceStore, EventStore
from .pipeline import AdvisoryObservation, IntelligenceSnapshot, ReadOnlyFishingIntelligence
from .user_state import USER_STATE_SCHEMA_VERSION, UserStateStore, validate_user_state
from .presentation_filter import (
    PRESENTATION_DOMAINS,
    PRESENTATION_QUALITY_ALIASES,
    filter_presentation_contents,
    filter_presentation_entries,
    filter_presentation_tiers,
    presentation_domain,
    presentation_quality_token,
)
from .status_notification import (
    StatusNotification,
    StatusNotificationGate,
    notification_from_event,
    notification_from_snapshot_entry,
)

_OVERLAY_EXPORTS = {
    "DesktopOverlay",
    "OverlayLayout",
    "OverlayRender",
    "OverlayRenderer",
    "FishingOverlayRenderer",
    "StatusBarRenderer",
    "StatusNotification",
    "StatusNotificationGate",
    "notification_from_event",
    "notification_from_snapshot_entry",
    "OverlayUnavailable",
    "OverlayViewModel",
    "StatusSections",
    "Rect",
    "run_overlay",
    "window_client_bounds",
}

_LIVE_EXPORTS = {
    "OcrUnavailable",
    "ROI",
    "RegionOfInterest",
    "Roi",
    "RoiVisionProvider",
    "TesseractOcrProvider",
    "WindowsNativeOcrProvider",
    "UnavailableOcrProvider",
    "WindowCaptureError",
    "WindowsCaptureProvider",
    "WindowsWindowCaptureProvider",
    "PanelAppearanceDetector",
    "CurrentFishFrame",
    "LiveCurrentFishAdapter",
    "UidObservation",
    "LiveUidAdapter",
    "NameAnchorOwnershipResolver",
    "DEFAULT_CAPTURE_RING_SIZE",
    "DEFAULT_CURRENT_FISH_ROI",
    "DEFAULT_UID_ROI",
    "DEFAULT_UID_REFERENCE_SIZE",
    "LiveCatchPanelAdapter",
    "observe_once",
    "optional_ocr_provider",
    "default_catch_panel_rois",
    "default_uid_roi",
    "parse_uid_text",
}

_GAMETA_EXPORTS = {
    "GametaAuthError", "GametaHashError", "GametaInvalidCode", "GametaLiveError",
    "GametaLiveProvider", "GametaPlanetSnapshot", "GametaSchemaError",
    "GametaTransportError", "normalize_star_code",
    "GametaRefreshDiagnostics", "GametaRefreshManager",
}


def __getattr__(name: str):
    if name in _OVERLAY_EXPORTS:
        from . import overlay

        value = getattr(overlay, name)
        globals()[name] = value
        return value
    if name in _LIVE_EXPORTS:
        from . import live

        value = getattr(live, name)
        globals()[name] = value
        return value
    if name in _GAMETA_EXPORTS:
        if name.startswith("GametaRefresh"):
            from . import gameta_refresh
            value = getattr(gameta_refresh, name)
        else:
            from . import gameta_live
            value = getattr(gameta_live, name)
        globals()[name] = value
        return value
    raise AttributeError(name)

__all__ = [
    "__version__",
    "FishingEvent",
    "FishingSession",
    "ObservationConfidence",
    "CaptureFrame",
    "CaptureProvider",
    "FixtureCaptureProvider",
    "FixtureExhausted",
    "FixtureOcrProvider",
    "FixtureProviders",
    "FixtureVisionProvider",
    "FishingObservation",
    "FishingObserver",
    "LiveObserver",
    "OCRProvider",
    "OCRResult",
    "OcrProvider",
    "OcrResult",
    "ObserverStatus",
    "VisionProvider",
    "VisionResult",
    "CURRENT_SCHEMA_VERSION",
    "VERIFICATION_STATUSES",
    "CATALOG_DOMAINS",
    "Database",
    "LocalDatabase",
    "PetitPlanetDatabase",
    "active_fish",
    "active_catch_entities",
    "catalog_entities",
    "catalog_entity_availability",
    "catalog_entity_quality",
    "catalog_quality_tiers",
    "catalog_inventory",
    "catalog_zones",
    "canonical_id_for",
    "catch_history",
    "initialize_database",
    "open_database",
    "stamina_food_roi",
    "CatchPanelEvent",
    "CatchPanelFrame",
    "CatchPanelRecognizer",
    "PanelOwnership",
    "normalize_ocr_text",
    "CatalogCompletenessReport",
    "CatalogImportReport",
    "CatalogImporter",
    "ImportIssue",
    "validate_catalog",
    "BoundedFetcher", "SourceBlocked", "WebCatalogImporter", "WebImportReport",
    "GametaLiveProvider", "GametaPlanetSnapshot", "GametaLiveError", "GametaInvalidCode",
    "GametaTransportError", "GametaAuthError", "GametaSchemaError", "GametaHashError", "normalize_star_code",
    "GametaRefreshDiagnostics", "GametaRefreshManager",
    "FishingState", "TransitionEvidence", "StateTransition", "StateSnapshot", "FishingStateMachine", "InvalidTransition",
    "WaterContext", "ContextClassifierConfig", "VisualContextEvidence", "ContextClassification", "ContextClassifier",
    "EvidenceROI", "VisualFrame", "EvidenceDetection", "EvidenceProvider", "FixtureEvidenceProvider",
    "OptionalOnnxEvidenceProvider", "StabilizerConfig", "TemporalStabilizer", "ShadowShorelineDetector",
    "ObservedFishingContext", "TargetCandidate", "TargetPlan", "TargetPlanner",
    "IntelligenceStore", "EventStore", "AdvisoryObservation", "IntelligenceSnapshot", "ReadOnlyFishingIntelligence",
    "USER_STATE_SCHEMA_VERSION", "UserStateStore", "validate_user_state",
    "PRESENTATION_DOMAINS", "PRESENTATION_QUALITY_ALIASES",
    "filter_presentation_contents", "filter_presentation_entries", "filter_presentation_tiers",
    "presentation_domain", "presentation_quality_token",
    "StatusNotification", "StatusNotificationGate", "notification_from_event", "notification_from_snapshot_entry",
    "OverlayLayout",
    "OverlayRender",
    "OverlayRenderer",
    "FishingOverlayRenderer",
    "StatusBarRenderer",
    "DesktopOverlay",
    "OverlayUnavailable",
    "OverlayViewModel",
    "StatusSections",
    "Rect",
    "run_overlay",
    "window_client_bounds",
    "OcrUnavailable",
    "ROI",
    "RegionOfInterest",
    "Roi",
    "RoiVisionProvider",
    "TesseractOcrProvider",
    "UnavailableOcrProvider",
    "WindowCaptureError",
    "WindowsCaptureProvider",
    "WindowsWindowCaptureProvider",
    "PanelAppearanceDetector",
    "CurrentFishFrame",
    "LiveCurrentFishAdapter",
    "UidObservation",
    "LiveUidAdapter",
    "NameAnchorOwnershipResolver",
    "DEFAULT_CAPTURE_RING_SIZE",
    "DEFAULT_CURRENT_FISH_ROI",
    "DEFAULT_UID_ROI",
    "DEFAULT_UID_REFERENCE_SIZE",
    "LiveCatchPanelAdapter",
    "observe_once",
    "optional_ocr_provider",
    "default_catch_panel_rois",
    "default_uid_roi",
    "parse_uid_text",
]
