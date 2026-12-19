from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from functools import cache
from typing import cast

from garmin_train.application.ports import TrainingHistory
from garmin_train.domain import coach, matching, progress, trends
from garmin_train.domain.activity import kg
from garmin_train.domain.catalog import Catalog, ExerciseCode, normalize, parse_code
from garmin_train.domain.plan import Slot
from garmin_train.domain.programs import Exercise, is_warmup, program_name
from garmin_train.domain.workout import WorkoutLog, WorkoutSet

type ReviewPlan = tuple[Slot, str, list[Exercise], bool]


def select_plan(
    log: WorkoutLog, plans: list[ReviewPlan], catalog: Catalog, *, by_title: bool = True
) -> ReviewPlan | None:
    if not plans:
        return None
    if plans[0][0].activity_id == log["activity_id"]:
        return plans[0]
    # Recurring slots for the same program should not compete with each other.
    candidates: dict[str, ReviewPlan] = {}
    day = date.fromisoformat(log["date"])
    for plan in sorted(plans, key=lambda item: abs(item[0].day - day)):
        candidates.setdefault(plan[0].program, plan)
    selected = matching.choose(log, {key: entry[2] for key, entry in candidates.items()}, catalog)
    if selected is not None:
        return candidates[selected]
    if not by_title:
        return None
    title = normalize(log.get("program", ""))
    if not title:
        return None
    titled = [
        entry
        for entry in candidates.values()
        if title in (normalize(entry[1]), normalize(program_name(entry[0].program)))
    ]
    return titled[0] if len(titled) == 1 and titled[0][0].day == day else None


@dataclass(frozen=True)
class ExerciseReview:
    name: str
    rows: list[WorkoutSet]
    planned: int | None
    targets: list[tuple[int | None, float | None]]
    deviations: list[int]
    trend: trends.Trend
    advice: coach.Recommendation | None


@dataclass(frozen=True)
class Review:
    plan: ReviewPlan | None
    exercises: list[ExerciseReview]
    matched: int
    total: int
    reordered: bool
    check: list[tuple[WorkoutSet, str | None]]
    volume: float | None
    partial: bool
    change: float | None
    previous: WorkoutLog | None
    records: int


def _volume_change(current: float | None, previous: WorkoutLog) -> float | None:
    baseline, partial = trends.volume(previous)
    if current is None or partial or not baseline:
        return None
    return round((current / baseline - 1) * 100, 1)


@dataclass(frozen=True)
class _ReviewSets:
    plan: ReviewPlan | None
    exercises: list[Exercise]
    grouped: list[list[WorkoutSet]]
    comparable: list[bool]
    check: list[tuple[WorkoutSet, str | None]]
    reordered: bool


def _review_sets(log: WorkoutLog, plans: list[ReviewPlan], catalog: Catalog) -> _ReviewSets:
    plan = select_plan(log, plans, catalog)
    planned_exercises = plan[2] if plan else []
    alignment = matching.align(log, planned_exercises, catalog) if planned_exercises else None
    grouped: list[list[WorkoutSet]] = [[] for _ in planned_exercises]
    extras: dict[str, int] = {}
    check = []
    for i, row in enumerate(log["sets"]):
        index = alignment.assignments[i] if alignment else None
        label = cast(str, row[1] or "")
        unknown = not label or label.upper() == "UNKNOWN"
        if unknown or not row[2] or (alignment and index is None):
            suggestion = alignment.suggestions.get(i) if alignment else None
            check.append((row, planned_exercises[suggestion].name if suggestion is not None else None))
        if index is None:
            if unknown:
                continue
            if label not in extras:
                extras[label] = len(grouped)
                grouped.append([])
            index = extras[label]
        grouped[index].append(row)

    exercises = planned_exercises.copy() if extras else planned_exercises
    for label, index in extras.items():
        code = parse_code(label, label, catalog) if label in catalog else None
        exercises.append(Exercise(label, len(grouped[index]), code))

    names = Counter(normalize(ex.name) for ex in exercises)
    comparable = [names[normalize(ex.name)] == 1 and not is_warmup(ex) for ex in exercises]
    return _ReviewSets(plan, exercises, grouped, comparable, check, bool(alignment and alignment.reordered))


