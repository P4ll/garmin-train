import re

SET_COUNT = re.compile(
    r"(?:\s*[:—–|]\s*|\s+-\s+)(?P<bare>\d+)\s*$|"
    r"(?:\s*[:—–|]\s*|\s+-\s+|\s+)(?P<count>\d+)\s*"
    r"(?:[xх×]\s*\d|подход(?:а|ов)?\b|sets?\b).*$",
    re.IGNORECASE,
)
SET_INDEX = re.compile(r"^(?:(?P<group>\d+(?:\s*[,–—-]\s*\d+)+)[.):]?|(?P<single>\d+)[.):])\s+")
TAGGED_SET = re.compile(r"(.+) — (\d+) \[garmin=(.*)\]")
