"""Check the allowed import directions, including lazy and type-only imports."""

import ast
from collections.abc import Iterator
from pathlib import Path

ALLOWED = {
    "app": {"bootstrap", "api"},
    "bootstrap": {"actions.workspace", "repository"},
    "api": {"handlers", "actions.workspace"},
    "handlers": {"actions"},
    "actions": {"domain"},
    "repository": {"domain"},
    "domain": set(),
    "i18n": set(),
    "__init__": set(),
}


def imports(tree: ast.Module) -> Iterator[tuple[int, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                yield node.lineno, name.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for name in node.names:
                yield node.lineno, f"{node.module}.{name.name}"


def violations(path: Path) -> Iterator[str]:
    layer = path.parts[1] if len(path.parts) > 2 else path.stem
    allowed = ALLOWED[layer] | {layer, "i18n"}
    for line, module in imports(ast.parse(path.read_bytes(), filename=str(path))):
        package, _, rest = module.partition(".")
        if package == "garmin_train":
            permitted = any(rest == prefix or rest.startswith(prefix + ".") for prefix in allowed)
        elif package in {"click", "flask", "werkzeug"}:
            permitted = layer in {"app", "api", "handlers"}
        elif package in {"sqlite3", "garminconnect", "requests"}:
            permitted = layer == "repository"
        else:
            continue
        if not permitted:
            yield f"{path}:{line}: {layer} cannot import {module}"


if __name__ == "__main__":
    paths = [Path("app.py"), *Path("garmin_train").rglob("*.py")]
    errors = [error for path in paths for error in violations(path)]
    if errors:
        raise SystemExit("\n".join(errors))