@dataclass(frozen=True)
class WorkoutSummary:
    volume: float | None
    partial: bool
    records: int
    problems: int


def summarize_workouts(
    logs: Sequence[WorkoutLog],
    history: Sequence[WorkoutLog],
    plans: dict[int, list[ReviewPlan]],
    catalog: Catalog,
) -> dict[int, WorkoutSummary]:
    @cache
    def records(name: str, code: ExerciseCode | None) -> set[date] | None:
        try:
            sessions = progress.exercise_sessions(
                history, name, catalog=catalog, start=date.min, end=date.max, code=code
            )
        except ValueError:
            # A later ambiguous name must not invalidate an earlier workout.
            return None
        return trends.record_days(sessions)

    summaries = {}
    for log in logs:
        ident = log["activity_id"]
        data = _review_sets(log, plans.get(ident, []), catalog)
        day = date.fromisoformat(log["date"])
        count = 0
        for exercise, comparable in zip(data.exercises, data.comparable, strict=True):
            if comparable:
                days = records(exercise.name, exercise.code)
                count += day in days if days is not None else trends.trend(log, history, exercise, catalog).record
        volume, partial = trends.volume(log)
        summaries[ident] = WorkoutSummary(volume, partial, count, len(data.check))
    return summaries


def review_workout(
    log: WorkoutLog,
    history: Sequence[WorkoutLog],
    plans: list[ReviewPlan],
    journal: TrainingHistory,
    efforts: dict[tuple[int, int], float],
) -> Review:
    """History is newest first, through the activity's local day, including the activity."""
    catalog = journal.catalog()
    data = _review_sets(log, plans, catalog)
    plan, exercises = data.plan, data.exercises
    planned_exercises = plan[2] if plan else []
    day = date.fromisoformat(log["date"])
    increments = journal.weight_steps(plan[0].program) if plan else {}
    steps = {i: increments[ex.name] for i, ex in enumerate(exercises, 1) if ex.name in increments}
    advice = coach.recommend(
        history, exercises, catalog=catalog, today=day, steps=steps,
        plan=journal.coach_plan(plan[0].program) if plan else None, efforts=efforts,
    )
    blocks = []
    matched = total = 0
    for i, (exercise, actual, rec) in enumerate(zip(exercises, data.grouped, advice, strict=True)):
        planned = exercise.count if i < len(planned_exercises) else None
        if planned:
            total += planned
            matched += min(planned, len(actual))
        targets = [
            (values.get("repetitionCount"), kg(values.get("weight")))
            for values in exercise.measurements or ()
        ]
        deviations = [
            cast(int, row[0])
            for row, (reps, weight) in zip(actual, targets)
            if (reps is not None and reps != row[2]) or (weight is not None and weight != row[3])
        ]
        stats = (
            trends.trend(log, history, exercise, catalog)
            if data.comparable[i]
            else trends.Trend(None, False, False)
        )
        name = catalog.get(exercise.name, {}).get("name_ru") or exercise.name
        blocks.append(
            ExerciseReview(name, actual, planned, targets, deviations, stats, rec if actual else None)
        )

    previous = None
    if title := log.get("program"):
        current = log["date"], log["activity_id"]
        for item in history:
            if item.get("program") == title and (item["date"], item["activity_id"]) < current:
                previous = item
                break
    volume, partial = trends.volume(log)
    change = None
    if (
        previous
        and previous["date"] < log["date"]
        and not partial
        and (not plan or matching.choose(previous, {plan[0].program: plan[2]}, catalog))
    ):
        change = _volume_change(volume, previous)
    return Review(
        plan,
        blocks,
        matched,
        total,
        data.reordered,
        data.check,
        volume,
        partial,
        change,
        previous,
        sum(block.trend.record for block in blocks),
    )
