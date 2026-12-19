import re
from datetime import date
from html import unescape
from xml.etree import ElementTree

import pytest
from garmin_helpers import GarminReads
from web_helpers import field

from garmin_train.application import plan
from garmin_train.repositories import files

pytestmark = pytest.mark.usefixtures("no_garmin")


def _save(root, ident, day, title, sets=(), **extra):
    files.save_workout(root, ident, {
        "date": day, "activity_id": ident, "program": title, "sets": list(sets), **extra,
    })


def _workout_links(html):
    return [int(ident) for ident in re.findall(r'href="/workouts/(\d+)"', html)]


def _svg(html, metric):
    match = re.search(rf'<svg[^>]*aria-labelledby="{metric}-title"[^>]*>.*?</svg>', html, re.DOTALL)
    return ElementTree.fromstring(match.group()) if match else None


def test_local_rename_survives_sync_without_changing_sets_or_plan(client, tmp_path, calendar):
    day = date(2026, 12, 2)
    api = GarminReads({11: {"exerciseSets": [
        {"setType": "ACTIVE", "messageIndex": 0, "repetitionCount": 8, "weight": 45000},
    ]}})
    assert api.sync(tmp_path).with_sets == 1
    plan.save_week(calendar, date(2026, 11, 30), {day: "back"})
    plan.link_activity(calendar, day, 11)
    before = files.read_workout(tmp_path, 11)
    page = client.get("/workouts/11")
    form = {"target": "journal", "name": "  Спина <вечер>  ", "original": field(page, "original")}
    url = "/workouts/11/rename"
    assert client.post(url, data=form).status_code == 403
    form["csrf"] = field(page, "csrf")
    saved = client.post(url, data=form, follow_redirects=True)
    assert saved.status_code == 200 and "<h1>Спина &lt;вечер&gt;</h1>" in saved.text
    assert client.post(url, data=form | {"name": "Старая вкладка"}).status_code == 409
    assert api.sync(tmp_path).with_sets == 1
    after = files.read_workout(tmp_path, 11)
    assert after["sets"] == before["sets"] and after["program"] == "Спина <вечер>"
    assert _workout_links(client.get("/journal?q=вечер").text) == [11]
    assert calendar.scheduled_workouts(day, day)[day] == ("Спина", True)
    assert "Спина &lt;вечер&gt;" in client.get("/calendar?week=2026-12-02").text


@pytest.mark.parametrize("name", [" ", "День\nног", "x" * 161, "Жим\x00"])
def test_invalid_rename_keeps_title(client, tmp_path, name):
    _save(tmp_path, 12, "2026-12-02", "До")
    page = client.get("/workouts/12")
    form = {"csrf": field(page, "csrf"), "target": "journal", "original": "До", "name": name}
    assert client.post("/workouts/12/rename", data=form).status_code == 400
    assert files.read_workout(tmp_path, 12)["program"] == "До"


def test_journal_empty_and_literal_casefolded_search_with_inclusive_pagination(client, tmp_path):
    assert "пока нет тренировок" in client.get("/journal").text
    with_set = [[1, "Подъём 100%", 8, 25, None]]
    for ident in range(101, 123):
        _save(tmp_path, ident, "2026-11-02", f"Верх {ident}", with_set)
    _save(tmp_path, 123, "2026-11-01", "До периода", with_set)
    _save(tmp_path, 124, "2026-11-03", "После периода", with_set)
    _save(tmp_path, 125, "2026-11-02", "Спина без подходов")
    filters = {"q": "ПОДЪЕМ 100%", "date_from": "2026-11-02", "date_to": "2026-11-02"}

    first = client.get("/journal", query_string=filters)
    assert first.status_code == 200
    assert _workout_links(first.text) == list(range(122, 102, -1))
    next_page = re.search(r'<a\b(?=[^>]*rel="next")[^>]*href="([^"]+)"', first.text)
    assert next_page
    second = client.get(unescape(next_page[1]))
    assert _workout_links(second.text) == [102, 101]
    assert 'rel="prev"' in second.text and 'rel="next"' not in second.text
    assert "На этой странице нет тренировок" in client.get("/journal", query_string=filters | {"page": 3}).text
    assert _workout_links(client.get("/journal?q=спина").text) == [125]
    assert _workout_links(client.get("/journal?q=%25").text) == [124, *range(122, 103, -1)]
    assert "Тренировки не найдены" in client.get("/journal?q=ноги").text


