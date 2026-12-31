import json
import random
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from bhshot import queries, theme as themes
from bhshot.cli import main
from bhshot.client import ApiError, Client, NoResults
from bhshot.figure import Options, _Painter, wrap
from bhshot.graph import Graph, GraphError

EXAMPLES = Path(__file__).parent.parent / "examples"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.chdir(tmp_path)
    for name in ("URL", "TOKEN_ID", "TOKEN_KEY", "USERNAME", "PASSWORD"):
        monkeypatch.delenv(f"BHSHOT_{name}", raising=False)


def example(name):
    return Graph.from_json(json.loads((EXAMPLES / f"{name}.json").read_text()))


def build(edges, **nodes):
    """build([("a", "MemberOf", "b")], a="User") makes a graph; kinds default to User."""
    ids = {i for a, _, b in edges for i in (a, b)} | set(nodes)
    return Graph.from_json({
        "nodes": {i: {"label": f"{i}@CORP.LOCAL".upper(), "kind": nodes.get(i, "User")}
                  for i in sorted(ids)},
        "edges": [{"source": a, "kind": k, "target": b} for a, k, b in edges],
    })


# Folding

def facts(graph):
    """Expand folded nodes into the full set of (source, kind, target) triples."""
    out = set()
    for e in graph.edges:
        for s in graph.nodes[e.source].members or [graph.nodes[e.source]]:
            for t in graph.nodes[e.target].members or [graph.nodes[e.target]]:
                out |= {(s.id, k, t.id) for k in e.kinds}
    return out


@pytest.mark.parametrize("seed", range(20))
def test_folding_never_changes_what_the_graph_says(seed):
    rng = random.Random(seed)
    names = [f"n{i}" for i in range(30)]
    edges = [(*rng.sample(names[:4], 1), rng.choice(["GenericAll", "MemberOf"]), t)
             for t in names[4:] for _ in range(rng.choice([1, 1, 2]))]
    edges += [("n0", "AdminTo", "n1"), ("n1", "MemberOf", "n0")]
    graph = build(edges, **{n: rng.choice(["User", "Group"]) for n in names})
    folded = graph.fold(2)
    assert facts(folded) == facts(graph)
    assert len(folded.nodes) < len(graph.nodes)


def test_folding_keeps_different_rights_apart():
    edges = [("g", "GenericAll", f"a{i}") for i in range(5)]
    edges += [("g", "WriteDacl", f"b{i}") for i in range(5)]
    sizes = sorted(len(n.members) for n in build(edges, g="Group").fold(4).nodes.values())
    assert sizes == [0, 5, 5]


def test_folding_respects_the_minimum_and_kept_nodes():
    graph = build([("g", "GenericAll", f"a{i}") for i in range(4)], g="Group")
    assert len(graph.fold(5).nodes) == 5
    kept = graph.fold(3, keep={"a0"})
    assert "a0" in kept.nodes and len(kept.nodes) == 3


# Reading graphs

def test_reads_every_shape_bloodhound_produces():
    modern = {"nodes": {"1": {"label": "A@X.Y", "kind": "User"}, "2": {"label": "B@X.Y",
              "kind": "Group"}}, "edges": [{"source": "1", "target": "2", "kind": "MemberOf"}]}
    legacy = {"1": {"data": {"nodetype": "User", "name": "A@X.Y"}},
              "2": {"data": {"nodetype": "Group", "name": "B@X.Y"}},
              "rel_1": {"id1": "1", "id2": "2", "label": {"text": "MemberOf"}}}
    for payload in (modern, {"data": modern}, legacy):
        graph = Graph.from_json(payload)
        assert [(n.name, n.kind) for n in graph.nodes.values()] == [("a", "User"), ("B", "Group")]
        assert graph.edges[0].kinds == ["MemberOf"]


def test_collector_output_is_explained():
    with pytest.raises(GraphError, match="SharpHound"):
        Graph.from_json({"data": [], "meta": {"type": "users"}})


def test_parallel_rights_become_one_line():
    graph = build([("a", "GetChanges", "d"), ("a", "GetChangesAll", "d"), ("a", "DCSync", "d"),
                   ("b", "WriteDacl", "d"), ("b", "GenericAll", "d")], d="Domain")
    assert {tuple(e.shown) for e in graph.edges} == {("DCSync",), ("GenericAll", "WriteDacl")}


