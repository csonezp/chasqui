from typing import Annotated, Literal

from pydantic import Field

from chasqui.config import Model

Score = Annotated[float, Field(ge=0, le=100)]


def scores_for_prompt(snapshot):
    """Carry forward scores without turning a previous model's commentary into evidence."""
    if snapshot is None:
        return None
    return {key: value for key, value in snapshot.items() if key != "update_reasoning"}


class Quality(Model):
    heart_rate_control: Score
    pacing_stability: Score
    aerobic_decoupling: Score
    running_form: Score
    training_fit: Score


class SingleScores(Model):
    ability_score: Score
    ability_score_road_equiv: Score
    quality_score: Score
    quality_breakdown: Quality


class Dimensions(Model):
    endurance: Score
    speed: Score
    aerobic_efficiency: Score
    running_economy: Score
    consistency: Score


class Trail(Model):
    road_base: Score
    climbing: Score
    trail_gap_efficiency: Score
    mountain_endurance: Score


class Estimates(Model):
    five_k: str = Field(alias="5k")
    ten_k: str = Field(alias="10k")
    half_marathon: str
    marathon: str


class Overall(Model):
    road_ability_score: Score
    road_delta: float
    road_five_dimensions: Dimensions
    estimated_race_times: Estimates
    trail_ability_score: Score
    trail_delta: float
    trail_confidence: Literal["high", "medium", "low"]
    trail_breakdown: Trail
    update_reasoning: str


class Review(Model):
    headline: str
    summary: str
    highlights: list[str]
    issues: list[str]
    next_workout_suggestion: str
    recovery_tip: str


class SingleEvaluationOutput(Model):
    schema_version: Literal["1.0"]
    run_type_inferred: str
    run_type_label_zh: str
    single_scores: SingleScores
    overall_scores_update: Overall
    ai_review: Review


class WindowItem(Model):
    activity_id: str
    evaluation: SingleEvaluationOutput


class WindowBatchEvaluationOutput(Model):
    items: list[WindowItem]


class ReviewOnlyOutput(Model):
    ai_review: Review


class WindowReviewItem(Model):
    activity_id: str
    ai_review: Review


class WindowBatchReviewOnlyOutput(Model):
    items: list[WindowReviewItem]


class BaselineReportOutput(Model):
    headline: str
    summary: str
    recommendations: list[str]


class PeriodicReportOutput(Model):
    headline: str
    summary: str
    highlights: list[str]
    fatigue_and_risk: str
    next_period_focus: list[str]
    markdown_body: str
