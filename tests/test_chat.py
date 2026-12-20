from datetime import date
from json import dumps

import pytest

from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.chat import read_chat_journal

TODAY = date(2026, 12, 2)
LATEST = {"date_from": None, "date_to": None, "limit": 1, "offset": 0}


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param("{", id="malformed-json"),
        pytest.param("null", id="not-an-object"),
        pytest.param("{}", id="missing-fields"),
        pytest.param(dumps(LATEST | {"notes": True}), id="unexpected-field"),
        pytest.param(dumps(LATEST | {"limit": True}), id="boolean-limit"),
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
    assert set(result) == {"error"}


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

    def expected(ident, recorded, next_offset):
        workout = {
            "date": recorded,
            "program": f"Архив {ident}",
            "sets": [{"exercise": "Жим", "reps": 10, "kg": 60}],
        }
        return {"workouts": [workout], "next_offset": next_offset}

    assert page() == expected(71, str(TODAY), 1)
    archive = {"date_from": day, "date_to": day}
    assert page(**archive) == expected(100, day, 1)
    assert page(**archive, offset=1) == expected(99, day, None)
    assert page(**archive, offset=2) == {"workouts": [], "next_offset": None}