# Layout

def random_graph(seed):
    rng = random.Random(seed)
    n = rng.randint(2, 28)
    edges = {(f"n{rng.randrange(n)}", rng.choice(["GenericAll", "MemberOf", "ForceChangePassword"]),
              f"n{rng.randrange(n)}") for _ in range(rng.randint(1, n * 2))}
    return build(edges, **{f"n{i}": rng.choice(["User", "Group", "Computer"]) for i in range(n)})


@pytest.mark.parametrize("mode", ["right", "right-wide", "down"])
@pytest.mark.parametrize("seed", range(15))
def test_nothing_overlaps_whatever_the_graph(seed, mode):
    graph = random_graph(seed)
    if not graph.edges:
        pytest.skip("no edges")
    painter = _Painter(graph, themes.load("report"), Options(), mode, 468)
    rects = []
    for n, box in painter.layout.boxes.items():
        if n[0] == "\0" and box.above <= 2:
            continue
        x, y = painter.at[n]
        for a, b, c, d in box.rects():
            if painter.vertical:
                a, b, c, d = c, d, a, b
            rects.append((n, x + a, x + b, y + c, y + d))
            assert x + a >= 0 and x + b <= painter.w and y + c >= 0 and y + d <= painter.h
    for i, (n, x0, x1, y0, y1) in enumerate(rects):
        for m, a0, a1, b0, b1 in rects[i + 1:]:
            if n != m:
                assert not (x0 < a1 - 0.01 and a0 < x1 - 0.01 and y0 < b1 - 0.01 and b0 < y1 - 0.01)


def test_leaves_of_a_tree_are_evenly_spaced():
    graph = example("object-control").fold(4)
    painter = _Painter(graph, themes.load("report"), Options(), "right-wide", 468)
    ys = sorted(painter.at[e.target][1] for e in graph.edges)
    gaps = [b - a for a, b in zip(ys, ys[1:])]
    assert max(gaps) - min(gaps) < 7, gaps


def test_wrapping_loses_no_characters():
    font = themes.load("report").strong
    for name in ("svc_sharepoint_farm_prod", "Exchange Windows Permissions", "x" * 80):
        lines = wrap(name, font, 9, 80)
        assert all(font.width(line, 9) <= 80 for line in lines)
        assert re.sub(r"\s", "", "".join(lines)) == re.sub(r"\s", "", name)


# Command line

def run(*args):
    return main([str(a) for a in args])


def test_writes_every_format_at_its_print_size(capsys):
    assert run("file", EXAMPLES / "attack-path.json", "-o", "a.png", "-o", "a.pdf",
               "-o", "a.svg") == 0
    png = Path("a.png").read_bytes()
    assert png.startswith(b"\x89PNG") and b"pHYs" in png and b"ForceChangePassword" in png
    assert Path("a.pdf").read_bytes().startswith(b"%PDF")
    assert "<text" not in Path("a.svg").read_text(), "SVG must not depend on installed fonts"
    assert "6 objects" in capsys.readouterr().out


def test_from_and_to_keep_only_the_paths_between():
    assert run("file", EXAMPLES / "domain-admins.json", "--from", "j.kowalski", "--to",
               "domain admins", "-o", "a.svg") == 0
    text = Path("a.svg").read_text()
    assert "JUMP01" in text and "k.larsen" not in text and "PKI Admins" not in text


def test_unconnected_ends_are_an_error(capsys):
    assert run("file", EXAMPLES / "domain-admins.json", "--from", "domain admins", "--to",
               "j.kowalski") == 1
    assert "connects" in capsys.readouterr().err


@pytest.mark.parametrize("extra", [[], ["--names"], ["--expand"], ["--members", "m.csv"]])
def test_redacted_names_appear_nowhere(extra):
    assert run("file", EXAMPLES / "object-control.json", "--redact", "a.bishop*", "--redact",
               "exchange admins", "-o", "a.svg", "-o", "a.png", *extra) == 0
    for path in Path(".").glob("*.*"):
        content = path.read_bytes().lower()
        assert b"a.bishop" not in content and b"exchange admins" not in content, path


@pytest.mark.parametrize("extra", [[], ["--expand"]])
def test_members_lists_every_object(extra):
    run("file", EXAMPLES / "object-control.json", "--members", "m.csv", "-o", "a.svg", *extra)
    assert len(Path("m.csv").read_text().splitlines()) == 1 + 195


