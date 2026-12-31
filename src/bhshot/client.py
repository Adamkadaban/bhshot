from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .graph import Graph
from .queries import without_comments


class ApiError(RuntimeError):
    pass


class NoResults(ApiError):
    pass


def quote(text: str) -> str:
    return text.replace("\\", "\\\\").replace("'", "\\'")


class Client:
    def __init__(self, url: str, token_id: str = "", token_key: str = "", username: str = "",
                 password: str = "", insecure: bool = False, timeout: float = 120):
        self.url = url.rstrip("/")
        self.token_id, self.token_key = token_id, token_key
        self.timeout, self.session = timeout, ""
        self.tls = ssl._create_unverified_context() if insecure else None
        if not (token_id and token_key):
            reply = self._request("POST", "/api/v2/login", {
                "login_method": "secret", "username": username, "secret": password})
            self.session = reply["data"]["session_token"]

    def cypher(self, query: str) -> Graph:
        reply = self._request("POST", "/api/v2/graphs/cypher",
                              {"query": query, "include_properties": True})
        graph = Graph.from_json(reply)
        if not graph.nodes:
            literals = reply["data"].get("literals")
            raise NoResults("the query returned values, not nodes. End it with RETURN p or RETURN n"
                            if literals else "the query matched nothing")
        graph.limit = self._limit_hit(query, graph)
        return graph

    def _limit_hit(self, query: str, graph: Graph) -> int:
        """Return the query's LIMIT if more results exist, 0 if not, -1 if unknown."""
        query = without_comments(query).rstrip().rstrip(";")
        m = re.search(r"(?:\bSKIP\s+(\d+)\s+)?\bLIMIT\s+(\d+)\s*$", query, re.I)
        if not m:
            return 0
        limit = int(m[2])
        # shortestPath gives one row per pair of ends, so a small graph cannot have reached it.
        # Those are also the queries that are slow to ask twice.
        single = re.match(r"\s*MATCH\s+(\w+)\s*=\s*shortestPath\s*\(", query, re.I)
        single = single and len(re.findall(r"\bMATCH\b", query, re.I)) == 1 and re.search(
            rf"\bRETURN\s+{single[1]}\s+LIMIT\b", query, re.I)
        if single and len(graph.nodes) ** 2 < limit:
            return 0
        try:
            more = self._request("POST", "/api/v2/graphs/cypher", {
                "query": f"{query[:m.start()].rstrip()} SKIP {int(m[1] or 0) + limit} LIMIT 1",
                "include_properties": False})
        except NoResults:
            return 0
        except ApiError:
            return -1
        return limit if more["data"].get("nodes") else 0

    def path(self, start: str, end: str) -> tuple[Graph, str, str]:
        a, b = self.resolve(start), self.resolve(end)
        query = urllib.parse.urlencode({"start_node": a["objectid"], "end_node": b["objectid"]})
        try:
            graph = Graph.from_json(self._request("GET", f"/api/v2/graphs/shortest-path?{query}"))
        except NoResults:
            graph = Graph({}, [])
        if not graph.nodes:
            raise NoResults(f"no path from {start} to {end}")
        self._add_properties(graph)
        return graph, a["objectid"], b["objectid"]

    def _add_properties(self, graph: Graph) -> None:
        """Fetch full node properties (including original casing) omitted by shortest-path."""
        ids = [str(n.props["objectid"]) for n in graph.nodes.values()]
        listed = ", ".join(f"'{quote(i)}'" for i in ids)
        try:
            known = self.cypher(f"MATCH (n) WHERE n.objectid IN [{listed}] RETURN n")
        except ApiError:
            return
        full = {n.props.get("objectid"): n.props for n in known.nodes.values()}
        for n in graph.nodes.values():
            n.props |= full.get(n.props["objectid"], {})

    def resolve(self, name: str) -> dict:
        query = urllib.parse.urlencode({"q": name, "limit": 25})
        found = self._request("GET", f"/api/v2/search?{query}").get("data") or []
        wanted = name.lower()
        exact = [n for n in found if wanted in (n["name"].lower(), n["objectid"].lower())]
        exact = exact or [n for n in found if n["name"].lower().split("@")[0] == wanted
                          or (n["type"] == "Computer"
                              and n["name"].lower().split(".")[0] == wanted)]
        candidates = exact or found
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            raise ApiError(f"BloodHound knows nothing called {name!r}" + self._similar(name))
        listed = ", ".join(f"{n['name']} ({n['type']})" for n in candidates[:6])
        raise ApiError(f"{name!r} could be any of: {listed}. Use the full name or object ID")

    def _similar(self, name: str) -> str:
        """Suggest matches ignoring the domain suffix."""
        short = re.split(r"[@.]", name)[0]
        if len(short) < 3 or short == name:
            return ""
        query = urllib.parse.urlencode({"q": short, "limit": 4})
        near = self._request("GET", f"/api/v2/search?{query}").get("data") or []
        return ". Did you mean " + ", ".join(n["name"] for n in near) + "?" if near else ""

    def saved_queries(self) -> dict[str, str]:
        reply = self._request("GET", "/api/v2/saved-queries")
        return {q["name"]: q["query"] for q in reply.get("data") or []}

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else b""
        headers = {"Content-Type": "application/json", "User-Agent": "bhshot"}
        if self.session:
            headers["Authorization"] = f"Bearer {self.session}"
        elif self.token_id:
            headers |= self._sign(method, path, data)
        request = urllib.request.Request(self.url + path, data or None, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=self.tls) as reply:
                return json.loads(reply.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise self._explain(e, path) from None
        except urllib.error.URLError as e:
            hint = ""
            if isinstance(e.reason, ssl.SSLCertVerificationError):
                hint = " (pass --insecure to accept a self-signed certificate)"
            raise ApiError(f"cannot reach {self.url}: {e.reason}{hint}") from None
        except (OSError, json.JSONDecodeError) as e:
            raise ApiError(f"{self.url} did not answer like BloodHound: {e}") from None

    def _sign(self, method: str, path: str, body: bytes) -> dict[str, str]:
        now = datetime.now(timezone.utc).astimezone().isoformat("T")
        digest = hmac.new(self.token_key.encode(), (method + path).encode(), hashlib.sha256)
        digest = hmac.new(digest.digest(), now[:13].encode(), hashlib.sha256)
        digest = hmac.new(digest.digest(), body, hashlib.sha256)
        return {
            "Authorization": f"bhesignature {self.token_id}",
            "RequestDate": now,
            "Signature": base64.b64encode(digest.digest()).decode(),
        }

    def _explain(self, e: urllib.error.HTTPError, path: str) -> ApiError:
        try:
            message = json.loads(e.read())["errors"][0]["message"]
        except (ValueError, LookupError, TypeError):
            message = e.reason
        if e.code == 401:
            extra = "" if self.session or not self.token_id else (
                ". Check the token, and that this machine's clock is right")
            return ApiError(f"BloodHound refused the credentials: {message}{extra}")
        if e.code == 404 and "/graphs/" in path:
            return NoResults("the query matched nothing")
        return ApiError(f"BloodHound returned {e.code}: {message}")