def test_journal_uses_prior_best_outside_filter_and_counts_unmatched_sets(client, tmp_path, calendar):
    day = date(2026, 11, 2)
    template = tmp_path / "gym.txt"
    template.write_text("# Зал\nМоя тяга — 1 подход\n", encoding="utf-8")
    plan.save_week(calendar, day, {day: str(template)})
    _save(tmp_path, 10, "2026-11-01", "Раньше", [[1, "Моя тяга", 8, 20, None]])
    _save(tmp_path, 11, str(day), "Зал", [
        [1, "Моя тяга", 7, 25, None], [2, "Другое", 4, 10, None], [3, "UNKNOWN", None, None, 30],
    ])
    plan.link_activity(calendar, day, 11)
    _save(tmp_path, 12, "2026-11-03", "Позже", [[1, "Моя тяга", 10, 50, None]])

    page = client.get("/journal?q=Зал").text
    assert _workout_links(page) == [11]
    assert "215 кг" in page and "Объём неполный" in page
    assert "Рекорды: 1" in page and "Проверить: 2" in page

    _save(tmp_path, 13, str(day), "В тот же день", [[1, "Моя тяга", 6, 20, None]])
    assert "Рекорды: 1" not in client.get("/journal?q=Зал").text


@pytest.mark.parametrize(("path", "params"), [
    ("/journal", {"date_from": "2026-11-31"}),
    ("/journal", {"date_from": "20261102"}),
    ("/journal", {"date_from": "2026-11-03", "date_to": "2026-11-02"}),
    ("/journal", {"page": "0"}),
    ("/journal", {"page": "9999999999999999999"}),
    ("/progress", {"date_to": "2026-01-99"}),
    ("/progress", {"date_from": "2026-03-01", "date_to": "2026-01-01"}),
])
def test_invalid_bounds_return_focused_form_error(client, path, params):
    response = client.get(path, query_string=params)
    assert response.status_code == 400
    assert 'role="alert"' in response.text
    assert f'action="{path}"' in response.text


def test_detail_preserves_set_order_escapes_labels_and_links_prior_program(client, tmp_path):
    title = "<script>Заголовок</script>"
    label = "<img src=x>"
    _save(tmp_path, 10, "2026-11-01", title)
    _save(tmp_path, 11, "2026-11-02", title, [[1, "Жим", 4, 10, None]])
    _save(tmp_path, 12, "2026-11-02", title, [
        [7, label, None, 0, 5.5], [3, label, 8, None, None],
        [2, "", None, None, None], [4, label, 9, 40, 11],
    ])
    _save(tmp_path, 13, "2026-11-03", title)

    response = client.get("/workouts/12")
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
    assert "В локальной записи нет подходов" in client.get("/workouts/10").text


@pytest.mark.parametrize("activity_id", [0, 404, 2**63])
def test_detail_missing_or_outside_sqlite_ids(client, activity_id):
    assert client.get(f"/workouts/{activity_id}").status_code == 404