def test_hiding_happens_before_paths_are_worked_out(capsys):
    Path("g.json").write_text(json.dumps({
        "nodes": {i: {"label": i, "kind": "User"} for i in "abcd"},
        "edges": [{"source": s, "target": t, "kind": k} for s, k, t in
                  [("a", "Contains", "b"), ("b", "MemberOf", "c"), ("c", "AdminTo", "d")]]}))
    assert run("file", "g.json", "--from", "a", "--to", "d", "--hide", "contains") == 1
    assert "connects" in capsys.readouterr().err


def test_redaction_reaches_the_default_filename_and_domain():
    Path("ALICE.json").write_text(json.dumps({
        "nodes": {"1": {"label": "ALICE@HIDDENCORP.TEST", "kind": "User"},
                  "2": {"label": "BOB@PUBLIC.TEST", "kind": "User"}},
        "edges": [{"source": "1", "target": "2", "kind": "GenericAll"}]}))
    assert run("file", "ALICE.json", "--redact", "alice") == 0
    assert Path("redacted.png").exists() and not Path("ALICE.png").exists()
    assert b"hiddencorp" not in Path("redacted.png").read_bytes().lower()


def test_selected_starts_never_fold_with_other_objects():
    graph = build([("root", "MemberOf", m) for m in ("m1", "m2", "m3", "other")]
                  + [(m, "AdminTo", "end") for m in ("m1", "m2", "m3", "other")])
    folded = graph.fold(2, apart=({"m1", "m2", "m3"},))
    assert sorted(len(n.members) for n in folded.nodes.values()) == [0, 0, 0, 3]


def test_highlight_may_overlap_its_own_start():
    graph = build([("a", "AdminTo", "b")])
    assert graph.shortest_path({"a", "b"}, {"b"}) == ["a", "b"]


def test_dense_graphs_are_refused_with_advice(capsys):
    Path("g.json").write_text(json.dumps({
        "nodes": {str(i): {"label": str(i), "kind": "User"} for i in range(500)},
        "edges": [{"source": str(i), "target": str(i + 1), "kind": "MemberOf"}
                  for i in range(499)]}))
    assert run("file", "g.json") == 1
    assert "too many" in capsys.readouterr().err


@pytest.mark.parametrize("payload", [
    [], {}, {"nodes": {"1": {}}, "edges": [{"source": "1"}]},
    {"nodes": [{"id": None}, {"id": None}], "edges": []},
    {"nodes": {"1": None}, "edges": []}, {"nodes": [{"id": "a"}, {"id": "a"}], "edges": []},
])
def test_malformed_graphs_are_reported(payload):
    with pytest.raises(GraphError):
        Graph.from_json(payload)


def test_an_empty_graph_is_an_error(capsys):
    Path("g.json").write_text('{"nodes": {}, "edges": []}')
    assert run("file", "g.json") == 1
    assert "empty" in capsys.readouterr().err


def test_redacting_a_domain_hides_it_under_every_object():
    Path("g.json").write_text(json.dumps({
        "nodes": {"1": {"label": "HIDDENCORP.TEST", "kind": "Domain"},
                  "2": {"label": "ALICE@HIDDENCORP.TEST", "kind": "User"},
                  "3": {"label": "BOB@OTHER.TEST", "kind": "User"}},
        "edges": [{"source": "1", "target": "2", "kind": "Contains"},
                  {"source": "2", "target": "3", "kind": "GenericAll"}]}))
    assert run("file", "g.json", "--redact", "hiddencorp.test", "-o", "a.svg") == 0
    painter = _Painter(_redacted("g.json"), themes.load("report"),
                       Options(show_domain=True), "down", 468)
    assert "hiddencorp" not in " ".join(painter.paint()[0]).lower()


def _redacted(path):
    graph = Graph.from_json(json.loads(Path(path).read_text()))
    graph.redact(["hiddencorp.test"])
    return graph


def test_node_id_zero_is_an_id():
    graph = Graph.from_json({"nodes": [{"id": 0, "objectId": "x"}, {"id": 1}],
                             "edges": [{"source": 0, "target": 1, "kind": "MemberOf"}]})
    assert graph.edges[0].source == "0"


