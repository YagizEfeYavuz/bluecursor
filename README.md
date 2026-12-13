# BlueCursor

[Türkçe](README.tr.md)

Computer use for AI agents on Linux Wayland. An agent (Claude, Codex, Antigravity, ...) sees your screen and works with a **second, visible cursor** inside a **neon frame**, while your own keyboard and mouse are locked. Press **Esc** to take control back at any moment.

## Features

- **Input lock with a way out.** Keyboard, mouse and touchpad are held while the agent acts. Esc releases them; so do 30 seconds of idleness, a 5 minute hard limit, or the lock process dying.
- **Per-app permission.** The first time an agent touches an app, you are asked on screen.
- **Precise targets.** Accessibility widgets, OCR text, or screenshot pixel coordinates, plus zoom and batched steps.
- **Visible by design.** Its own cursor and frame, coloured per agent.
- **MCP server and CLI.** `bluecursor-mcp` speaks MCP over stdio; `bluecursor` does the same from a shell.
- **English and Turkish** messages, following your locale (`BLUECURSOR_LANG=en|tr` to override).

## Support

| Desktop | State |
|---|---|
| Hyprland | Developed and tested here (one monitor, no scaling) |
| KDE Plasma 6 | Supported in code, not re-tested since the input lock was added |

Multiple monitors and display scaling are not handled yet.

## Install

Install the system packages first. Arch package names; adjust for your distribution. Tested with Python 3.14.

```bash
sudo pacman -S python python-gobject python-cairo python-evdev python-pillow gtk3 gtk-layer-shell tesseract tesseract-data-eng grim wl-clipboard libei libxkbcommon wayland at-spi2-core
```

On KDE also install `spectacle`; for Turkish OCR add `tesseract-data-tur`.

```bash
npm install -g bluecursor
bluecursor-setup            # builds the two input helpers
```

`bluecursor-setup` needs a C compiler and `make` (`base-devel` on Arch). If your global npm folder belongs to root, run both with `sudo`.

Or from source:

```bash
git clone https://github.com/YagizEfeYavuz/bluecursor.git
cd bluecursor
make
mkdir -p ~/.local/bin
ln -s "$PWD"/bin/bluecursor "$PWD"/bin/bluecursor-daemon "$PWD"/bin/bluecursor-mcp "$PWD"/bin/bluecursor-setup ~/.local/bin/
```

### Input lock permission

The lock reads `/dev/input/event*`, which needs the `input` group (log out and in afterwards):

```bash
sudo usermod -aG input "$USER"
```

Be aware that this group lets **any** program you run read your keystrokes. Without it BlueCursor still works, but your input is not locked (`input_locked: false`).

## Connect your agent

Claude Code:

```bash
claude mcp add -s user bluecursor -- "$(command -v bluecursor-mcp)" --profile claude
```

Codex:

```bash
codex mcp add bluecursor -- "$(command -v bluecursor-mcp)" --profile codex
```

Then install the skill that teaches the agent how to use it:

```bash
mkdir -p ~/.claude/skills && cp -r "$(npm root -g)/bluecursor/skills/bluecursor" ~/.claude/skills/
```

From a source checkout the folder is `skills/bluecursor`. For Codex and other agents, copy it into their skills folder (for example `~/.agents/skills/`).

## Command line

> `bluecursor start` locks your keyboard and mouse. Esc unlocks.

```bash
bluecursor start                    # frame, AI cursor, lock
bluecursor screenshot /tmp/scr.png
bluecursor click 680 380
bluecursor right-click 680 380
bluecursor double-click 680 380
bluecursor drag 200 200 500 400
bluecursor scroll 680 380 --down 3
bluecursor type "Hello world!"
bluecursor key "ctrl+l"
bluecursor stop                     # hide and unlock
```

`bluecursor --help` lists the rest.

## Your own panel positions (KDE, optional)

Plasma does not report where panel buttons and desktop icons are. To let agents know, list them in `~/.config/bluecursor/panels.json`, then run `bluecursor memorize`:

```json
[{"kind": "panel", "app": "plasmashell", "target": "clock", "label": "Clock", "x": 918, "y": 748}]
```

## Development

```bash
python3 -m unittest discover -s tests
```

The tests need a running Wayland session. They replace the input devices with fakes, so they never lock your keyboard.

## Releases

Bump the version in `package.json` and `bluecursor/__init__.py`, then push a `vX.Y.Z` tag: GitHub Actions tests it and publishes to npm.

Windows and macOS are not supported yet.

## License

[MIT](LICENSE). The cursor theme in `assets/bibata-blue/` is a recolour of [Bibata](https://github.com/ful1e5/Bibata_Cursor) and stays under [GPL-3.0](assets/bibata-blue/LICENSE).
