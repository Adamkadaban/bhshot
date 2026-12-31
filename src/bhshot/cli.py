from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import re
import sys
import tomllib
from importlib.resources import files
from pathlib import Path

from . import __version__, queries, theme as themes
from .client import ApiError, Client, NoResults, quote
from .export import FORMATS, write
from .figure import Options, draw, title
from .graph import Graph, GraphError, Node

SMALLEST_READABLE = 6.0
MOST_DRAWABLE = 400


class UsageError(ValueError):
    pass


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.run(args)
    except NoResults as e:
        print(f"bhshot: {e}", file=sys.stderr)
        return 3
    except (ApiError, GraphError, queries.QueryError, themes.ThemeError, UsageError, OSError) as e:
        print(f"bhshot: {e}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bhshot", description="Render BloodHound CE graphs as PNG, PDF, or SVG figures.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    out = argparse.ArgumentParser(add_help=False)
    g = out.add_argument_group("output")
    g.add_argument("-o", "--output", action="append", type=Path, metavar="FILE",
                   help="output file (.png, .pdf, .svg); repeatable")
    g.add_argument("-t", "--theme", help="theme name or path to .toml file")
    g.add_argument("--width", metavar="LENGTH",
                   help="maximum figure width (e.g. 6.5in, 16cm)")
    g.add_argument("--direction", choices=["auto", "right", "down"], default="auto",
                   help="layout direction (default: auto)")
    g.add_argument("--json", action="store_true",
                   help="output figure metadata as JSON")
    g.add_argument("--save", type=Path, metavar="FILE.json",
                   help="save the raw graph as JSON for editing or redrawing with bhshot file")
    g = out.add_argument_group("filtering and folding")
    g.add_argument("--from", dest="start", metavar="NAME", action="append", default=[],
                   help="keep nodes reachable from NAME and mark as start")
    g.add_argument("--to", dest="target", metavar="NAME", action="append", default=[],
                   help="keep nodes reaching NAME and mark as target")
    g.add_argument("--hide", metavar="RELATIONSHIP", action="append", default=[],
                   help="exclude relationship type (e.g. Contains)")
    g.add_argument("--fold", type=int, default=4, metavar="N",
                   help="fold N+ objects with identical edges (default: 4)")
    g.add_argument("--keep", metavar="NAME", action="append", default=[],
                   help="prevent matching objects from folding")
    g.add_argument("--drop", metavar="NAME", action="append", default=[],
                   help="remove matching objects and any nodes they leave isolated")
    g = g.add_mutually_exclusive_group()
    g.add_argument("--names", action="store_true", help="list all member names on folded nodes")
    g.add_argument("--expand", action="store_true", help="disable folding")
    g = out.add_argument_group("emphasis and names")
    g.add_argument("--highlight", nargs=2, metavar=("FROM", "TO"),
                   help="highlight shortest path between FROM and TO")
    g.add_argument("--redact", metavar="NAME", action="append", default=[],
                   help="redact matching object names")
    g.add_argument("--rename", metavar="OLD=NEW", action="append", default=[],
                   help="display an object under a different name")
    g.add_argument("--members", type=Path, metavar="CSV",
                   help="write all objects in the figure to a CSV file")

    server = argparse.ArgumentParser(add_help=False)
    g = server.add_argument_group("server")
    g.add_argument("--url", help="BloodHound URL (default: $BHSHOT_URL or localhost:8080)")
    g.add_argument("--username", help="authenticate with username/password instead of API token")
    g.add_argument("--insecure", action="store_true", help="allow self-signed TLS certificates")

    c = commands.add_parser("path", parents=[out, server], help="shortest path between two objects")
    c.add_argument("source", metavar="FROM")
    c.add_argument("destination", metavar="TO")
    c.set_defaults(run=_path)

    c = commands.add_parser("query", parents=[out, server],
                            help="run a built-in, custom, or saved BloodHound query")
    c.add_argument("name", nargs="?", help="query name (omit to list queries)")
    c.add_argument("argument", nargs="?", metavar="NAME", help="object to look at (controls, controlled-by, and custom queries using {name})")
    c.add_argument("--import", dest="import_", type=Path, metavar="FILE",
                   help="import custom queries from a .toml or .json file")
    c.set_defaults(run=_query)

    c = commands.add_parser("cypher", parents=[out, server], help="run a custom Cypher query")
    c.add_argument("cypher", help="Cypher query, .cypher file path, or - for stdin")
    c.set_defaults(run=_cypher)

    c = commands.add_parser("file", parents=[out], help="render an exported BloodHound JSON file")
    c.add_argument("file", help="JSON file path, or - for stdin")
    c.set_defaults(run=_file)

    c = commands.add_parser("themes", help="list themes or create a custom theme")
    c.add_argument("--new", metavar="NAME", help="create a custom theme template")
    c.set_defaults(run=_themes)

    c = commands.add_parser("skill", help="print the agent skill file (SKILL.md)")
    c.set_defaults(run=_skill)
    return parser


# Commands

def _path(args) -> int:
    graph, start, end = _client(args).path(args.source, args.destination)
    args.start, args.target = args.start or [start], args.target or [end]
    return _render(args, graph, "path")


def _query(args) -> int:
    folder = themes.config_dir() / "queries"
    if args.import_:
        return _import_queries(args.import_, folder)
    known = queries.load(folder)
    if not args.name:
        if args.json:
            print(json.dumps([{"name": q.name, "about": q.about, "takes_name": q.takes_name,
                               "from": q.origin} for q in known.values()], indent=2,
                             ensure_ascii=False))
            return 0
        for q in known.values():
            print(f"{q.name + (' NAME' if q.takes_name else ''):<24}{q.about}")
        return 0
    query = queries.find(known, args.name)
    if query:
        _check_argument(query, args.argument)
    client = _client(args)
    if not query:
        saved = {name: queries.Query(name, text) for name, text in client.saved_queries().items()}
        query = queries.find(saved, args.name)
    if not query:
        raise UsageError(f"no query called {args.name!r}, here or saved in BloodHound. "
                         "Run bhshot query to list them")
    _check_argument(query, args.argument)
    found = client.resolve(args.argument)["objectid"] if query.takes_name else ""
    if found and query.name_is:
        side = args.start if query.name_is == "start" else args.target
        side[:] = side or [found]
    file_name = re.sub(r"[^\w.-]+", "-", query.name).strip("-.") or "query"
    return _render(args, client.cypher(queries.expand(query, quote(found))), file_name)


def _check_argument(query: queries.Query, argument: str | None) -> None:
    if query.takes_name and not argument:
        raise UsageError(f"{query.name} needs the name of an object")
    if argument and not query.takes_name:
        raise UsageError(f"{query.name} does not take the name of an object")


def _import_queries(path: Path, folder: Path) -> int:
    if path.suffix.lower() not in (".toml", ".json"):
        raise UsageError(f"{path}: queries come as .toml or .json")
    added = queries.parse(path, path.name)
    target = folder / path.name
    if target.exists() and target.read_bytes() != path.read_bytes():
        raise UsageError(f"{target} already exists. Delete it first to replace it")
    folder.mkdir(parents=True, exist_ok=True)
    target.write_bytes(path.read_bytes())
    print(f"{target}  {len(added)} quer{'y' if len(added) == 1 else 'ies'}")
    return 0


def _cypher(args) -> int:
    query = args.cypher
    if query == "-":
        query = sys.stdin.read()
    elif query.lower().endswith((".cypher", ".cql", ".txt")):
        query = Path(query).read_text(encoding="utf-8-sig")
    return _render(args, _client(args).cypher(query), "graph")


def _file(args) -> int:
    try:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text("utf-8-sig")
        payload = json.loads(text, object_pairs_hook=_unique)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise GraphError(f"{args.file} is not JSON: {e}") from None
    return _render(args, Graph.from_json(payload), "graph" if args.file == "-"
                   else Path(args.file).stem)


def _unique(pairs: list[tuple[str, object]]) -> dict:
    out = dict(pairs)
    if len(out) < len(pairs):
        keys = [k for k, _ in pairs]
        twice = next(k for k in keys if keys.count(k) > 1)
        raise GraphError(f"the file has two entries called {twice!r}")
    return out


def _skill(args) -> int:
    print((files("bhshot") / "SKILL.md").read_text(encoding="utf-8"), end="")
    return 0


def _themes(args) -> int:
    folder = themes.config_dir() / "themes"
    if args.new:
        path = folder / f"{args.new}.toml"
        if Path(args.new).name != args.new:
            raise UsageError("a theme name cannot contain a path")
        if (themes.BUILTIN / path.name).exists():
            raise UsageError(f"{args.new} is a built-in theme. Pick another name")
        if path.exists():
            raise UsageError(f"{path} already exists")
        folder.mkdir(parents=True, exist_ok=True)
        source = (themes.BUILTIN / "report.toml").read_text().split("\n", 2)[2]
        path.write_text('# Remove settings to inherit defaults from "report".\nextends = "report"\n\n' + source)
        print(path)
        return 0
    for name, path in themes.available().items():
        print(name if path.parent == themes.BUILTIN else f"{name:<12}{path}")
    return 0


# Shared

def _config() -> dict:
    path = themes.config_dir() / "config.toml"
    if not path.exists():
        return {}
    try:
        return tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise UsageError(f"{path}: {e}") from None


def _client(args) -> Client:
    config = _config()

    def setting(name: str) -> str:
        return os.environ.get(f"BHSHOT_{name.upper()}") or config.get(name, "")

    url = args.url or setting("url") or "http://localhost:8080"
    insecure = args.insecure or bool(config.get("insecure"))
    if "://" not in url:
        url = f"http://{url}"
    username = args.username or (not setting("token_id") and setting("username"))
    if username:
        password = os.environ.get("BHSHOT_PASSWORD") or getpass.getpass(
            f"BloodHound password for {username}: ")
        return Client(url, username=username, password=password, insecure=insecure)
    if not (setting("token_id") and setting("token_key")):
        raise UsageError("no credentials. Set BHSHOT_TOKEN_ID and BHSHOT_TOKEN_KEY (create a token "
                         "in BloodHound under My Profile > API Key Management), or pass --username")
    return Client(url, setting("token_id"), setting("token_key"), insecure=insecure)


def _render(args, graph: Graph, name: str) -> int:
    outputs = args.output or [_unnamed() if args.redact else Path(f"{name}.png")]
    for path in outputs:
        if path.suffix.lower() not in FORMATS:
            raise UsageError(f"{path}: use a name ending in .png, .pdf or .svg")
    if args.fold < 2:
        raise UsageError("--fold needs at least 2")
    if args.save and args.redact:
        raise UsageError("--save writes every name, so it cannot be used with --redact")
    source = getattr(args, "file", "-")
    written = [p.resolve() for p in (*outputs, args.members, args.save) if p]
    written += [Path(source).resolve()] if source != "-" else []
    if len(set(written)) < len(written):
        raise UsageError("two of the files would overwrite each other. Give each its own name")
    look = themes.load(args.theme or _config().get("theme", "report"))
    width = themes.points(args.width) if args.width else None

    fetched = graph
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(graph.to_json(), encoding="utf-8")
    figure, graph, total, start, target, dropped = compose(graph, look, args, width)
    for path in outputs:
        write(figure, path)
    if args.members:
        _write_members(args.members, graph)
    warnings = []
    if figure.text_size < SMALLEST_READABLE:
        warnings.append(f"the text prints at {figure.text_size:.1f}pt, too small to read. "
                        + _advice(args))
    if loops := len(fetched.loops):
        warnings.append(f"not drawn: {loops} relationship{'s' * (loops > 1)} from an object to itself")
    if fetched.limit < 0:
        warnings.append("could not check whether the query stopped at its LIMIT, so objects may be "
                        "missing")
    if fetched.limit > 0:
        warnings.append(f"the query stopped at its limit of {fetched.limit} results, so objects are "
                        "missing and counts are too low. Raise LIMIT, or ask for something narrower")
    for warning in warnings:
        print(f"bhshot: {warning}", file=sys.stderr)

    size = [round(v * figure.scale / 72, 2) for v in (figure.width, figure.height)]
    if args.json:
        print(json.dumps({
            "files": [str(p.resolve()) for p in outputs],
            "size_in": size,
            "smallest_text_pt": round(figure.text_size, 1),
            "objects": total,
            "drawn": len(graph.nodes),
            "folded": [title(n) for n in graph.nodes.values() if n.members],
            "start": [_full_name(graph.nodes[i]) for i in sorted(start)],
            "target": [_full_name(graph.nodes[i]) for i in sorted(target)],
            "dropped": [_full_name(n) for n in dropped],
            "renamed": [{"from": _full_name(n, real=True), "to": n.alias}
                        for n in fetched.nodes.values() if n.alias and not n.redacted],
            "alt_text": figure.description,
            "warnings": warnings,
        }, indent=2, ensure_ascii=False))
        return 0
    counted = "" if total == 1 else f", {total} objects"
    counted += f" folded to {len(graph.nodes)}" if len(graph.nodes) < total else ""
    counted += f", {len(dropped)} dropped" if dropped else ""
    for path in outputs:
        print(f"{path}  {size[0]:.1f} x {size[1]:.1f} in{counted}")
    return 0


def _unnamed() -> Path:
    """Fallback output filename when redaction is active."""
    path, number = Path("redacted.png"), 2
    while path.exists():
        path, number = Path(f"redacted-{number}.png"), number + 1
    return path


def compose(graph: Graph, look: themes.Theme, args, width: float | None):
    """Filter, redact, and fold the graph, then render the figure."""
    if not graph.nodes:
        raise GraphError("the graph is empty")
    graph.redact(args.redact)
    renamed = set()
    for change in args.rename:
        old, equals, new = change.partition("=")
        if not (old and equals and new.strip()):
            raise UsageError(f"--rename takes OLD=NEW, not {change!r}")
        renamed.add(graph.rename(old, new.strip(), args.redact))
    kept = set().union(*map(graph.find, args.keep)) | renamed
    dropped = []
    if args.drop:
        before, graph = graph, graph.drop(args.drop)
        dropped = [n for i, n in before.nodes.items() if i not in graph.nodes]
        if not graph.nodes:
            raise GraphError("dropping those leaves nothing to draw")
    start = set().union(*map(graph.find, args.start)) if args.start else set()
    target = set().union(*map(graph.find, args.target)) if args.target else set()
    if args.hide:
        graph = graph.without_edges(set(args.hide), start | target)
        if not graph.nodes:
            raise GraphError("hiding those relationships leaves nothing to draw")
    keep = set(graph.nodes)
    if start:
        keep &= graph.reachable(start)
    if target:
        keep &= graph.reachable(target, forward=False)
    if (start and not keep & start) or (target and not keep & target):
        raise GraphError("nothing in this graph connects those two")
    graph = graph.subgraph(keep)

    start, target = _roles(graph, start & keep, target & keep)
    ends = [graph.find(p) for p in args.highlight] if args.highlight else []
    single = {i for group in (start, target, *ends) if len(group) == 1 for i in group}
    path = graph.shortest_path(*ends) if ends else []
    if ends and not path:
        raise GraphError(f"no path from {args.highlight[0]!r} to {args.highlight[1]!r} here")

    total = len(graph.nodes)
    if not args.expand:
        graph = graph.fold(args.fold, single | set(path) | kept, (start, target))
        start = _follow(graph, start)
        target = _follow(graph, target)
    if len(graph.nodes) > MOST_DRAWABLE:
        raise GraphError(f"{len(graph.nodes)} objects is too many for one figure. {_advice(args)}")
    domains = {n.domain for n in graph.nodes.values() if n.domain}
    options = Options(start=start, target=target, highlight=path, direction=args.direction,
                      max_width=width, show_domain=len(domains) > 1,
                      list_names=args.names)
    return draw(graph, look, options), graph, total, start, target, dropped


def _roles(graph: Graph, start: set[str], target: set[str]) -> tuple[set[str], set[str]]:
    """Infer start and target nodes when not explicitly specified."""
    if not graph.edges:
        return start, target
    leaving, arriving = {e.source for e in graph.edges}, {e.target for e in graph.edges}
    sources, sinks = leaving - arriving, arriving - leaving
    if not target:
        target = {i for i in sinks - start if graph.nodes[i].tier_zero} or (
            sinks - start if len(sinks) == 1 else set())
    if not start:
        start = {n.id for n in graph.nodes.values() if n.owned} - target or (
            sources - target if len(sources) == 1 else set())
    return start, target


def _follow(graph: Graph, ids: set[str]) -> set[str]:
    return {n.id for n in graph.nodes.values()
            if n.id in ids or (n.members and all(m.id in ids for m in n.members))}


def _write_members(path: Path, graph: Graph) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        rows = csv.writer(f)
        rows.writerow(["shown_as", "name", "type", "object_id"])
        for n in graph.nodes.values():
            for m in n.members or [n]:
                if m.redacted:
                    rows.writerow([title(n), "(redacted)", m.kind, ""])
                else:
                    object_id = str(m.props.get("objectid", ""))
                    if m.domain_redacted and m.domain in object_id.lower():
                        object_id = ""
                    rows.writerow([title(n), _full_name(m, real=True), m.kind, object_id])


def _full_name(n: Node, real: bool = False) -> str:
    if n.members or n.redacted:
        return title(n)
    name = n.real_name if real else n.name
    if n.alias and not real or n.domain_redacted or not n.domain or n.kind == "Domain":
        return name
    return f"{name}.{n.domain}" if n.kind == "Computer" else f"{name}@{n.domain}"


def _advice(args) -> str:
    if args.expand:
        return "Try --names, which lists everything but draws each relationship once"
    if args.names:
        return "Drop --names, or write the names to an appendix with --members"
    return "Narrow it with --from, --to or --hide (often --hide Contains)"
