---
name: bhshot
description: Render Active Directory and Entra graphs from BloodHound CE as PNG, PDF, or SVG figures using bhshot. Use when exporting, drawing, or cleaning up BloodHound attack paths, DCSync, delegation, Kerberoasting, ADCS, local admin, or object control graphs for reports or slides.
---

# bhshot

Exports BloodHound CE graphs to PNG, PDF, or SVG. Install if missing:
`uv tool install git+https://github.com/Adamkadaban/bhshot`.

## 1. Select input

| Input | Command |
| --- | --- |
| Exported BloodHound JSON | `bhshot file graph.json` |
| Shortest path between two objects | `bhshot path FROM TO` |
| Built-in or imported query | `bhshot query NAME` (`bhshot query --json` lists options) |
| Outbound or inbound object control | `bhshot query controls OBJECT`, `bhshot query controlled-by OBJECT` |
| Custom Cypher | `bhshot cypher "MATCH p=... RETURN p"`, or a `.cypher` file |

All commands except `file` require a BloodHound server configured via `BHSHOT_URL`,
`BHSHOT_TOKEN_ID`, and `BHSHOT_TOKEN_KEY` or `~/.config/bhshot/config.toml`. If missing, ask the
user to configure them; never ask for tokens in chat or pass them inline.

Object names are case-insensitive and accept `*` wildcards in filters.

Cypher must return paths or nodes (`RETURN p`), not scalar properties or counts. End it with
`LIMIT 1000`. To save a query for reuse, put it in a TOML file and run
`bhshot query --import FILE.toml`:

```toml
[query.helpdesk-admin]
about = "Computers Helpdesk can administer"
cypher = "MATCH p=(s:Group)-[:AdminTo]->(:Computer) WHERE s.name STARTS WITH 'HELPDESK@' RETURN p LIMIT 1000"
```

## 2. Render

```sh
bhshot path svc_backup "domain admins@corp.local" --json -o figures/backup-to-da.png
```

Always pass `--json` and `-o` (repeatable; creates parent directories). Use `.pdf` for LaTeX/Typst
and `.png` for Word, Google Docs, or Markdown. Pass `--theme NAME` if a custom theme exists
(`bhshot themes` lists available themes).

JSON output fields: `files`, `size_in`, `smallest_text_pt`, `objects`, `drawn`, `folded`, `start`,
`target`, `dropped`, `renamed`, `alt_text`, `warnings`.

| Exit code | Meaning |
| --- | --- |
| 0 | Success. Check `warnings`. |
| 1 | Error on stderr. If a name is ambiguous, retry with one of the listed full names. |
| 3 | No matching results. Report this; do not fabricate a figure. |

## 3. Inspect output

Inspect the generated image:

- **Text too small** (`warnings`): narrow the graph with `--from`/`--to`, `--hide Contains`, or a
  more specific query. Do not set `--width` wider than the document text column.
- **Cluttered layout:** filter with `--from` and `--to`, or use `--highlight FROM TO` to dim
  surrounding paths.
- **Wrong start/target colours:** set `--from` and `--to` explicitly (otherwise `Owned` objects
  default to blue and terminal Tier Zero objects to red).
- **Folded nodes** (e.g. "143 users") group objects of the same type with identical edges. Keep
  folding enabled; if every object must be listed, use `--members appendix.csv` or `--names` (up to
  ~150 objects) rather than `--expand`. Use `--keep NAME` to show one object separately.
- **Query limit reached** (`warnings`): objects are missing and counts are too low. Raise `LIMIT` or
  narrow the query before using the figure.

## 4. Edit nodes

Prefer flags: `--drop NAME`, `--rename OLD=NEW`, `--keep NAME`. For other changes, edit the graph:

```sh
bhshot query dcsync --save dcsync.json --json -o dcsync.png
bhshot file dcsync.json --json -o dcsync.png
```

The file has one object or edge per line:

```json
"6": {"label": "SVC_SQL@CORP.LOCAL", "kind": "User", "isTierZero": false, "isOwnedObject": false, "properties": {...}}
{"source": "6", "kind": "AdminTo", "target": "9"}
```

- `label` sets the displayed name, `kind` the type and icon.
- Edges refer to objects by key. Deleting an object means deleting its edges too.
- Do not add or change edges, `kind`, or `isTierZero` unless the user asks or other evidence supports
  it. List every manual edit in your reply, since the figure does not show them.
- `--save` writes the unfiltered graph with real names. It cannot be combined with `--redact`.

## 5. Report integration

- Use `alt_text` for image alt text (note: truncated after 12 relationships).
- Use exact relationship names from the figure in captions.
- Graphs show permissions present at collection time, not confirmed exploitation.
- For external distribution, pass `--redact NAME` for sensitive names. Redaction applies to the
  image, alt text, metadata, and default filename, but not custom `-o` filenames.
