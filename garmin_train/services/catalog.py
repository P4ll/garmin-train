import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from itertools import chain

from rapidfuzz.distance import DamerauLevenshtein

from garmin_train.errors import InputError
from garmin_train.i18n import language, tr
from garmin_train.models.exercise import Catalog, CatalogRow, ExerciseCode
from garmin_train.services.constants.catalog import MUSCLES
from garmin_train.services.ports import Journal

type _Rank = tuple[int, int]
type _Match = tuple[Mapping[str, str], list[str], str, _Rank]


def catalog_names(row: Mapping[str, str]) -> tuple[str, ...]:
    return row["name_ru"], row["garmin_en"], row["garmin_ru"], *row["aliases"].split("|")


def normalize(name: str) -> str:
    return re.sub(r"[\W_]+", " ", name.casefold().replace("ё", "е")).strip()


def format_code(code: Sequence[str | None]) -> str:
    return "/".join(filter(None, code))


def parse_code(raw: object, where: str, catalog: Catalog) -> ExerciseCode:
    if not isinstance(raw, str):
        raise InputError("{where}: the Garmin code must be a string.", where=where)
    category, _, variant = raw.partition("/")
    code = category if variant in ("", category) else raw
    if code not in catalog:
        raise InputError("{where}: unknown Garmin code {code!r}; see catalog.", where=where, code=raw)
    return category, variant if "/" in code else None


def _match_rank(label: str, query: str, terms: Sequence[tuple[str, int]]) -> _Rank | None:
    if label == query:
        return 0, 0
    if label.startswith(query) or f" {query}" in label:
        return 1, len(label)
    words = label.split()
    edits = 0
    for term, limit in terms:
        if any(word.startswith(term) for word in words):
            continue
        if not limit:
            return None
        distance = min(
            (
                DamerauLevenshtein.distance(term, word, score_cutoff=limit)
                for word in words
                if abs(len(term) - len(word)) <= limit
            ),
            default=limit + 1,
        )
        if distance > limit:
            return None
        edits += distance
    return 2 + edits, len(label)


def _muscle_code(muscle: str, labels: Mapping[str, str]) -> str:
    key = normalize(muscle)
    for code, label in MUSCLES.items():
        if key in (normalize(code), normalize(label), normalize(tr(label, locale="ru"))):
            return code
    raise InputError("Unknown muscle group. Available: {groups}", groups=", ".join(sorted(labels.values())))


def _catalog_matches(
    catalog: Catalog,
    muscle: str | None,
    name_key: str,
    aliases: Mapping[str, str],
    rank_name: Callable[[str], _Rank | None] | None,
) -> Iterator[_Match]:
    saved_matches: dict[str, list[str]] = {}
    if rank_name is not None:
        for alias, code in aliases.items():
            if rank_name(alias) is not None:
                code = format_code(parse_code(code, alias, catalog))
                saved_matches.setdefault(code, []).append(alias)

    for row in catalog.values():
        primary = row["primary"].split("|") if row["primary"] else []
        if muscle and muscle not in primary:
            continue
        if rank_name is None:
            yield row, primary, "", (0, 0)
            continue

        rank = min(
            filter(None, (rank_name(row[key]) for key in ("code", "name_ru", "garmin_ru", "garmin_en"))),
            default=None,
        )
        found: dict[str, str] = {}
        for alias in chain(row["aliases"].split("|"), saved_matches.get(row["code"], ())):
            alias_rank = rank_name(alias)
            if alias_rank is None:
                continue
            if rank is None or alias_rank < rank:
                rank = alias_rank
            found.setdefault(normalize(alias), alias)
        if found:
            found.pop(normalize(row[name_key]), None)
        if rank is not None:
            yield row, primary, "; ".join(found.values()), rank


def catalog_rows(
    query: str, muscle: str | None, sort: str, aliases: Mapping[str, str], catalog: Catalog
) -> list[CatalogRow]:
    name_key = "name_ru" if language.get() == "ru" else "garmin_en"
    labels = {code: tr(label) for code, label in MUSCLES.items()}
    query = normalize(query)
    if muscle is not None:
        muscle = _muscle_code(muscle, labels)
    terms = [(term, min(2, len(term) // 4)) for term in query.split()]

    @cache
    def rank_name(name: str) -> _Rank | None:
        return _match_rank(normalize(name), query, terms)

    def sort_key(item: _Match) -> tuple[bool, str | _Rank, str, str] | tuple[str, str]:
        row, primary, _, rank = item
        name = normalize(row[name_key])
        if sort == "muscle":
            return not primary, normalize(labels[primary[0]]) if primary else "", name, row["code"]
        if sort == "relevance":
            exact_code = query and rank_name(row["code"]) == (0, 0)
            return not exact_code, rank, name, row["code"]
        return name, row["code"]

    matches = _catalog_matches(catalog, muscle, name_key, aliases, rank_name if query else None)
    return [
        (
            row["code"],
            row[name_key],
            row["garmin_ru"] or "—",
            row["garmin_en"],
            ", ".join(labels[key] for key in primary) or "—",
            ", ".join(labels[key] for key in row["secondary"].split("|") if key) or "—",
            alias_text,
        )
        for row, primary, alias_text, _ in sorted(matches, key=sort_key)
    ]


@dataclass(frozen=True)
class ExerciseCatalog:
    aliases: dict[str, str]
    entries: Catalog

    def search(self, query: str) -> list[CatalogRow]:
        return catalog_rows(query, None, "relevance", self.aliases, self.entries)

    def select(self, matches: list[CatalogRow], number: int) -> ExerciseCode:
        return parse_code(matches[number - 1][0], tr("Exercise {number}", number=number), self.entries)


def search_catalog(journal: Journal, query: str, muscle: str | None, sort: str) -> list[CatalogRow]:
    return catalog_rows(query, muscle, sort, journal.read_aliases() if query else {}, journal.catalog())


def exercise_option(code: str, catalog: Catalog) -> str:
    label = catalog.get(code, {}).get("name_ru")
    return f"{label} · {code}" if label else code


def suggestions(journal: Journal, query: str, limit: int) -> dict[str, object]:
    if len(query) > 200 or not normalize(query):
        return {"matches": [], "more": False}
    catalog = journal.catalog()
    rows = catalog_rows(query, None, "relevance", journal.read_aliases(), catalog)
    return {
        "matches": [
            {"name": name, "code": code, "aliases": aliases, "value": exercise_option(code, catalog)}
            for code, name, *_, aliases in rows[:limit]
        ],
        "more": len(rows) > limit,
    }
