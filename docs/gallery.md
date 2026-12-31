# Gallery

All figures below are generated from synthetic graphs in [examples/](../examples).

## Tree

Outbound control from one group (195 objects, folded).

<img src="images/tree.png" width="560" alt="Exchange Admins controls 143 users, 12 groups, 38 computers and Backup Operators">

```sh
bhshot file examples/object-control.json
```

## Tree with names

Same graph with all member names listed.

<img src="images/names.png" width="720" alt="Tree listing all 143 users, 12 groups and 38 computers">

```sh
bhshot file examples/object-control.json --names
```

## Fan-in

Principals with `DCSync` or `WriteDacl` on a domain.

<img src="images/fan-in.png" width="560" alt="Legacy Controllers, svc_adsync, Domain Controllers and Exchange Admins leading to corp.example">

```sh
bhshot file examples/dcsync.json
```

## Path

Single path from start to target.

<img src="images/path.png" width="620" alt="Path from svc_backup to Domain Admins through FS01 and t.okafor-adm">

```sh
bhshot file examples/attack-path.json --from svc_backup
```

## Multiple paths

All paths reaching a target.

<img src="images/paths.png" width="560" alt="Paths from j.kowalski, k.larsen and six other users to Domain Admins">

```sh
bhshot file examples/domain-admins.json
```

## Highlighted path

One path highlighted, remaining paths dimmed.

<img src="images/highlight.png" width="560" alt="Multiple paths to Domain Admins with the path from j.kowalski highlighted">

```sh
bhshot file examples/domain-admins.json --highlight j.kowalski "domain admins"
```

## Cross-domain

Domain names are shown when a graph spans multiple domains.

<img src="images/cross-domain.png" width="720" alt="Path from b.chan in north.example to APP01 in corp.example">

```sh
bhshot file examples/cross-forest.json
```

## Themes

`bloodhound`, `mono`, and `dark` (see [Themes](themes.md) for custom themes).

<img src="images/theme-bloodhound.png" width="420" alt="Fan-in figure in BloodHound colours">
<img src="images/theme-mono.png" width="420" alt="Fan-in figure in greyscale">
<img src="images/theme-dark.png" width="420" alt="Fan-in figure on a dark background">

```sh
bhshot file examples/dcsync.json --theme dark
```
