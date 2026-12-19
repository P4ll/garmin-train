from dataclasses import dataclass

from garmin_train.application.ports import Journal
from garmin_train.domain.catalog import (
    Catalog,
    CatalogRow,
    ExerciseCode,
    catalog_rows,
    normalize,
    parse_code,
)
from garmin_train.i18n import tr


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
