import pytest
from garmin_helpers import END, START, GarminReads, activity
from garminconnect import (
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from requests import HTTPError, Response

from garmin_train.models.sync import SyncReport
from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.sync import sync


def active_set(index=0, variant="GOBLET_SQUAT"):
    return {"setType": "ACTIVE", "messageIndex": index, "startTime": f"2026-12-02T07:00:{index:02}.0",
            "repetitionCount": 8, "weight": 22500, "duration": 28.5,
            "exercises": [{"category": "UNKNOWN", "probability": 10},
                          {"category": "SQUAT", "name": variant, "probability": 90}]}


def test_sync_filters_local_dates_and_pages_until_even_a_short_page_is_empty(tmp_path):
    api = GarminReads({
        11: {"exerciseSets": [active_set(), {"setType": "REST"}]},
        15: {"exerciseSets": [active_set() | {"weight": -1}]},
    }, pages={
        0: [activity(11, "2026-12-03 23:59:59-08:00"), activity(12, "2026-12-04 00:00:00"),
            activity(13, kind="indoor_cardio"), activity(14, "2026-11-30 23:59:59")],
        4: {"activityList": [activity(15, "2026-12-01 00:00:00")]},
        5: {"activityList": []},
    })

    assert api.sync(tmp_path) == SyncReport(total=2, with_sets=2)
    assert api.searches == [
        {"start": offset, "limit": 20, "startDate": "2026-12-01", "endDate": "2026-12-04",
         "activityType": "fitness_equipment", "activitySubType": "strength_training"}
        for offset in (0, 4, 5)
    ]
    assert api.fetched == [11, 15]
    assert Journal(tmp_path).read(11) == {
        "date": "2026-12-03", "activity_id": 11, "program": "Strength 11",
        "program_from_garmin": True, "note_only": [],
        "sets": [[1, "SQUAT/GOBLET_SQUAT", 8, 22.5, 28.5]],
        "label_keys": [[0, "2026-12-02T07:00:00", "SQUAT", "GOBLET_SQUAT"]],
    }
    assert Journal(tmp_path).read(15)["sets"][0][3] is None


def test_invalid_metadata_skips_only_that_workout(tmp_path):
    bad = activity(11) | {"activityType": {"typeKey": ["private"]}}
    api = GarminReads({12: {"exerciseSets": [active_set()]}}, pages={0: [bad, activity(12)], 2: []})
    report = api.sync(tmp_path)
    assert report.failures.keys() == {11}
    assert "private" not in str(report.failures[11])
    assert api.fetched == [12]
    assert Journal(tmp_path).read(12)["sets"] == [[1, "SQUAT/GOBLET_SQUAT", 8, 22.5, 28.5]]


def test_sync_preserves_names_only_for_same_set_and_code_and_keeps_unchanged_revision(tmp_path):
    rows = [active_set(index) for index in range(3)]
    api = GarminReads({11: {"exerciseSets": rows}})
    assert api.sync(tmp_path).with_sets == 1
    prior = Journal(tmp_path).read(11) | {
        "revision": "backup-revision", "program": "My leg day", "note_only": [1, 2],
    }
    del prior["program_from_garmin"]
    for number, row in enumerate(prior["sets"], 1):
        row[1] = f"My squat {number}"
    Journal(tmp_path).save(11, prior)

    assert api.sync(tmp_path).with_sets == 1
    assert Journal(tmp_path).read(11) == prior

    rows[0]["repetitionCount"] = 9
    rows[1] = active_set(1, "LEG_PRESS")
    rows[2] = active_set(3)
    assert api.sync(tmp_path).with_sets == 1
    latest = Journal(tmp_path).read(11)
    assert latest["program"] == "My leg day"
    assert latest["sets"] == [[1, "My squat 1", 9, 22.5, 28.5], [2, "SQUAT/LEG_PRESS", 8, 22.5, 28.5],
                              [3, "SQUAT/GOBLET_SQUAT", 8, 22.5, 28.5]]
    assert latest["note_only"] == [1]
    assert "revision" not in latest


def test_sync_refreshes_garmin_titles_without_renaming_reviewed_programs(tmp_path):
    workouts = [activity(11), activity(12)]
    api = GarminReads({11: {"exerciseSets": []}, 12: {"exerciseSets": []}}, pages={0: workouts, 2: []})
    assert api.sync(tmp_path).no_sets == 2
    reviewed = Journal(tmp_path).read(12) | {"program": "My program"}
    del reviewed["program_from_garmin"]
    Journal(tmp_path).save(12, reviewed)

    for workout in workouts:
        workout["activityName"] = "Renamed in Garmin"

    assert api.sync(tmp_path).no_sets == 2
    assert Journal(tmp_path).read(11)["program"] == "Renamed in Garmin"
    assert Journal(tmp_path).read(12)["program"] == "My program"


def test_sync_uses_stable_set_identity_when_note_positions_are_outdated(tmp_path):
    rows = [active_set(0), active_set(1)]
    api = GarminReads({11: {"exerciseSets": rows}})
    api.details[11] = {"description": "[garmin-train]\nMachine squat — подходы 1\n[/garmin-train]"}
    assert api.sync(tmp_path).with_sets == 1

    rows.reverse()
    assert api.sync(tmp_path).with_sets == 1
    latest = Journal(tmp_path).read(11)
    assert latest["note_only"] == [2]
    assert [row[1] for row in latest["sets"]] == ["SQUAT/GOBLET_SQUAT", "Machine squat"]

    assert api.sync(tmp_path).with_sets == 1
    assert Journal(tmp_path).read(11) == latest


@pytest.mark.parametrize(("detail", "diagnostic"), [
    pytest.param(GarminConnectConnectionError("https://example.com/?token=private"),
                 "GarminConnectConnectionError:", id="connection-error"),
    pytest.param({"description": "[garmin-train]\nMachine squat — sets 1"},
                 "Fix it in Garmin", id="unclosed-block"),
])
def test_unreadable_notes_do_not_create_unlabelled_history(tmp_path, detail, diagnostic):
    api = GarminReads({11: {"exerciseSets": [active_set()]}})
    api.details[11] = detail
    report = api.sync(tmp_path)
    assert report.failures.keys() == {11}
    assert diagnostic in str(report.failures[11])
    assert "private" not in str(report.failures[11])
    assert Journal(tmp_path).read(11) is None


@pytest.fixture
def previous_workout(tmp_path):
    prior = {"activity_id": 11, "program": "Existing program", "date": "2026-12-02", "revision": "backup-revision",
             "sets": [[1, "A lift", 10, 5, 12]], "label_keys": [None]}
    Journal(tmp_path).save(11, prior)
    return prior


@pytest.mark.parametrize("rows", [[], [{"setType": "REST"}]], ids=["empty", "rest-only"])
def test_sync_clears_prior_sets_when_no_active_sets_remain(tmp_path, previous_workout, rows):
    api = GarminReads({11: {"exerciseSets": rows}})
    assert api.sync(tmp_path) == SyncReport(total=1, no_sets=1)
    assert Journal(tmp_path).read(11) == {"program": "Existing program", "date": "2026-12-02",
                                               "activity_id": 11, "sets": [], "label_keys": []}


@pytest.mark.parametrize(("payload", "error"), [
    pytest.param({"exerciseSets": [active_set() | {"duration": True}]}, "Invalid Garmin exercise sets.", id="bool"),
    pytest.param({"exerciseSets": [active_set() | {"weight": float("nan")}]},
                 "Invalid Garmin exercise sets.", id="non-finite"),
    pytest.param({"exerciseSets": [active_set() | {"exercises": [{"probability": "private"}]}]},
                 "Invalid Garmin exercise sets.", id="nested-probability"),
    pytest.param({"unexpected": []}, "Invalid Garmin exercise sets.", id="missing-sets"),
    pytest.param({"activityId": 12, "exerciseSets": [active_set()]}, "Invalid Garmin exercise sets.", id="wrong-workout"),
    pytest.param({"exerciseSets": [active_set(), active_set()]}, "Invalid Garmin exercise sets.", id="duplicate-set-key"),
    pytest.param({"exerciseSets": [active_set(), active_set(1) | {"weight": "bad"}]},
                 "Invalid Garmin exercise sets.", id="invalid-second-set"),
    pytest.param(GarminConnectConnectionError("https://example.com/?token=private"),
                 "GarminConnectConnectionError:", id="connection-error"),
])
def test_failed_set_read_preserves_prior_and_sync_continues(tmp_path, previous_workout, payload, error):
    api = GarminReads({11: payload, 12: {"exerciseSets": []}, 13: {"exerciseSets": None}})
    report = api.sync(tmp_path)
    assert (report.total, report.with_sets, report.no_sets) == (3, 0, 1)
    assert report.failures.keys() == {11, 13}
    assert str(report.failures[11]).startswith(error)
    assert "private" not in str(report.failures[11])
    assert Journal(tmp_path).read(11) == previous_workout
    assert Journal(tmp_path).read(12)["sets"] == []
    assert Journal(tmp_path).read(13) is None


@pytest.mark.parametrize(("second_page", "diagnostic"), [
    pytest.param([activity(11)], "Garmin returned duplicate", id="repeat"),
    pytest.param([activity(12), activity(11)], "Garmin returned duplicate", id="overlap"),
    pytest.param(GarminConnectTooManyRequestsError("private"), "GarminConnectTooManyRequestsError:", id="rate-limit"),
])
def test_partial_search_keeps_only_completed_pages(tmp_path, second_page, diagnostic):
    api = GarminReads({11: {"exerciseSets": [active_set()]}}, pages={0: [activity(11)], 1: second_page})
    report = api.sync(tmp_path)
    assert (report.total, report.with_sets, report.no_sets) == (1, 1, 0)
    assert not report.failures
    assert str(report.search_error).startswith(diagnostic)
    assert "private" not in str(report.search_error)
    assert api.fetched == [11]
    assert Journal(tmp_path).read(11)["sets"] == [[1, "SQUAT/GOBLET_SQUAT", 8, 22.5, 28.5]]
    assert Journal(tmp_path).read(12) is None


def http_rate_limit():
    response = Response()
    response.status_code = 429
    return HTTPError("private", response=response)


@pytest.mark.parametrize("error", [
    pytest.param(GarminConnectTooManyRequestsError("private"), id="garmin"),
    pytest.param(http_rate_limit(), id="http-429"),
])
def test_rate_limit_stops_set_reads_and_paging(tmp_path, error):
    api = GarminReads({11: {"exerciseSets": [active_set()]}, 12: error},
                      pages={0: [activity(11), activity(12), activity(13)]})
    report = api.sync(tmp_path)
    assert (report.total, report.with_sets, report.no_sets) == (2, 1, 0)
    assert report.failures.keys() == {12}
    assert "private" not in str(report.failures[12])
    assert api.fetched == [11, 12]
    assert len(api.searches) == 1
    assert Journal(tmp_path).read(11)["sets"] == [[1, "SQUAT/GOBLET_SQUAT", 8, 22.5, 28.5]]
    assert Journal(tmp_path).read(12) is None
    assert Journal(tmp_path).read(13) is None


def test_invalid_live_date_range_never_searches(tmp_path):
    api = GarminReads({})
    with pytest.raises(ValueError, match="before the start date"):
        sync(Journal(tmp_path), api.repository, END, START)
    assert api.searches == []
