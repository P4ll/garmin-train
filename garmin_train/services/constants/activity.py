import re

NOTE_START = "[garmin-train]"
NOTE_END = "[/garmin-train]"
NOTE_SET_LINE = re.compile(r"(.+)( — (?:sets|подходы) )([1-9][0-9]*(?:, [1-9][0-9]*)*)")
