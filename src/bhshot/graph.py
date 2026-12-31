from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

STRUCTURAL = {
    "MemberOf", "Contains", "GPLink", "TrustedBy", "SameForestTrust",
    "CrossForestTrust", "LocalToComputer", "MemberOfLocalGroup", "PublishedTo",
    "IssuedSignedBy", "EnterpriseCAFor", "RootCAFor", "TrustedForNTAuth",
    "NTAuthStoreFor", "HostsCAService", "AZContains", "AZMemberOf",
}
# Priority order for sorting parallel edges.
POTENCY = [
    "DCSync", "GenericAll", "Owns", "WriteOwner", "WriteDacl", "AllExtendedRights", "GenericWrite",
    "AdminTo", "ForceChangePassword", "AddKeyCredentialLink", "AllowedToDelegate", "AllowedToAct",
    "AddAllowedToAct", "AddMember",
]
TITLE_CASED = {"OU", "Container", "GPO", "Group"}
# Fallback display names for unresolved well-known SIDs.
WELL_KNOWN = {
    "S-1-1-0": "Everyone", "S-1-5-4": "Interactive", "S-1-5-7": "Anonymous Logon",
    "S-1-5-9": "Enterprise Domain Controllers", "S-1-5-11": "Authenticated Users",
    "S-1-5-18": "Local System",
}


class GraphError(ValueError):
    pass


@dataclass
class Node:
    id: str
    label: str
    kind: str
    tier_zero: bool = False
    owned: bool = False
    props: dict = field(default_factory=dict)
    members: list[Node] = field(default_factory=list)
    redacted: bool = False
    domain_redacted: bool = False
    alias: str = ""  # set by --rename

    @property
    def domain(self) -> str:
        if self.kind == "Domain":
            return self.label.lower()
        domain = self.props.get("domain")
        if not domain and "@" in self.label:
            domain = self.label.rsplit("@", 1)[1]
        return str(domain or "").lower()

    @property
    def name(self) -> str:
        return self.alias or self.real_name

    @property
    def real_name(self) -> str:
        """Display name without domain suffix, restoring original casing when available."""
        if self.kind == "Domain":
            return self.label.lower()
        domain = self.domain
        name = self.label
        for suffix in (f"@{domain}", f".{domain}"):
            if domain and name.lower().endswith(suffix):
                name = name[: -len(suffix)]
                break
        if m := re.fullmatch(r"(?:.*-)?(S-1-[\d-]+)", self.label):
            name = WELL_KNOWN.get(m[1], m[1])
        account = str(self.props.get("samaccountname") or "")
        if account.rstrip("$").lower() == name.rstrip("$").lower():
            return account.rstrip("$") if self.kind == "Computer" else account
        if self.kind in TITLE_CASED and name.isupper():
            return " ".join(
                w.capitalize() if w.isalpha() and len(w) > 3 else w for w in name.split(" ")
            )
        if self.kind == "User" and name.isupper():
            return name.lower()
        return name

    def matches(self, pattern: str) -> bool:
        pattern = pattern.lower()
        return any(
            fnmatchcase(s.lower(), pattern)
            for s in (self.label, self.name, self.real_name, str(self.props.get("objectid", "")), self.id)
        )


@dataclass
class Edge:
    source: str
    target: str
    kinds: list[str]

    @property
    def structural(self) -> bool:
        return all(k in STRUCTURAL for k in self.kinds)

    @property
    def shown(self) -> list[str]:
        """Omit redundant GetChanges/GetChangesAll edges when DCSync is present."""
        if "DCSync" in self.kinds:
            return [k for k in self.kinds if k not in ("GetChanges", "GetChangesAll")]
        return self.kinds


