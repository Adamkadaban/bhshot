from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

KNOWN = {"about", "cypher", "name_is", "source"}


class QueryError(ValueError):
    pass


def without_comments(query: str) -> str:
    text = r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`[^`]*`"""
    return re.sub(rf"({text})|//[^\n]*|/\*.*?\*/", lambda m: m[1] or " ", query, flags=re.S)


@dataclass
class Query:
    name: str
    cypher: str
    about: str = ""
    name_is: str = ""  # which end of the figure {name} is: "start" or "target"
    origin: str = "built-in"

    @property
    def takes_name(self) -> bool:
        return "{name}" in without_comments(self.cypher)


def load(folder: Path) -> dict[str, Query]:
    """Built-in queries, then the user's own, which win when names clash."""
    found = parse(files("bhshot") / "queries.toml", "built-in")
    for path in sorted(folder.glob("*")) if folder.is_dir() else []:
        if path.suffix.lower() in (".toml", ".json"):
            own = parse(path, path.name)
            lowered = {name.lower() for name in own}
            found = {k: q for k, q in found.items() if k.lower() not in lowered} | own
    return found


def find(queries: dict[str, Query], name: str) -> Query | None:
    lowered = {k.lower(): q for k, q in queries.items()}
    return queries.get(name) or lowered.get(name.lower())


def parse(path, origin: str) -> dict[str, Query]:
    """Read our TOML, or the JSON BloodHound and its query library export."""
    try:
        text = path.read_text(encoding="utf-8-sig")
        if str(path).lower().endswith(".json"):
            return _from_json(json.loads(text), path, origin)
        return _from_toml(tomllib.loads(text), path, origin)
    except (tomllib.TOMLDecodeError, json.JSONDecodeError, UnicodeDecodeError) as e:
        raise QueryError(f"{path}: {e}") from None


def _from_toml(data: dict, path, origin: str) -> dict[str, Query]:
    entries = data.get("query")
    if not isinstance(entries, dict) or not entries:
        raise QueryError(f"{path}: no queries found. Each one needs a [query.NAME] section")
    out = {}
    for name, q in entries.items():
        where = f"{path}: query {name!r}"
        if not isinstance(q, dict):
            raise QueryError(f"{where} has to be a [query.NAME] section")
        if unknown := set(q) - KNOWN:
            raise QueryError(f"{where}: unknown setting {', '.join(sorted(unknown))}. "
                             f"Known: {', '.join(sorted(KNOWN))}")
        if q.get("name_is", "start") not in ("start", "target"):
            raise QueryError(f"{where}: name_is must be start or target")
        out[name] = _query(name, q.get("cypher"), q.get("about"), where, origin,
                           q.get("name_is", ""))
    return out


def _from_json(data: object, path, origin: str) -> dict[str, Query]:
    if isinstance(data, dict):
        data = data.get("queries", [data])
    if not isinstance(data, list) or not data:
        raise QueryError(f"{path}: no queries found")
    out = {}
    for number, q in enumerate(data, 1):
        where = f"{path}: query {number}"
        if not isinstance(q, dict) or not isinstance(q.get("name"), str):
            raise QueryError(f"{where} has no name")
        out[q["name"]] = _query(q["name"], q.get("query"), q.get("description"), where, origin)
    return out


def _query(name, cypher, about, where: str, origin: str, name_is: str = "") -> Query:
    if not isinstance(cypher, str) or not cypher.strip():
        raise QueryError(f"{where} has no Cypher")
    about = re.sub(r"\s+", " ", str(about or "")).strip()
    return Query(name, cypher.strip(), about, name_is, origin)


def expand(query: Query, object_id: str = "") -> str:
    """Fill in the placeholders. The object ID must already be escaped for Cypher."""
    library = tomllib.loads((files("bhshot") / "queries.toml").read_text(encoding="utf-8"))
    return (query.cypher.replace("{abuse}", library["abuse"].strip())
            .replace("{abuse_az}", library["abuse_az"].strip()).replace("{name}", object_id))
