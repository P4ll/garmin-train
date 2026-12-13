from pathlib import Path

from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from requests import RequestException

FITNESS_EQUIPMENT = "fitness_equipment"
TOKEN_FILE = Path("tokens/garmin_tokens.json")

GARMIN_ERRORS = (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
    RequestException,
)