def test_null_fields_are_tolerated():
    graph = Graph.from_json({"nodes": {"1": {"kinds": None, "properties": None}}, "edges": None})
    assert graph.nodes["1"].name == "1"


def test_json_describes_the_figure_without_leaking_redactions(capsys):
    assert run("file", EXAMPLES / "object-control.json", "--json", "-o", "a.png",
               "--redact", "exchange admins") == 0
    said = capsys.readouterr().out
    result = json.loads(said)
    assert result["objects"] == 195 and result["drawn"] == 5 and result["warnings"] == []
    assert result["folded"] == ["143 users", "12 groups", "38 computers"]
    assert result["target"] == ["Backup Operators@corp.example"]
    assert Path(result["files"][0]).exists() and "exchange admins" not in said.lower()


def test_skill_only_mentions_options_that_exist(capsys):
    assert run("skill") == 0
    skill = capsys.readouterr().out
    assert skill.startswith("---\nname: bhshot\n")
    with pytest.raises(SystemExit):
        run("query", "--help")
    known = set(re.findall(r"--[a-z]+", capsys.readouterr().out)) | {"--new"}
    assert set(re.findall(r"--[a-z]+", skill)) <= known


# Editing

def drawn(capsys, *args):
    assert run("file", *args, "--json", "-o", "a.svg") == 0
    return json.loads(capsys.readouterr().out)


def test_drop_removes_an_object_and_what_only_it_connected(capsys):
    result = drawn(capsys, EXAMPLES / "domain-admins.json", "--drop", "it support")
    assert sorted(result["dropped"]) == ["IT Support@corp.example", "j.kowalski@corp.example",
                                         "k.larsen@corp.example"]
    assert "svc_deploy AdminTo JUMP01" in result["alt_text"]


def test_drop_never_bridges_the_gap(capsys):
    assert run("file", EXAMPLES / "attack-path.json", "--drop", "fs01", "--from", "m.alvarez",
               "--to", "domain admins") == 1
    assert "connects" in capsys.readouterr().err


def test_rename_changes_the_label_and_nothing_else(capsys):
    result = drawn(capsys, EXAMPLES / "object-control.json", "--rename", "a.bishop=Finance lead",
                   "--members", "m.csv")
    assert result["renamed"] == [{"from": "a.bishop@corp.example", "to": "Finance lead"}]
    assert result["folded"][0] == "142 users", "a renamed object has to stay visible"
    assert "WriteDacl Finance lead" in result["alt_text"]
    assert "Finance lead,a.bishop@corp.example,User" in Path("m.csv").read_text()


@pytest.mark.parametrize("change, message", [
    ("a.*=X", "one at a time"), ("a.bishop=Exchange Admins", "already called"),
    ("a.bishop", "OLD=NEW"), ("nobody=X", "nobody"),
])
def test_rename_refuses_to_confuse(change, message, capsys):
    assert run("file", EXAMPLES / "object-control.json", "--rename", change) == 1
    assert message in capsys.readouterr().err


def test_keep_holds_objects_out_of_a_fold(capsys):
    result = drawn(capsys, EXAMPLES / "object-control.json", "--keep", "ws00[12]", "--keep", "HR")
    assert result["folded"] == ["143 users", "11 groups", "36 computers"]
    assert result["drawn"] == 8


def test_saved_graphs_draw_the_same_figure(capsys):
    first = drawn(capsys, EXAMPLES / "domain-admins.json", "--drop", "sql01", "--save", "s/g.json")
    again = drawn(capsys, "s/g.json", "--drop", "sql01")
    assert first == again
    assert "SQL01" in Path("s/g.json").read_text(), "the saved graph is the whole graph"


def test_a_saved_graph_can_be_edited_by_hand(capsys):
    drawn(capsys, EXAMPLES / "attack-path.json", "--save", "g.json")
    text = Path("g.json").read_text()
    lines = [line for line in text.splitlines() if "SVC_BACKUP" in line]
    assert len(lines) == 1, "one line per object"
    graph = json.loads(text)
    graph["nodes"]["3"]["label"] = "Backup account"
    graph["nodes"]["new"] = {"label": "VAULT01", "kind": "Computer"}
    graph["edges"].append({"source": "3", "kind": "AdminTo", "target": "new"})
    Path("g.json").write_text(json.dumps(graph))
    said = drawn(capsys, "g.json")["alt_text"]
    assert "Backup account AdminTo VAULT01" in said and "svc_backup" not in said


