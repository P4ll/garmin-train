from datetime import date

import pytest
from garminconnect import (
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from requests import HTTPError, Response

from garmin_train.repositories import files
from garmin_train.repositories.garmin import GarminRepository
from garmin_train.sync import SyncReport, sync

START, END = date(2026, 12, 1), date(2026, 12, 3)


def activity(activity_id, start="2026-12-02 08:00:00", kind="strength_training"):
    return {"activityId": activity_id, "startTimeLocal": start, "activityType": {"typeKey": kind},
            "activityName": f"Strength {activity_id}"}


def active_set(index=0, variant="GOBLET_SQUAT"):
    return {"setType": "ACTIVE", "messageIndex": index, "startTime": f"2026-12-02T07:00:{index:02}.0",
            "repetitionCount": 8, "weight": 22500, "duration": 28.5,
            "exercises": [{"category": "UNKNOWN", "probability": 10},
                          {"category": "SQUAT", "name": variant, "probability": 90}]}


class GarminReads:
    def __init__(self, pages, **payloads):
        self.pages = pages
        self.payloads = {int(key[1:]): value for key, value in payloads.items()}
        self.searches = []
        self.fetched = []
        self.details = {}
        self.repository = GarminRepository(self)

    def search_activities(self, **query):
        self.searches.append(query)
        payload = self.pages[query["start"]]
        if isinstance(payload, Exception):
            raise payload
        return payload

    def get_activity_exercise_sets(self, activity_id):
        self.fetched.append(activity_id)
        payload = self.payloads[activity_id]
        if isinstance(payload, Exception):
            raise payload
        return payload

    def get_activity(self, activity_id):
        detail = self.details.get(activity_id, {})
        if isinstance(detail, Exception):
            raise detail
        return {"activityTypeDTO": {"typeKey": "strength_training"}} | detail

    def sync(self, root):
        return sync(root, self.repository, START, END)


def test_sync_filters_local_dates_and_pages_until_even_a_short_page_is_empty(tmp_path):
    api = GarminReads({
        0: [activity(11, "2026-12-03 23:59:59-08:00"), activity(12, "2026-12-04 00:00:00"),
            activity(13, kind="indoor_cardio"), activity(14, "2026-11-30 23:59:59")],
        4: {"activityList": [activity(15, "2026-12-01 00:00:00")]},
        5: {"activityList": []},
    }, a11={"exerciseSets": [active_set(), {"setType": "REST"}]},
        a15={"exerciseSets": [active_set() | {"weight": -1}]})

    assert api.sync(tmp_path) == SyncReport(total=2, with_sets=2)
    assert api.searches == [
        {"start": offset, "limit": 20, "startDate": "2026-12-01", "endDate": "2026-12-04",
         "activityType": "fitness_equipment", "activitySubType": "strength_training"}
        for offset in (0, 4, 5)
    ]
    assert api.fetched == [11, 15]
    assert files.read_workout(tmp_path, 11) == {
        "date": "2026-12-03", "activity_id": 11, "program": "Strength 11",
        "program_from_garmin": True, "note_only": [],
        "sets": [[1, "SQUAT/GOBLET_SQUAT", 8, 22.5, 28.5]],
        "label_keys": [[0, "2026-12-02T07:00:00", "SQUAT", "GOBLET_SQUAT"]],
    }
    assert files.read_workout(tmp_path, 15)["sets"][0][3] is None


def test_sync_preserves_names_only_for_same_set_and_code_and_keeps_unchanged_revision(tmp_path):
    rows = [active_set(index) for index in range(3)]
    api = GarminReads({0: [activity(11)], 1: []}, a11={"exerciseSets": rows})
    assert api.sync(tmp_path).with_sets == 1
    prior = files.read_workout(tmp_path, 11) | {
        "revision": "backup-revision", "program": "My leg day", "note_only": [1, 2],
    }
    del prior["program_from_garmin"]
    for number, row in enumerate(prior["sets"], 1):
        row[1] = f"My squat {number}"
    files.save_workout(tmp_path, 11, prior)

    assert api.sync(tmp_path).with_sets == 1
    assert files.read_workout(tmp_path, 11) == prior

    rows[0] = rows[0] | {"repetitionCount": 9}
    rows[1] = active_set(1, "LEG_PRESS")
    rows[2] = active_set(3)
    assert api.sync(tmp_path).with_sets == 1
    latest = files.read_workout(tmp_path, 11)
    assert latest["program"] == "My leg day"
    assert latest["sets"] == [[1, "My squat 1", 9, 22.5, 28.5], [2, "SQUAT/LEG_PRESS", 8, 22.5, 28.5],
                              [3, "SQUAT/GOBLET_SQUAT", 8, 22.5, 28.5]]
    assert latest["note_only"] == [1]
    assert "revision" not in latest


def test_sync_refreshes_garmin_titles_without_renaming_reviewed_programs(tmp_path):
    workouts = [activity(11), activity(12)]
    api = GarminReads({0: workouts, 2: []}, a11={"exerciseSets": []}, a12={"exerciseSets": []})
    assert api.sync(tmp_path).no_sets == 2
    reviewed = files.read_workout(tmp_path, 12) | {"program": "My program"}
    del reviewed["program_from_garmin"]
    files.save_workout(tmp_path, 12, reviewed)

    for workout in workouts:
        workout["activityName"] = "Renamed in Garmin"

    assert api.sync(tmp_path).no_sets == 2
    assert files.read_workout(tmp_path, 11)["program"] == "Renamed in Garmin"
    assert files.read_workout(tmp_path, 12)["program"] == "My program"


def test_sync_uses_stable_set_identity_when_note_positions_are_outdated(tmp_path):
    rows = [active_set(0), active_set(1)]
    api = GarminReads({0: [activity(11)], 1: []}, a11={"exerciseSets": rows})
    api.details[11] = {"description": "[garmin-train]\nMachine squat — подходы 1\n[/garmin-train]"}
    assert api.sync(tmp_path).with_sets == 1

    rows.reverse()
    assert api.sync(tmp_path).with_sets == 1
    assert api.sync(tmp_path).with_sets == 1
    assert files.read_workout(tmp_path, 11)["note_only"] == [2]
    assert [row[1] for row in files.read_workout(tmp_path, 11)["sets"]] == [
        "SQUAT/GOBLET_SQUAT", "Machine squat",
    ]


@pytest.mark.parametrize("detail", [
    GarminConnectConnectionError("https://example.com/?token=private"),
    {"description": "[garmin-train]\nMachine squat — sets 1"},
])
def test_unreadable_notes_do_not_create_unlabelled_history(tmp_path, detail):
    api = GarminReads({0: [activity(11)], 1: []}, a11={"exerciseSets": [active_set()]})
    api.details[11] = detail
    report = api.sync(tmp_path)
    assert report.failures.keys() == {11}
    assert "private" not in report.failures[11]
    assert files.read_workout(tmp_path, 11) is None


@pytest.mark.parametrize("empty_rows", [[], [{"setType": "REST"}]])
def test_true_empty_sets_record_workout_but_malformed_or_failed_reads_keep_previous(tmp_path, empty_rows):
    api = GarminReads({0: [activity(11), activity(12), activity(13), activity(14)], 4: []},
                      a11={"exerciseSets": empty_rows}, a12={"unexpected": []},
                      a13={"exerciseSets": [active_set(), active_set(1) | {"weight": "bad"}]},
                      a14=GarminConnectConnectionError("https://example.com/?token=private"))
    prior = {"program": "Existing program", "date": "2026-12-02", "revision": "backup-revision",
             "sets": [[1, "A lift", 10, 5, 12]], "label_keys": [None]}
    for activity_id in (11, 12, 13, 14):
        files.save_workout(tmp_path, activity_id, prior | {"activity_id": activity_id})

    report = api.sync(tmp_path)
    assert (report.total, report.with_sets, report.no_sets) == (4, 0, 1)
    assert report.failures.keys() == {12, 13, 14}
    assert report.failures[14].startswith("GarminConnectConnectionError:")
    assert "private" not in report.failures[14]
    for activity_id in (12, 13, 14):
        assert files.read_workout(tmp_path, activity_id) == prior | {"activity_id": activity_id}
    assert files.read_workout(tmp_path, 11) == {"program": "Existing program", "date": "2026-12-02",
                                               "activity_id": 11, "sets": [], "label_keys": []}


@pytest.mark.parametrize("second_page", [[activity(11)], [activity(11), activity(12)]])
def test_repeat_or_overlapping_page_reports_partial_search(tmp_path, second_page):
    api = GarminReads({0: [activity(11)], 1: second_page}, a11={"exerciseSets": [active_set()]})
    report = api.sync(tmp_path)
    assert report.with_sets == 1
    assert "duplicate" in report.search_error
    assert api.fetched == [11]
    assert files.read_workout(tmp_path, 12) is None


def test_search_failure_returns_partial_report(tmp_path):
    api = GarminReads({0: [activity(11)], 1: GarminConnectTooManyRequestsError("private")},
                      a11={"exerciseSets": [active_set()]})
    report = api.sync(tmp_path)
    assert report.with_sets == 1
    assert report.search_error.startswith("GarminConnectTooManyRequestsError:")
    assert "private" not in report.search_error


@pytest.mark.parametrize("raw_http_error", [False, True])
def test_rate_limit_stops_set_reads_and_paging(tmp_path, raw_http_error):
    response = Response()
    response.status_code = 429
    error = HTTPError("private", response=response) if raw_http_error else GarminConnectTooManyRequestsError("private")
    api = GarminReads({0: [activity(11), activity(12), activity(13)]},
                      a11={"exerciseSets": [active_set()]}, a12=error)
    report = api.sync(tmp_path)
    assert (report.total, report.with_sets, report.no_sets) == (2, 1, 0)
    assert report.failures.keys() == {12}
    assert "private" not in report.failures[12]
    assert api.fetched == [11, 12]
    assert len(api.searches) == 1


def test_invalid_live_date_range_never_searches(tmp_path):
    api = GarminReads({})
    with pytest.raises(ValueError, match="before the start date"):
        sync(tmp_path, api.repository, END, START)
    assert api.searches == []
