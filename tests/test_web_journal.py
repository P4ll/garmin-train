import re
from xml.etree import ElementTree

import pytest

from garmin_train.repositories import files
from garmin_train.web import GarminRepository, create_app


@pytest.fixture
def journal_client(tmp_path, monkeypatch):
    def forbid_garmin(*_args):
        pytest.fail("Viewing the journal must not open a Garmin session")

    monkeypatch.setattr(GarminRepository, "resume", forbid_garmin)
    app = create_app(tmp_path)
    app.config.update(TESTING=True, SERVER_NAME="127.0.0.1")
    return app.test_client()


def _save(root, ident, day, title, sets=(), **extra):
    files.save_workout(root, ident, {
        "date": day, "activity_id": ident, "program": title, "sets": list(sets), **extra,
    })


def _workout_links(html):
    return [int(ident) for ident in re.findall(r'href="/workouts/(\d+)"', html)]


def _svg(html, metric):
    match = re.search(rf'<svg[^>]*aria-labelledby="{metric}-title"[^>]*>.*?</svg>', html, re.DOTALL)
    return ElementTree.fromstring(match.group()) if match else None


def test_journal_empty_and_literal_casefolded_search_with_inclusive_pagination(journal_client, tmp_path):
    assert "пока нет тренировок" in journal_client.get("/journal").text
    with_set = [[1, "Подъём 100%", 8, 25, None]]
    for ident in range(101, 123):
        _save(tmp_path, ident, "2026-11-02", f"Верх {ident}", with_set)
    _save(tmp_path, 123, "2026-11-01", "До периода", with_set)
    _save(tmp_path, 124, "2026-11-03", "После периода", with_set)
    _save(tmp_path, 125, "2026-11-02", "Спина без подходов")
    filters = {"q": "ПОДЪЕМ 100%", "date_from": "2026-11-02", "date_to": "2026-11-02"}

    first = journal_client.get("/journal", query_string=filters)
    assert first.status_code == 200
    assert _workout_links(first.text) == list(range(122, 102, -1))
    assert "rel=\"next\"" in first.text
    assert "date_from=2026-11-02" in first.text
    assert "100%25" in first.text
    second = journal_client.get("/journal", query_string=filters | {"page": 2})
    assert _workout_links(second.text) == [102, 101]
    assert 'rel="prev"' in second.text and 'rel="next"' not in second.text
    assert "На этой странице нет тренировок" in journal_client.get("/journal", query_string=filters | {"page": 3}).text
    assert _workout_links(journal_client.get("/journal?q=спина").text) == [125]
    assert _workout_links(journal_client.get("/journal?q=%25").text) == [124, *range(122, 103, -1)]
    assert "Тренировки не найдены" in journal_client.get("/journal?q=ноги").text


@pytest.mark.parametrize(("path", "params"), [
    ("/journal", {"date_from": "2026-11-31"}),
    ("/journal", {"date_from": "20261102"}),
    ("/journal", {"date_from": "2026-11-03", "date_to": "2026-11-02"}),
    ("/journal", {"page": "0"}),
    ("/journal", {"page": "9999999999999999999"}),
    ("/progress", {"date_to": "2026-01-99"}),
    ("/progress", {"date_from": "2026-03-01", "date_to": "2026-01-01"}),
])
def test_invalid_bounds_return_focused_form_error(journal_client, path, params):
    response = journal_client.get(path, query_string=params)
    assert response.status_code == 400
    assert 'role="alert"' in response.text
    assert f'action="{path}"' in response.text


def test_detail_preserves_set_order_escapes_labels_and_links_prior_program(journal_client, tmp_path):
    title = "<script>Заголовок</script>"
    label = "<img src=x>"
    _save(tmp_path, 10, "2026-11-01", title)
    _save(tmp_path, 11, "2026-11-02", title, [[1, "Жим", 4, 10, None]])
    _save(tmp_path, 12, "2026-11-02", title, [
        [7, label, None, 0, 5.5], [3, label, 8, None, None],
        [2, "", None, None, None], [4, label, 9, 40, 11],
    ])
    _save(tmp_path, 13, "2026-11-03", title)

    response = journal_client.get("/workouts/12")
    assert response.status_code == 200
    html = response.text
    assert '<script>Заголовок</script>' not in html and '&lt;script&gt;Заголовок&lt;/script&gt;' in html
    assert '<img src=x>' not in html and html.count('&lt;img src=x&gt;</h2>') == 2
    assert re.findall(r'<th scope="row">(\d+)</th>', html) == ["7", "3", "2", "4"]
    assert re.search(r"<td>—</td>\s*<td>0</td>\s*<td>5.5</td>", html)
    assert "Упражнение без названия" in html
    assert 'href="/workouts/12/edit"' in html and 'href="/programs/new?activity_id=12"' in html
    assert 'href="/progress?exercise=%3Cimg+src%3Dx%3E"' in html
    assert _workout_links(html) == [11]
    assert "Подходов: 1 тогда, 4 сейчас." in html
    assert "unsafe-inline" not in response.headers["Content-Security-Policy"]
    assert "В локальной записи нет подходов" in journal_client.get("/workouts/10").text


