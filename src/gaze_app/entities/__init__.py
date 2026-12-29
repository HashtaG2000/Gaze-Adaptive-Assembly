"""Pydantic data models."""
from gaze_app.entities.aoi import ALL_AOIS, CONTENT_ELEMENTS, ELEMENT_AOIS, HIDEABLE_ELEMENTS, PSEUDO_AOIS
from gaze_app.entities.content import MediaCatalog, MediaItem, Survey, SurveyItem
from gaze_app.entities.gaze import GazeSample, StepEvent
from gaze_app.entities.instruction import InstructionSet, InstructionSettings, Media, Step, base_structure_errors
from gaze_app.entities.llm import ValidationOutcome
from gaze_app.entities.logs import (
    DecisionRecord, LLMCallRecord, ObservationRecord, SessionMeta, StateTransitionRecord, SurveyRecord,
    VerificationRecord,
)
from gaze_app.entities.metrics import RunSummary, RunTotals, StepMetrics
from gaze_app.entities.verification import VerificationResult
