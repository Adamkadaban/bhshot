# Guide

## Connect to BloodHound

Create an API token in BloodHound under `My Profile > API Key Management`, then set environment variables:

```sh
export BHSHOT_URL=http://localhost:8080
export BHSHOT_TOKEN_ID=...
export BHSHOT_TOKEN_KEY=...
```

Or configure `~/.config/bhshot/config.toml`:

```toml
url = "https://bloodhound.corp.example"
token_id = "..."
token_key = "..."
theme = "acme"      # optional
insecure = true     # optional, allow self-signed certificates
```

Pass `--username` to authenticate with a password instead.

## Queries and input

```sh
bhshot path FROM TO                   # shortest path between two objects
bhshot query                          # list queries
bhshot query kerberoastable
bhshot query controls svc_backup      # outbound permissions from svc_backup
bhshot query "My saved query"         # query saved in BloodHound
bhshot cypher "MATCH p=... RETURN p"  # any query, or a .cypher file
bhshot file bh-graph.json             # exported JSON (no server required)
```

If a name is ambiguous, bhshot lists the matching objects.

## Custom queries

Write queries in a TOML file:

```toml
[query.helpdesk-admin]
about = "Computers Helpdesk can administer"
cypher = """
MATCH p=(s:Group)-[:AdminTo]->(:Computer)
WHERE s.name STARTS WITH 'HELPDESK@'
RETURN p LIMIT 1000"""

[query.paths-from]
about = "Shortest paths from NAME to Tier Zero"
name_is = "start"
cypher = """
MATCH p=shortestPath((s:Base)-[:{abuse}*1..]->(t:Tag_Tier_Zero))
WHERE s.objectid = '{name}' AND s<>t
RETURN p LIMIT 1000"""
```

Import the file, then run its queries by name:

```sh
bhshot query --import team.toml
bhshot query helpdesk-admin
bhshot query paths-from svc_backup
```

- `{name}` is the object ID of the object given on the command line. `name_is` marks it as the
  `start` or `target`.
- `{abuse}` and `{abuse_az}` expand to BloodHound's pathfinding edges for Active Directory and Azure.
- Queries must return paths or nodes, not values.

Imported files are copied to `~/.config/bhshot/queries`. Edit or delete them there. A custom query
replaces a built-in one with the same name.

`--import` also accepts the JSON that BloodHound exports. To add all of SpecterOps'
[BloodHound Query Library](https://queries.specterops.io):

```sh
curl -LO https://github.com/SpecterOps/BloodHoundQueryLibrary/releases/latest/download/Queries.json
bhshot query --import Queries.json
bhshot query "All Domain Admins"
```

## Filtering and folding

Objects of the same type with identical relationships are folded into a single counted node.

| Option | Description |
| --- | --- |
| `--from NAME`, `--to NAME` | Keep only paths from/to `NAME` (supports `*` wildcards). |
| `--hide Contains` | Exclude a relationship type. |
| `--highlight FROM TO` | Highlight the shortest path and dim other nodes/edges. |
| `--names` | List all member names on folded nodes. |
| `--members FILE.csv` | Write all objects (including folded members) to a CSV file. |
| `--fold N` | Minimum group size to fold (default: `4`). |
| `--expand` | Disable folding. |
| `--keep NAME` | Exclude `NAME` from folding. |
| `--drop NAME` | Remove `NAME`, and any objects left with no edges. |
| `--rename OLD=NEW` | Change an object's label. |
| `--redact NAME` | Redact matching names from the image, alt text, and metadata. |

Self-loops are omitted with a warning. bhshot also warns when a query hits its `LIMIT`, since the
figure is then missing objects.

## Editing a graph

Save the graph, edit the JSON, and render it again:

```sh
bhshot query dcsync --save dcsync.json
bhshot file dcsync.json
```

The file has one object or edge per line. Change `label` to rename an object, and `kind` to change
its type and icon. `--save` writes the unfiltered graph and cannot be combined with `--redact`.

## Colours and symbols

- **Blue**: Start nodes (`--from`, or objects marked Owned).
- **Red**: Target nodes (`--to`, or terminal Tier Zero objects).
- **Gem badge**: Tier Zero object.
- **Grey edges**: Structural relationships (e.g. `MemberOf`, `Contains`).
- **Dark edges**: Abusable permissions or access.

## Output formats

`-o` infers the format from the file extension (`.png`, `.pdf`, `.svg`) and can be passed multiple
times. PDF keeps text searchable and works best with LaTeX or Typst.

Labels render at 9pt unless scaled down to fit `--width` (default `6.5in`). bhshot warns if text
drops below 6pt.

## Scripts

`--json` prints figure metadata to stdout. Exit codes: `0` success, `1` error, `3` no matching
results.