@pytest.mark.parametrize("activity_id", [0, 404, 2**63])
def test_detail_missing_or_outside_sqlite_ids(journal_client, activity_id):
    assert journal_client.get(f"/workouts/{activity_id}").status_code == 404


def test_progress_renders_data_points_with_date_spacing_and_keeps_only_matching_same_day_links(journal_client, tmp_path):
    exercise = "Моя тяга"
    _save(tmp_path, 100, "2026-11-02", "Первая", [
        [1, exercise, 10, 40, None], [2, exercise, None, 60, None], [3, exercise, 12, None, None],
    ])
    _save(tmp_path, 101, "2026-11-03", "Только повторы", [[1, exercise, 3, None, None]])
    _save(tmp_path, 102, "2026-11-07", "Последняя", [[1, exercise, 8, 50, None], [2, exercise, 14, 45, None]])
    _save(tmp_path, 103, "2026-11-07", "Другое упражнение", [[1, "Другое", 9, 30, None]])
    _save(tmp_path, 104, "2026-11-07", "В тот же день", [[1, exercise, 1, 20, None]])
    _save(tmp_path, 105, "2026-11-08", "Вне периода", [[1, exercise, 35, 120, None]])

    result = journal_client.get("/progress", query_string={"exercise": exercise, "date_to": "2026-11-07"})
    assert result.status_code == 200
    assert _workout_links(result.text) == [104, 102, 101, 100]
    assert "400 кг" in result.text and "неполный" in result.text and "1050 кг" in result.text
    for metric in ("weight", "reps", "volume"):
        svg = _svg(result.text, metric)
        assert svg.attrib["role"] == "img" and svg.find("desc").attrib["id"] == f"{metric}-desc"
        assert svg.find("title").text
    assert [float(point.attrib["cx"]) for point in _svg(result.text, "reps").findall("circle")] == [52, 104, 312]
    for metric in ("weight", "volume"):
        chart = _svg(result.text, metric)
        assert len(chart.findall("circle")) == 2
        path = chart.find("path[@class='journal-chart-series']").attrib["d"]
        assert path.count("M") == 2 and "L" not in path
    assert '/static/journal.css' in result.text


def test_progress_handles_unknown_metrics_and_formats_preferred_units(journal_client, tmp_path):
    files.write_json(tmp_path / "preferences.json", {"pounds": True})
    exercise = "Мой подъём"
    _save(tmp_path, 100, "2026-11-02", "Только повторы", [[1, exercise, 3, None, None]])
    assert "Введи точное название" in journal_client.get("/progress").text
    assert "нет записей" in journal_client.get("/progress?exercise=unrecorded").text
    progress_url = "/progress"
    partial = journal_client.get(progress_url, query_string={"exercise": exercise}).text
    assert _svg(partial, "weight") is None and _svg(partial, "volume") is None
    assert float(_svg(partial, "reps").find("circle").attrib["cx"]) == 182
    assert partial.count("Нет измерений за этот период") == 2

    _save(tmp_path, 101, "2026-11-03", "С весом", [[1, exercise, 10, 10, None]])
    _save(tmp_path, 102, "2026-11-04", "Без нагрузки", [[1, exercise, 7, 0, None]])
    text = journal_client.get(progress_url, query_string={"exercise": exercise, "date_from": "2026-11-03"}).text
    assert "220,46 фунт." in text and "22,05 фунт." in text
    assert "22,05" in journal_client.get("/workouts/101").text
    assert _svg(text, "weight").find("title").text.endswith("фунт.")
    assert len(_svg(text, "volume").findall("circle")) == 2
    assert _workout_links(text) == [102, 101]


def test_progress_does_not_merge_ambiguous_exercises(journal_client, tmp_path):
    exercise = "Мой особый жим"
    for ident, variant in [(11, "BARBELL_BENCH_PRESS"), (12, "DUMBBELL_BENCH_PRESS")]:
        _save(tmp_path, ident, "2026-11-02", "Жим", [[1, exercise, 4, 10, None]],
              note_only=[], label_keys=[[1, None, "BENCH_PRESS", variant]])
    response = journal_client.get("/progress", query_string={"exercise": exercise})
    assert response.status_code == 400
    assert "BARBELL_BENCH_PRESS" in response.text and "DUMBBELL_BENCH_PRESS" in response.text
    assert 'role="alert"' in response.text
