# BlueCursor

[Türkçe](README.tr.md)

Computer use for AI agents on Linux Wayland. An agent (Claude, Codex, Antigravity, ...) sees your screen and works with a **second, visible cursor** inside a **neon frame**, while you keep your own keyboard and mouse. Press **Esc** to stop it at any moment.

## Features

- **Esc stops it.** You keep your keyboard and mouse; pressing Esc ends what the agent is doing and refuses it for 30 seconds.
- **Optional input lock.** With `BLUECURSOR_LOCK=1`, keyboard, mouse and touchpad are held while the agent acts. Esc releases them; so do 30 seconds of idleness, a 5 minute hard limit, or the lock process dying.
- **Optional per-app permission.** With `BLUECURSOR_ASK=1`, you are asked on screen the first time an agent touches an app.
- **Precise targets.** Accessibility widgets, OCR text, or screenshot pixel coordinates, plus zoom and batched steps.
- **Actions report back.** A click or keystroke waits for the screen to settle and says what changed, with an image of just that part; batched steps can state what they expect and stop if it does not happen.
- **Visible by design.** Its own cursor and frame, coloured per agent.
- **MCP server and CLI.** `bluecursor-mcp` speaks MCP over stdio; `bluecursor` does the same from a shell.
- **English and Turkish** messages, following your locale (`BLUECURSOR_LANG=en|tr` to override).

## Support

| Desktop | State |
|---|---|
| Hyprland | Developed and tested here (one monitor, no scaling) |
| KDE Plasma 6 | Supported in code, not re-tested since the input lock was added; change reports, `expect` and the 1.1.0 defaults were tried on Hyprland only |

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

### Permission for Esc

To hear Esc, BlueCursor reads `/dev/input/event*`, which needs the `input` group (log out and in afterwards):

```bash
sudo usermod -aG input "$USER"
```

Be aware that this group lets **any** program you run read your keystrokes. Without it BlueCursor still works, but **Esc cannot stop it** and the screen says so.

### Safety defaults

The AI cursor and border stay on screen until the agent calls `bluecursor_stop`, you press Esc, or two minutes pass without a command.

Since 1.1.0 an agent can click and type in any app without asking, and your input is not locked. To get either back, set the variable for the background daemon and restart it:

```bash
BLUECURSOR_LOCK=1 BLUECURSOR_ASK=1 bluecursor daemon restart
```

The daemon takes these from whatever starts it, so put them in your session environment to keep them.

### Upgrading

The background daemon keeps running across upgrades. Restart it, and your agent session: `bluecursor daemon restart`.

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

## Voice commands

Hold a key, say what to do once the screen says it is listening, release (or tap the key, speak, and tap again). `agy` writes down what it hears, the text is shown at the top of the screen for two seconds (Esc cancels), then a headless [Claude Code](https://claude.com/claude-code) or Antigravity CLI run is told to start BlueCursor and do it. Hyprland only so far.

You need `agy` (signed in) and `pw-record`, plus `claude` if Claude should do the work. No model is downloaded. **Your recording is sent to Google** through `agy` to be transcribed, whichever agent does the work; the local file is deleted afterwards. Transcribing took about 10 seconds when tried.

Claude gets the command by default. `bluecursor voice start --agent agy` (or `BLUECURSOR_VOICE_AGENT=agy`) sends it to Antigravity, so two keys can reach two agents.

Bind the key yourself, for example in a Lua config:

```lua
hl.bind("SUPER + Y", hl.dsp.exec_cmd("bluecursor voice start"))
hl.bind("SUPER + Y", hl.dsp.exec_cmd("bluecursor voice stop"), { release = true })
```

or in `hyprland.conf`:

```
bind  = SUPER, Y, exec, bluecursor voice start
bindr = SUPER, Y, exec, bluecursor voice stop
```

Claude started this way has BlueCursor's tools and no shell or file tools. `agy` runs in its own sandbox, where only the `bluecursor` command is allowed out, for that run. Neither limit covers what they do with the mouse and keyboard: they can open a terminal and type, without asking. A command soon after the last one (10 minutes) continues the same conversation.

## Command line

> Esc ends a session started with `bluecursor start`.

```bash
bluecursor start                    # frame, AI cursor, Esc watch
bluecursor screenshot /tmp/scr.png
bluecursor click 680 380
bluecursor right-click 680 380
bluecursor double-click 680 380
bluecursor drag 200 200 500 400
bluecursor scroll 680 380 --down 3
bluecursor type "Hello world!"
bluecursor key "ctrl+l"
bluecursor stop                     # hide and end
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