def test_saving_and_redacting_do_not_mix(capsys):
    assert run("file", EXAMPLES / "delegation.json", "--redact", "dc01", "--save", "g.json") == 1
    assert not Path("g.json").exists()


def test_a_redacted_domain_stays_hidden_after_its_object_is_trimmed(capsys):
    Path("g.json").write_text(json.dumps({
        "nodes": {"1": {"label": "HIDDENCORP.TEST", "kind": "Domain"},
                  "2": {"label": "ALICE@HIDDENCORP.TEST", "kind": "User"},
                  "3": {"label": "BOB@HIDDENCORP.TEST", "kind": "User", "isTierZero": True}},
        "edges": [{"source": "1", "target": "2", "kind": "Contains"},
                  {"source": "2", "target": "3", "kind": "GenericAll"}]}))
    result = drawn(capsys, "g.json", "--redact", "hiddencorp.test", "--from", "alice")
    assert "hiddencorp" not in json.dumps(result).lower()
    painter = _Painter(_redacted("g.json").subgraph({"2", "3"}), themes.load("report"),
                       Options(target={"3"}), "right", 468)
    assert "hiddencorp" not in " ".join(painter.paint()[0]).lower()


def test_redacting_a_domain_covers_folds_labels_and_ids(capsys):
    nodes = {str(i): {"label": f"U{i}@HIDDENCORP.TEST", "kind": "User",
                      "objectId": f"HIDDENCORP.TEST-S-1-5-{i}"} for i in range(5)}
    nodes |= {"d": {"label": "HIDDENCORP.TEST", "kind": "Domain"},
              "s": {"label": "CHILD.HIDDENCORP.TEST", "kind": "Domain"},
              "w": {"label": "WS01.HIDDENCORP.TEST", "kind": "Computer"},
              "x": {"label": "WS02.HIDDENCORP.TEST", "kind": "Computer",
                    "properties": {"domain": "OTHER.TEST"}},
              "g": {"label": "HIDDENCORP.TEST-S-1-5-99", "kind": "Group"},
              "r": {"label": "ROOT@OTHER.TEST", "kind": "Group"}}
    edges = [{"source": "r", "target": t, "kind": "GenericAll"} for t in nodes if t != "r"]
    Path("g.json").write_text(json.dumps({"nodes": nodes, "edges": edges}))
    for extra in ([], ["--names"], ["--expand"]):
        result = drawn(capsys, "g.json", "--redact", "hiddencorp.test", "--members", "m.csv", *extra)
        assert "hiddencorp" not in json.dumps(result).lower()
        assert "hiddencorp" not in Path("m.csv").read_text().lower()
    graph = _redacted("g.json").fold(2)
    painter = _Painter(graph, themes.load("report"), Options(show_domain=True), "right", 468)
    assert "hiddencorp" not in " ".join(painter.paint()[0]).lower()


def test_a_new_name_cannot_undo_a_redaction(capsys):
    assert run("file", EXAMPLES / "delegation.json", "--redact", "dc01", "--rename",
               "web02=DC01") == 1
    Path("g.json").write_text(json.dumps({
        "nodes": {"1": {"label": "HIDDENCORP.TEST", "kind": "Domain"},
                  "2": {"label": "BOB@OTHER.TEST", "kind": "User"}},
        "edges": [{"source": "1", "target": "2", "kind": "Contains"}]}))
    assert run("file", "g.json", "--redact", "hiddencorp.test", "--rename",
               "bob=BOB@HIDDENCORP.TEST") == 1
    assert capsys.readouterr().err


def test_duplicate_ids_in_an_edited_file_are_an_error(capsys):
    Path("g.json").write_text('{"nodes": {"2": {"label": "A"}, "2": {"label": "B"}}, "edges": []}')
    assert run("file", "g.json") == 1
    assert "two entries called '2'" in capsys.readouterr().err


def test_outputs_never_overwrite_each_other_or_the_input(capsys):
    Path("g.json").write_text((EXAMPLES / "delegation.json").read_text())
    before = Path("g.json").read_text()
    assert run("file", "g.json", "--save", "g.json") == 1
    assert run("file", "g.json", "--save", "x.json", "--members", "x.json") == 1
    assert Path("g.json").read_text() == before


