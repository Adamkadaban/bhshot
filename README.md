<div align="center">

<img src="docs/images/logo.svg" width="96" alt="">

# bhshot

Render BloodHound CE graphs as figures for reports.

[Install](#install) · [Gallery](docs/gallery.md) · [Guide](docs/guide.md) · [Themes](docs/themes.md) · [Agents](#agents)

<img src="docs/images/tree.png" width="720" alt="Exchange Admins controls 143 users, 12 groups, 38 computers and Backup Operators">

</div>

- Labels do not overlap, and text stays at a consistent size across figures.
- Objects of the same type with identical relationships fold into one counted node (195 objects above).
- Custom TOML themes for colours and fonts.
- Exports PNG, PDF, and SVG with embedded alt text.

## Install

```sh
uv tool install bhshot
```

Or, inside a virtual environment:

```sh
uv pip install bhshot
```

## Usage

Export a query result from BloodHound (`Export > JSON`), then run:

```sh
bhshot file bh-graph.json
```

Or [connect to BloodHound](docs/guide.md#connect-to-bloodhound) directly:

```sh
bhshot path svc_backup "domain admins"
bhshot query kerberoastable
bhshot query controls "exchange admins"
```

Example layouts:

<div align="center">
<img src="docs/images/fan-in.png" width="49%" alt="Principals with DCSync or WriteDacl on corp.example">
<img src="docs/images/highlight.png" width="42%" alt="Multiple paths to Domain Admins with one highlighted">
<img src="docs/images/path.png" width="80%" alt="Path from svc_backup to Domain Admins">
</div>

See the [gallery](docs/gallery.md) for more examples and the [guide](docs/guide.md#filtering-and-folding)
for filtering and folding options.

## Agents

bhshot includes an agent skill. Print it with:

```sh
bhshot skill
```

## Credits

Inspired by [AD Miner](https://github.com/AD-Security/AD_Miner). Icons from
[Font Awesome Free](https://fontawesome.com/license/free) (CC BY 4.0). Bundled font: IBM Plex Sans
([OFL](src/bhshot/fonts/OFL.txt)). Some queries are adapted from the
[BloodHound Query Library](https://github.com/SpecterOps/BloodHoundQueryLibrary) (MIT). See
[third-party notices](THIRD_PARTY_NOTICES.md).

Not affiliated with SpecterOps.

## License

[MIT](LICENSE)