@dataclass
class Graph:
    nodes: dict[str, Node]
    edges: list[Edge]
    loops: list[tuple[str, str]] = field(default_factory=list)  # omitted self-loops (id, kind)
    limit: int = 0  # query LIMIT value if results were truncated

    @classmethod
    def from_json(cls, payload: object) -> Graph:
        """Parse a BloodHound API response or exported graph JSON."""
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            payload = payload["data"]
        if not isinstance(payload, dict):
            raise GraphError("not a BloodHound graph: expected a JSON object")
        if "nodes" in payload and "edges" in payload:
            raw_nodes, raw_edges = payload["nodes"] or {}, payload["edges"] or []
            if isinstance(raw_nodes, list):
                keyed = {}
                for n in raw_nodes:
                    key = n.get("id") if isinstance(n, dict) else None
                    key = n.get("objectId") if key is None and isinstance(n, dict) else key
                    if key is None:
                        raise GraphError("not a BloodHound graph: a node has no ID")
                    keyed[str(key)] = n
                if len(keyed) < len(raw_nodes):
                    raise GraphError("not a BloodHound graph: some nodes share an ID")
                raw_nodes = keyed
        elif any(isinstance(v, dict) and "id1" in v for v in payload.values()) or any(
            isinstance(v, dict) and "nodetype" in (v.get("data") or {}) for v in payload.values()
        ):
            raw_nodes, raw_edges = _legacy(payload)
        elif "meta" in payload:
            raise GraphError(
                "this is SharpHound collector output, not a graph. Upload it to BloodHound, "
                "run a query, then use Export > JSON"
            )
        else:
            raise GraphError("not a BloodHound graph: no nodes and edges found")

        nodes = {}
        for key, n in raw_nodes.items():
            if not isinstance(n, dict):
                raise GraphError(f"not a BloodHound graph: node {key} is empty")
            props = dict(n.get("properties") or {})
            props["objectid"] = props.get("objectid") or n.get("objectId") or ""
            nodes[str(key)] = Node(
                id=str(key),
                label=str(n.get("label") or n.get("objectId") or key),
                kind=n.get("kind") or next(
                    (k for k in n.get("kinds") or [] if k not in ("Base", "AZBase")
                     and not k.startswith("Tag_")), "Unknown"),
                tier_zero=bool(n.get("isTierZero")),
                owned=bool(n.get("isOwnedObject")),
                props=props,
            )

        merged: dict[tuple[str, str], Edge] = {}
        loops = []
        for e in raw_edges:
            if not isinstance(e, dict) or e.get("source") is None or e.get("target") is None:
                raise GraphError("not a BloodHound graph: a relationship is missing an end")
            s, t = str(e["source"]), str(e["target"])
            if s not in nodes or t not in nodes:
                raise GraphError(f"a relationship refers to a missing object: {s} to {t}")
            kind = e.get("kind") or e.get("label") or "Unknown"
            if s == t:
                loops.append((s, kind))
                continue
            edge = merged.setdefault((s, t), Edge(s, t, []))
            if kind not in edge.kinds:
                edge.kinds.append(kind)
        for edge in merged.values():
            edge.kinds.sort(key=lambda k: (
                k in STRUCTURAL, POTENCY.index(k) if k in POTENCY else len(POTENCY), k))
        return cls(nodes, list(merged.values()), loops, int(payload.get("limit") or 0))

    def to_json(self) -> str:
        """Serialize the graph to JSON with one node or edge per line."""
        nodes = [f"{json.dumps(n.id)}: " + json.dumps({
            "label": n.label, "kind": n.kind, "isTierZero": n.tier_zero, "isOwnedObject": n.owned,
            "properties": {k: n.props[k] for k in ("samaccountname", "domain", "objectid")
                           if n.props.get(k)},
        }, ensure_ascii=False) for n in self.nodes.values()]
        edges = [(e.source, k, e.target) for e in self.edges for k in e.kinds]
        edges += [(i, k, i) for i, k in self.loops]
        edges = [json.dumps({"source": s, "kind": k, "target": t}) for s, k, t in edges]
        return (f'{{"limit": {self.limit},\n"nodes": {{\n' + ",\n".join(nodes)
                + '\n},\n"edges": [\n' + ",\n".join(edges) + "\n]}\n")

    def redact(self, patterns: list[str]) -> None:
        for pattern in patterns:
            for i in self.find(pattern):
                self.nodes[i].redacted = True
        secret = {n.domain for n in self.nodes.values() if n.redacted and n.kind == "Domain"}
        ends = tuple(f"{mark}{d}" for d in secret for mark in "@.")
        for n in self.nodes.values() if secret else []:
            # Labels can carry the domain even when the properties leave it out.
            carried = next((d for d in secret if n.label.lower().endswith((f"@{d}", f".{d}"))), "")
            if carried and n.kind != "Domain":
                n.props["domain"] = carried
            n.domain_redacted = n.domain in secret or n.domain.endswith(ends)
            n.redacted = n.redacted or (n.kind == "Domain" and n.domain_redacted)

    def rename(self, old: str, new: str, redacted: list[str] = ()) -> str:
        found = self.find(old)
        if len(found) > 1:
            raise GraphError(f"{old!r} matches {len(found)} objects. Rename one at a time")
        node = self.nodes[found.pop()]
        if any(n.name.lower() == new.lower() for n in self.nodes.values() if n is not node):
            raise GraphError(f"another object is already called {new!r}")
        hidden = any(new.lower() in (n.label.lower(), n.real_name.lower())
                     for n in self.nodes.values() if n.redacted)
        secret = {n.domain for n in self.nodes.values() if n.redacted and n.kind == "Domain"}
        hidden = hidden or any(d in new.lower() for d in secret)
        if hidden or any(fnmatchcase(new.lower(), p.lower()) for p in redacted):
            raise GraphError("the new name is one you asked to redact")
        node.alias = new
        return node.id

    def drop(self, patterns: list[str]) -> Graph:
        """Remove matching nodes and any nodes they leave isolated."""
        gone = set().union(*map(self.find, patterns))
        edges = [e for e in self.edges if e.source not in gone and e.target not in gone]
        before = {i for e in self.edges for i in (e.source, e.target)}
        after = {i for e in edges for i in (e.source, e.target)}
        return Graph({i: n for i, n in self.nodes.items()
                      if i not in gone and (i in after or i not in before)}, edges)

    def find(self, pattern: str) -> set[str]:
        found = {n.id for n in self.nodes.values() if n.matches(pattern)}
        if not found:
            raise GraphError(f"nothing in this graph is named {pattern!r}")
        return found

    def subgraph(self, keep: set[str]) -> Graph:
        return Graph(
            {i: n for i, n in self.nodes.items() if i in keep},
            [e for e in self.edges if e.source in keep and e.target in keep],
        )

    def neighbours(self, forward: bool = True) -> dict[str, list[str]]:
        out = defaultdict(list)
        for e in self.edges:
            a, b = (e.source, e.target) if forward else (e.target, e.source)
            out[a].append(b)
        return out

    def reachable(self, start: set[str], forward: bool = True) -> set[str]:
        adjacent, seen, queue = self.neighbours(forward), set(start), deque(start)
        while queue:
            for n in adjacent[queue.popleft()]:
                if n not in seen:
                    seen.add(n)
                    queue.append(n)
        return seen

    def shortest_path(self, start: set[str], end: set[str]) -> list[str]:
        adjacent, parent, queue = self.neighbours(), dict.fromkeys(start), deque(sorted(start))
        while queue:
            n = queue.popleft()
            for m in adjacent[n]:
                if m in end:
                    path = [m, n]
                    while parent[path[-1]] is not None:
                        path.append(parent[path[-1]])
                    return path[::-1]
                if m not in parent:
                    parent[m] = n
                    queue.append(m)
        return []

    def without_edges(self, kinds: set[str], keep: set[str] = frozenset()) -> Graph:
        """Remove specified edge kinds and any nodes they leave isolated."""
        lowered = {k.lower() for k in kinds}
        edges = []
        for e in self.edges:
            left = [k for k in e.kinds if k.lower() not in lowered]
            if left:
                edges.append(Edge(e.source, e.target, left))
        before = {i for e in self.edges for i in (e.source, e.target)}
        after = {i for e in edges for i in (e.source, e.target)}
        return Graph(
            {i: n for i, n in self.nodes.items() if i in after or i not in before or i in keep},
            edges,
        )

    def fold(self, minimum: int, keep: set[str] = frozenset(),
             apart: tuple[set[str], ...] = ()) -> Graph:
        """Group nodes of the same kind, domain, and tier that share identical edges.

        Nodes in `keep` and owned nodes are never folded. Nodes in `apart` sets
        only fold with members of the same set.
        """
        graph = self
        if not self.edges and len(self.nodes) <= 24:
            return self
        while True:
            links = defaultdict(set)
            for e in graph.edges:
                kinds = tuple(e.kinds)
                links[e.source].add(("out", e.target, kinds))
                links[e.target].add(("in", e.source, kinds))
            groups = defaultdict(list)
            for n in graph.nodes.values():
                if n.id not in keep and not n.owned:
                    one = (n.members or [n])[0].id
                    groups[n.kind, n.tier_zero, n.domain, tuple(one in s for s in apart),
                           frozenset(links[n.id])].append(n)
            ready = [g for g in groups.values() if sum(max(1, len(n.members)) for n in g) >= minimum
                     and len(g) > 1]
            if not ready:
                return graph
            alias, nodes = {}, dict(graph.nodes)
            for group in ready:
                members = [m for n in group for m in (n.members or [n])]
                members.sort(key=lambda m: m.name.lower())
                first = group[0]
                folded = Node(f"\1fold:{first.id}", first.label, first.kind, first.tier_zero,
                              props=first.props, members=members,
                              domain_redacted=first.domain_redacted)
                for n in group:
                    alias[n.id] = folded.id
                    del nodes[n.id]
                nodes[folded.id] = folded
            merged = {}
            for e in graph.edges:
                s, t = alias.get(e.source, e.source), alias.get(e.target, e.target)
                merged.setdefault((s, t), Edge(s, t, e.kinds))
            graph = Graph(nodes, list(merged.values()))


