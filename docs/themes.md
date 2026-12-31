# Themes

Built-in themes (`--theme`):

- `report` (default)
- `bloodhound`: BloodHound CE node colours
- `mono`: greyscale for black-and-white printing
- `dark`: dark background

## Custom themes

```sh
bhshot themes --new acme
```

This writes a template file and prints its path. Unset values inherit from `report`, so keep only
the settings you want to override:

```toml
[colors]
start = "#00558c"
target = "#c8102e"

[text]
font = "Arial"
```

Select it with `--theme acme`, or set `theme = "acme"` in `~/.config/bhshot/config.toml`.

`font` accepts an installed font family name or a `.ttf`/`.otf` path (resolved relative to the
theme file). Pass `--theme path/to/acme.toml` to load a theme file directly.