# Queries

TOML = """
[query.helpdesk]
about = "Helpdesk rights"
cypher = "MATCH p=(s)-[:{abuse}]->() WHERE s.objectid = '{name}' RETURN p LIMIT 10"
name_is = "start"

[query.dcsync]
cypher = "MATCH (mine) RETURN mine"
"""


def test_imported_queries_join_and_override_the_built_in_ones(capsys):
    Path("team.toml").write_text(TOML)
    assert run("query", "--import", "team.toml") == 0
    assert "2 queries" in capsys.readouterr().out
    assert run("query", "--json") == 0
    listed = {q["name"]: q for q in json.loads(capsys.readouterr().out)}
    assert listed["helpdesk"] == {"name": "helpdesk", "about": "Helpdesk rights",
                                  "takes_name": True, "from": "team.toml"}
    assert listed["dcsync"]["from"] == "team.toml" and listed["owned"]["from"] == "built-in"
    mine = queries.load(themes.config_dir() / "queries")
    text = queries.expand(queries.find(mine, "HELPDESK"), "S-1-5")
    assert "GenericAll|" in text and "'S-1-5'" in text and "{" not in text


def test_query_names_ignore_case_and_comments(tmp_path):
    (tmp_path / "a.toml").write_text(
        "[query.DCSync]\ncypher = 'MATCH (n) RETURN n // like {name}'")
    found = queries.load(tmp_path)
    assert queries.find(found, "dcsync").origin == "a.toml"
    assert not queries.find(found, "DCSYNC").takes_name


def test_the_bloodhound_query_library_format_can_be_imported(capsys):
    Path("Queries.json").write_text(json.dumps([
        {"name": "All Domain Admins", "description": "Two\nlines", "query": "MATCH (n) RETURN n",
         "guid": "x", "platforms": ["Active Directory"]}]))
    assert run("query", "--import", "Queries.json") == 0
    found = queries.find(queries.load(themes.config_dir() / "queries"), "all domain admins")
    assert (found.about, found.cypher) == ("Two lines", "MATCH (n) RETURN n")


@pytest.mark.parametrize("text, message", [
    ("[query.x]\nabout = 'no cypher'", "'x' has no Cypher"),
    ("[query.x]\ncypher = 'RETURN 1'\ncolour = 'red'", "colour"),
    ("[query.x]\ncypher = 'RETURN 1'\nname_is = 'middle'", "start or target"),
    ("cypher = 'RETURN 1'", "[query.NAME]"),
    ("[query.x", "team.toml"),
])
def test_query_file_mistakes_are_named(text, message, capsys):
    Path("team.toml").write_text(text)
    assert run("query", "--import", "team.toml") == 1
    assert message in capsys.readouterr().err
    assert not (themes.config_dir() / "queries").exists()


def test_every_built_in_query_is_complete(tmp_path):
    for q in queries.load(tmp_path / "none").values():
        text = queries.expand(q, "S-1-5")
        assert q.about and text.endswith("RETURN p LIMIT 1000"), q.name
        assert not re.search(r"\{\w+\}", text), q.name
        assert q.takes_name == bool(q.name_is), q.name


# Themes

def test_a_users_own_report_theme_does_not_break_the_others():
    folder = themes.config_dir() / "themes"
    folder.mkdir(parents=True)
    (folder / "report.toml").write_text('[colors]\nstart = "#123456"\n')
    assert themes.load("report").colors["start"] == "#123456"
    assert themes.load("mono").colors["start"] != "#123456"


def test_builtin_theme_names_are_reserved():
    assert run("themes", "--new", "report") == 1
    assert themes.load("dark")


def test_fonts_are_found_beside_the_theme_that_names_them(tmp_path):
    folder = tmp_path / "brand"
    folder.mkdir()
    (folder / "Strong.ttf").write_bytes((themes.FONTS / "IBMPlexSans-SemiBold.ttf").read_bytes())
    (folder / "t.toml").write_text('[text]\nfont_strong = "Strong.ttf"')
    look = themes.load(str(folder / "t.toml"))
    assert look.strong.path == folder / "Strong.ttf"
    assert look.regular.family == "IBM Plex Sans"