def _legacy(items: dict) -> tuple[dict, list]:
    """Parse legacy flat BloodHound UI graph format."""
    nodes, edges = {}, []
    for key, item in items.items():
        if not isinstance(item, dict):
            continue
        data = item.get("data") or {}
        label = item.get("label")
        label = label.get("text") if isinstance(label, dict) else label
        if "id1" in item:
            edges.append({"source": item["id1"], "target": item["id2"], "kind": label})
        else:
            tags = str(data.get("system_tags") or "")
            nodes[key] = {
                "label": data.get("name") or label or data.get("objectid"), "kind": data.get("nodetype"),
                "objectId": data.get("objectid", ""), "properties": data,
                "isTierZero": data.get("isTierZero", "admin_tier_0" in tags),
                "isOwnedObject": data.get("isOwnedObject", "owned" in tags),
            }
    return nodes, edges


KIND_NAMES = {
    "OU": "OU", "GPO": "GPO", "AIACA": "AIA CA", "RootCA": "Root CA",
    "EnterpriseCA": "Enterprise CA", "NTAuthStore": "NTAuth store",
    "AZVM": "Azure VM", "AZVMScaleSet": "Azure VM scale set",
}
ENTRA = {"AZUser", "AZGroup", "AZApp", "AZServicePrincipal", "AZRole", "AZTenant", "AZDevice"}


def kind_name(kind: str, count: int = 1) -> str:
    text = KIND_NAMES.get(kind)
    if text is None:
        text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", kind.removeprefix("AZ")).lower()
        if kind.startswith("AZ"):
            text = ("Entra " if kind in ENTRA else "Azure ") + text
        elif count == 1:
            text = text.capitalize()
    if count == 1:
        return text
    return text[:-1] + "ies" if text.endswith(("ry", "cy")) else text + "s"
