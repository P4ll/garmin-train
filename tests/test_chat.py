from datetime import date
from json import dumps

import pytest

from garmin_train.application.chat import read_chat_journal
from garmin_train.repositories.journal import Journal

TODAY = date(2026, 12, 2)
LATEST = {"date_from": None, "date_to": None, "limit": 1, "offset": 0}


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param("{", id="malformed-json"),
        pytest.param("null", id="not-an-object"),
        pytest.param(dumps(LATEST | {"limit": 7}), id="page-too-large"),
        pytest.param(dumps(LATEST | {"limit": 0}), id="empty-page"),
        pytest.param(dumps(LATEST | {"offset": True}), id="boolean-offset"),
        pytest.param(dumps(LATEST | {"offset": -1}), id="negative-offset"),
        pytest.param(dumps(LATEST | {"offset": 2**63}), id="overflow"),
        pytest.param(dumps(LATEST | {"date_from": "tomorrow", "date_to": "tomorrow"}), id="invalid-date"),
        pytest.param(dumps(LATEST | {"date_from": "2026-11-02", "date_to": "2026-11-01"}), id="reversed-range"),
    ],
)
def test_invalid_journal_queries_return_an_error_without_records(tmp_path, arguments):
    result = read_chat_journal(Journal(tmp_path), TODAY, arguments)
    assert result["error"]
    assert "workouts" not in result


def test_journal_filters_dates_before_paging_and_excludes_private_fields(tmp_path):
    journal = Journal(tmp_path)
    day = "2026-11-01"
    for ident, recorded in [(99, day), (100, day), (71, str(TODAY)), (72, "2026-12-03")]:
        journal.save(
            ident,
            {
                "date": recorded,
                "activity_id": ident,
                "program": f"Архив {ident}",
                "notes": "Личная заметка",
                "sets": [[1, "Жим", 10, 60, 15]],
            },
        )

    def page(**filters):
        return read_chat_journal(journal, TODAY, dumps(LATEST | filters))

    assert page()["workouts"][0]["program"] == "Архив 71"
    archive = {"date_from": day, "date_to": day}
    assert page(**archive) == {
        "workouts": [
            {"date": day, "program": "Архив 100", "sets": [{"exercise": "Жим", "reps": 10, "kg": 60}]}
        ],
        "next_offset": 1,
    }
    second = page(**archive, offset=1)
    assert second["workouts"][0]["program"] == "Архив 99"
    assert second["next_offset"] is None
    assert page(**archive, offset=2) == {"workouts": [], "next_offset": None}