def test_a_team_theme_overrides_only_what_it_names(capsys):
    assert run("themes", "--new", "acme") == 0
    path = Path(capsys.readouterr().out.strip())
    assert themes.load("acme").data == themes.load("report").data
    path.write_text('[colors]\nstart = "#123456"\n')
    acme = themes.load("acme")
    assert acme.colors["start"] == "#123456"
    assert acme.colors["target"] == themes.load("report").colors["target"]


@pytest.mark.parametrize("text, message", [
    ('[colors]\nstrat = "#123456"', "colors.strat"),
    ('[colors]\nstart = "blue"', "must be a colour"),
    ('[node]\nshape = "star"', "circle, square or ring"),
    ('[node]\nsize = 0', "above 0"),
    ('extends = "t.toml"', "extends itself"),
    ('[text]\nfont = "No Such Font"', "not installed"),
])
def test_theme_mistakes_are_named(text, message, capsys):
    Path("t.toml").write_text(text)
    assert run("file", EXAMPLES / "delegation.json", "-t", "t.toml") == 1
    assert message in capsys.readouterr().err


# API

@pytest.fixture
def server():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"] or 0))
            seen.append((self.path, dict(self.headers), body))
            query = json.loads(body)["query"]
            full = {"data": {"nodes": {"1": {"label": "A", "kind": "User"}}, "edges": []}}
            code, reply = {
                "none": (404, {"errors": [{"message": "resource not found"}]}),
                "MATCH p LIMIT 1": (200, full), "MATCH p SKIP 1 LIMIT 1": (200, full),
                "MATCH q LIMIT 1": (200, full),
                "MATCH q SKIP 1 LIMIT 1": (404, {"errors": [{"message": "not found"}]}),
                "MATCH p=shortestPath(r) RETURN p LIMIT 9": (200, full),
                "MATCH s SKIP 2 LIMIT 1 // LIMIT 5": (200, full),
                "MATCH s SKIP 3 LIMIT 1": (200, full),
                "MATCH t // LIMIT 1": (200, full),
                "MATCH u LIMIT 1": (200, full),
                "MATCH (n) WHERE n.name <> 'shortestPath(' RETURN n LIMIT 9": (200, full),
                "MATCH (n) WHERE n.name <> 'shortestPath(' RETURN n SKIP 9 LIMIT 1": (200, full),
                "MATCH u SKIP 1 LIMIT 1": (500, {"errors": [{"message": "timed out"}]}),
                "bad": (400, {"errors": [{"message": "could not be parsed"}]}),
                "count": (200, {"data": {"nodes": {}, "edges": [], "literals": [{"value": 3}]}}),
            }[query]
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(reply).encode())

        def log_message(self, *_):
            pass

    http = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield Client(f"http://127.0.0.1:{http.server_port}", "id", "key"), seen
    http.shutdown()


def test_api_replies_are_told_apart(server):
    client, seen = server
    with pytest.raises(NoResults, match="matched nothing"):
        client.cypher("none")
    with pytest.raises(NoResults, match="RETURN p"):
        client.cypher("count")
    with pytest.raises(ApiError, match="could not be parsed"):
        client.cypher("bad")
    assert seen[0][1]["Authorization"] == "bhesignature id"


def test_hitting_the_query_limit_is_noticed(server):
    client, seen = server
    assert client.cypher("MATCH p LIMIT 1").limit == 1
    assert client.cypher("MATCH q LIMIT 1").limit == 0
    asked = len(seen)
    assert client.cypher("MATCH p=shortestPath(r) RETURN p LIMIT 9").limit == 0
    assert len(seen) == asked + 1, "a small result needs no second query"
    assert client.cypher("MATCH s SKIP 2 LIMIT 1 // LIMIT 5").limit == 1
    assert client.cypher("MATCH (n) WHERE n.name <> 'shortestPath(' RETURN n LIMIT 9").limit == 9
    assert client.cypher("MATCH t // LIMIT 1").limit == 0
    assert client.cypher("MATCH u LIMIT 1").limit == -1, "a failed check is not a pass"


def test_a_truncated_graph_warns_even_after_saving(capsys):
    Path("g.json").write_text(json.dumps({"data": {
        "nodes": {"1": {"label": "A", "kind": "User"}}, "edges": [], "limit": 1000}}))
    result = drawn(capsys, "g.json", "--save", "h.json")
    assert "limit of 1000" in result["warnings"][0]
    assert drawn(capsys, "h.json")["warnings"] == result["warnings"]
