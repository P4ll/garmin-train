from datetime import date

from garmin_train.repository.garmin.garmin import GarminRepository
from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.sync import sync

START, END = date(2026, 12, 1), date(2026, 12, 3)


def activity(activity_id, start="2026-12-02 08:00:00", kind="strength_training"):
    return {
        "activityId": activity_id,
        "startTimeLocal": start,
        "activityType": {"typeKey": kind},
        "activityName": f"Strength {activity_id}",
    }


class GarminReads:
    def __init__(self, payloads, *, pages=None):
        if pages is None:
            pages = {0: [activity(key) for key in payloads], len(payloads): []}
        self.pages = pages
        self.payloads = payloads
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
        return sync(Journal(root), self.repository, START, END)