def test_progress_renders_data_points_with_date_spacing_and_keeps_only_matching_same_day_links(client, tmp_path):
    exercise = "Моя тяга"
    _save(tmp_path, 100, "2026-11-02", "Первая", [
        [1, exercise, 10, 40, None], [2, exercise, None, 60, None], [3, exercise, 12, None, None],
    ])
    _save(tmp_path, 101, "2026-11-03", "Только повторы", [[1, exercise, 3, None, None]])
    _save(tmp_path, 102, "2026-11-07", "Последняя", [[1, exercise, 8, 50, None], [2, exercise, 14, 45, None]])
    _save(tmp_path, 103, "2026-11-07", "Другое упражнение", [[1, "Другое", 9, 30, None]])
    _save(tmp_path, 104, "2026-11-07", "В тот же день", [[1, exercise, 1, 20, None]])
    _save(tmp_path, 105, "2026-11-08", "Вне периода", [[1, exercise, 35, 120, None]])

    result = client.get("/progress", query_string={"exercise": exercise, "date_to": "2026-11-07"})
    assert result.status_code == 200
    assert _workout_links(result.text) == [104, 102, 101, 100]
    assert "400 кг" in result.text and "неполный" in result.text and "1050 кг" in result.text
    for metric in ("weight", "reps", "volume"):
        svg = _svg(result.text, metric)
        assert svg.attrib["role"] == "img" and svg.find("desc").attrib["id"] == f"{metric}-desc"
        assert svg.find("title").text
    first, second, last = [float(point.attrib["cx"]) for point in _svg(result.text, "reps").findall("circle")]
    assert first < second < last
    assert (second - first) / (last - first) == pytest.approx(1 / 5, abs=0.001)
    for metric in ("weight", "volume"):
        chart = _svg(result.text, metric)
        assert len(chart.findall("circle")) == 2
        path = chart.find("path[@class='journal-chart-series']").attrib["d"]
        assert path.count("M") == 2 and "L" not in path


def test_progress_handles_unknown_metrics_and_formats_preferred_units(client, tmp_path):
    files.write_json(tmp_path / "preferences.json", {"pounds": True})
    exercise = "Мой подъём"
    _save(tmp_path, 100, "2026-11-02", "Только повторы", [[1, exercise, 3, None, None]])
    assert "Введи точное название" in client.get("/progress").text
    assert "нет записей" in client.get("/progress?exercise=unrecorded").text
    progress_url = "/progress"
    partial = client.get(progress_url, query_string={"exercise": exercise}).text
    assert _svg(partial, "weight") is None and _svg(partial, "volume") is None
    reps = _svg(partial, "reps")
    point, = reps.findall("circle")
    assert point.attrib["cx"] == reps.find("text[@text-anchor='middle']").attrib["x"]
    assert partial.count("Нет измерений за этот период") == 2

    _save(tmp_path, 101, "2026-11-03", "С весом", [[1, exercise, 10, 10, None]])
    _save(tmp_path, 102, "2026-11-04", "Без нагрузки", [[1, exercise, 7, 0, None]])
    text = client.get(progress_url, query_string={"exercise": exercise, "date_from": "2026-11-03"}).text
    assert "220,46 фунт." in text and "22,05 фунт." in text
    assert "22,05" in client.get("/workouts/101").text
    assert _svg(text, "weight").find("title").text.endswith("фунт.")
    assert len(_svg(text, "volume").findall("circle")) == 2
    assert _workout_links(text) == [102, 101]


def test_progress_offers_recorded_variants_and_inspects_only_the_selected_one(client, tmp_path):
    for ident, variant in [(11, "BARBELL_BENCH_PRESS"), (12, "DUMBBELL_BENCH_PRESS")]:
        _save(tmp_path, ident, f"2026-11-{ident}", "Жим", [[1, "Мой особый жим", 4, 10, None]],
              note_only=[], label_keys=[[1, None, "BENCH_PRESS", variant]])
    response = client.get("/progress")
    assert response.status_code == 200
    assert 'value="BENCH_PRESS/BARBELL_BENCH_PRESS"' in response.text
    assert 'value="BENCH_PRESS/DUMBBELL_BENCH_PRESS"' in response.text
    assert _workout_links(response.text) == [12]
    assert _svg(response.text, "volume").find("circle/title").text == "12.11.2026 · 40 кг"


def test_progress_does_not_merge_ambiguous_exercises(client, tmp_path):
    exercise = "Мой особый жим"
    for ident, variant in [(11, "BARBELL_BENCH_PRESS"), (12, "DUMBBELL_BENCH_PRESS")]:
        _save(tmp_path, ident, "2026-11-02", "Жим", [[1, exercise, 4, 10, None]],
              note_only=[], label_keys=[[1, None, "BENCH_PRESS", variant]])
    response = client.get("/progress", query_string={"exercise": exercise})
    assert response.status_code == 400
    assert "BARBELL_BENCH_PRESS" in response.text and "DUMBBELL_BENCH_PRESS" in response.text
    assert 'role="alert"' in response.text
