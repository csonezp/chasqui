from typing import Annotated, Literal

from pydantic import Field, field_validator, model_serializer, model_validator

from chasqui.config import Model

Score = Annotated[float, Field(ge=0, le=100)]
ConfidenceLevel = Literal["high", "medium", "low"]


def scores_for_prompt(snapshot):
    """Carry forward scores without turning a previous model's commentary into evidence."""
    if snapshot is None:
        return None
    return {key: value for key, value in snapshot.items() if key != "update_reasoning"}


def normalize_trail_breakdown(raw):
    """Normalize legacy 4-dim (`road_base`) or new 5-dim (`aerobic_base` + `downhill_control`) trail breakdown."""
    if not isinstance(raw, dict):
        return None
    d = dict(raw)
    if "aerobic_base" not in d and "road_base" in d:
        d["aerobic_base"] = d.pop("road_base")
    elif "road_base" in d:
        d.pop("road_base")
    if "downhill_control" not in d:
        peers = [
            float(d[k])
            for k in ("climbing", "trail_gap_efficiency", "mountain_endurance")
            if isinstance(d.get(k), (int, float))
        ]
        fallback = sum(peers) / len(peers) if peers else float(d.get("aerobic_base", 50.0))
        d["downhill_control"] = round(fallback, 1)
    return d


class Quality(Model):
    heart_rate_control: Score
    pacing_stability: Score
    aerobic_decoupling: Score
    running_form: Score
    training_fit: Score


ItraScoreModel = Literal["wr_v2", "course_refit_v1", "legacy"]


class SingleItraScore(Model):
    estimate_method: ItraScoreModel | None = None
    realized_score: int = Field(ge=0, le=1000)
    range_low: int | None = Field(default=None, ge=0, le=1000)
    range_high: int | None = Field(default=None, ge=0, le=1000)
    potential_score: int | None = Field(default=None, ge=0, le=1000)
    km_effort: float = Field(ge=0)
    category: Literal["XXS", "XS", "S", "M", "L", "XL", "XXL"]
    itra_points: int = Field(ge=0, le=6)
    duration_basis: Literal["elapsed", "moving"]

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        for opt_key in ("estimate_method", "range_low", "range_high"):
            if getattr(self, opt_key) is None:
                data.pop(opt_key, None)
        return data


class OverallItraIndex(Model):
    estimate_method: ItraScoreModel | None = None
    score: int = Field(ge=0, le=1000)
    range_low: int = Field(ge=0, le=1000)
    range_high: int = Field(ge=0, le=1000)
    tier_label_zh: str
    model_score: int = Field(ge=0, le=1000)
    history_best5_score: int | None = Field(default=None, ge=0, le=1000)
    sample_count_36m: int = Field(default=0, ge=0)
    source: Literal["model_only", "hybrid", "race_anchored"]
    category_scores: dict[str, int]

    @field_validator("category_scores", mode="before")
    @classmethod
    def _drop_null_category_scores(cls, value):
        if isinstance(value, dict):
            return {k: v for k, v in value.items() if v is not None}
        return value

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.estimate_method is None:
            data.pop("estimate_method", None)
        return data


class SingleScores(Model):
    ability_score: Score
    ability_score_road_equiv: Score
    quality_score: Score
    quality_breakdown: Quality
    itra_score: SingleItraScore | None = None


class Dimensions(Model):
    endurance: Score
    speed: Score
    aerobic_efficiency: Score
    running_economy: Score
    consistency: Score


class Trail(Model):
    aerobic_base: Score
    climbing: Score
    trail_gap_efficiency: Score
    mountain_endurance: Score
    downhill_control: Score

    @model_validator(mode="before")
    @classmethod
    def _compat_legacy_keys(cls, data):
        if isinstance(data, dict):
            return normalize_trail_breakdown(data)
        return data


class Estimates(Model):
    five_k: str = Field(alias="5k")
    ten_k: str = Field(alias="10k")
    half_marathon: str
    marathon: str


class TrailEstimates(Model):
    trail_20k: str = Field(alias="20k")
    trail_30k: str = Field(alias="30k")
    trail_50k: str = Field(alias="50k")
    trail_100k: str = Field(alias="100k")


class Overall(Model):
    road_ability_score: Score
    road_delta: float
    road_confidence: ConfidenceLevel
    road_five_dimensions: Dimensions
    estimated_race_times: Estimates
    trail_ability_score: Score
    trail_delta: float
    trail_confidence: ConfidenceLevel
    trail_breakdown: Trail
    estimated_trail_times: TrailEstimates
    itra_index: OverallItraIndex | None = None
    update_reasoning: str

    @model_validator(mode="before")
    @classmethod
    def _compat_legacy_overall(cls, data):
        if isinstance(data, dict):
            d = dict(data)
            d.setdefault("road_confidence", "medium")
            if "estimated_trail_times" not in d:
                d["estimated_trail_times"] = {
                    "20k": "—",
                    "30k": "—",
                    "50k": "—",
                    "100k": "—",
                }
            return d
        return data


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
