from datetime import date
from hashlib import sha256
from json import dumps
from pathlib import Path

from flask import Response, flash, redirect, render_template, request, session, url_for

from garmin_train import plan
from garmin_train.activity import kg
from garmin_train.progress import exercise_sessions
from garmin_train.repositories import files
from garmin_train.repositories.garmin import GARMIN_ERRORS


def _watch_program(title, blocks):
    sport = {"sportTypeId": 5, "sportTypeKey": "strength_training", "displayOrder": 5}
    steps = []

    def add(kind, name, condition, key, value):
        step = {
            "type": "ExecutableStepDTO", "stepOrder": len(steps) + 1,
            "stepType": {"stepTypeId": kind, "stepTypeKey": name, "displayOrder": kind},
            "endCondition": {"conditionTypeId": condition, "conditionTypeKey": key,
                             "displayOrder": condition, "displayable": True},
            "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1},
        }
        if value is not None:
            step["endConditionValue"] = value
        steps.append(step)
        return step

    for block in blocks:
        exercise = block["exercise"]
        for index, (reps, weight) in enumerate(block["targets"]):
            step = add(3, "interval", 10, "reps", reps) if reps else add(3, "interval", 1, "lap.button", None)
            step["description"] = exercise.name
            if exercise.code:
                category, variant = exercise.code
                step.update(category=category, exerciseName=variant or "")
            if weight is not None:
                step.update(weightValue=round(weight * 1000),
                            weightUnit={"unitId": 8, "unitKey": "kilogram", "factor": 1000.0})
            if exercise.rest_seconds and index + 1 < exercise.count:
                add(5, "rest", 2, "time", exercise.rest_seconds)
    return {"workoutName": title, "sportType": sport, "estimatedDurationInSecs": 0,
            "workoutSegments": [{"segmentOrder": 1, "sportType": sport, "workoutSteps": steps}]}


def set_targets(exercise, recommendation):
    if not exercise.measurements:
        return [(None, recommendation.weight_kg)] * exercise.count
    targets = []
    for values in exercise.measurements:
        weight = kg(values["weight"]) if "weight" in values else recommendation.weight_kg
        targets.append((values.get("repetitionCount"), weight))
    return targets


def _blocks(root, exercises, recommendations, today):
    logs = list(files.workout_logs(root))
    for exercise, rec in zip(exercises, recommendations, strict=True):
        try:
            history = exercise_sessions(logs, exercise.name, start=date.min, end=today, code=exercise.code)
        except ValueError:
            history = []  # Never compare ambiguous records.
        yield {"exercise": exercise, "rec": rec, "targets": set_targets(exercise, rec),
               "last": history[-1] if history else None}


def register(app, root, parse_day, prescription, repository):
    @app.route('/gym', methods=['GET', 'POST'])
    def gym():
        today = date.today()
        day = parse_day(request.args.get('day', str(today)))
        _, confirmed, slots = plan.calendar_view(root, day, today)
        slot = next((s for s in slots if s.day == day and s.activity_id is None), None)
        if not slot or day < today:
            raise ValueError('Нет предстоящей тренировки на эту дату. Выбери день в календаре.')
        title, recs, _, exercises = prescription(root, slot, today)
        blocks = list(_blocks(root, exercises, recs, today))
        payload = _watch_program(title, blocks)
        version = sha256(dumps([str(day), payload], sort_keys=True).encode()).hexdigest()
        if request.method == 'POST':
            if request.form.get('version') != version or request.form.get('confirm') != 'yes':
                raise ValueError('Проверь актуальный план и подтверди отправку.')
            if session.get('pushed') == version:
                raise ValueError('Эта тренировка уже отправлена с этого браузера.')
            watch = repository(root)
            try:
                workout_id = watch.upload_program(payload)
            except (*GARMIN_ERRORS, ValueError):
                raise ValueError('Загрузка не подтверждена. Перед повтором проверь библиотеку Garmin Connect.') from None
            session['pushed'] = version
            try:
                watch.push_program(workout_id)
            except (*GARMIN_ERRORS, ValueError, KeyError):
                raise ValueError(f'Программа {workout_id} создана, отправка на часы не подтверждена. '
                                 'Отправь её из библиотеки Garmin Connect.') from None
            flash('Garmin принял запрос отправки. Синхронизируй часы с Garmin Connect.', 'success')
            return redirect(url_for('gym', day=day), 303)
        context = {"title": title, "blocks": blocks, "day": day, "confirmed": confirmed, "version": version}
        if request.args.get('offline') == '1':
            static = Path(app.static_folder)
            html = render_template('gym_offline.html', **context,
                                   css=(static / 'training.css').read_text(encoding='utf-8'),
                                   script=(static / 'gym.js').read_text(encoding='utf-8'))
            return Response(html, headers={'Content-Disposition': f'attachment; filename="gym-{day}.html"'})
        return render_template('gym.html', **context)
