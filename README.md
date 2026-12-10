# StreamDock N4 → Bitwig Studio

Turn a **Mirabox / AJAZZ StreamDock N4** into a custom control surface for
**Bitwig Studio**. The bridge reads the deck over USB HID and maps its keys,
rotary encoders and touch strip to actions. By default it talks to Bitwig
through the **DrivenByMoss** extension over **OSC (UDP)** — no loopMIDI, no
controller script — and Moss pushes transport state back so the deck's LCD
keys light up. A classic **loopMIDI + Generic MIDI** path is still available
as a toggle for anyone who prefers it.

```
                       ┌──────────── OSC / UDP (default) ────────────┐
                       ▼                                             │
StreamDock N4 ─USB HID─▶ [Bridge App] ─▶ DrivenByMoss (Bitwig) ──────┘
      ▲                 PySide6 UI +      state feedback (/play, …)
      │                 mapping editor
   LCD keys show
   labels + feedback

  (optional) ─MIDI─▶ loopMIDI "SD→Bitwig" ─▶ Generic MIDI (Bitwig)
```

## Features

- **DrivenByMoss OSC link (default)** — the deck speaks the Moss OSC protocol
  directly over UDP. **Moss-only mode** (on by default) bypasses loopMIDI
  entirely; toggle it off for the classic MIDI path anytime.
- **Pages** — switch the whole deck layout (LCD keys, touch keys, encoders,
  swipes) between **nine pages**: Transport, Track, Device, Clips, Editing,
  Navigation, Mixer, Project and Custom. The **Deck ◀ / Deck ▶** keys (top
  row, right) switch pages on every layout; the app also has page tabs.
- **Custom page with Moss actions** — the 20 DrivenByMoss assignable actions
  (`/action/{1-20}`) spread over four subpages of six keys; **Bank ▲/▼**
  cycles the subpages on the deck (the numbered boxes in the app do the
  same). Each key's label is the action name you picked in Moss — read
  straight from Bitwig's settings file, since Moss never publishes them
  over OSC.
- **10 LCD keys** (2×5) + **4 touch-strip soft keys** → OSC commands (or MIDI
  notes/CC), with custom labels + colours.
- **4 rotary encoders** → OSC values (or MIDI CC), each with **coarse / medium
  / fine** refinement (press the knob to cycle).
- **Touch strip** soft keys + swipe gestures → actions (or page navigation).
- **Bitwig look** — black key faces with orange labels and rounded corners;
  a "lit" key (transport, mute / solo / arm / mon, device on/off) wears an
  orange rim. DAW transport glyphs: green ▶ play, white ■ stop, red ● record.
- **App window mirrors the N4** — dark chassis with the real key layout,
  live faces and drawn knob rings; the mapping editor lives in a side
  drawer and numbered subpage boxes sit under the deck view.
- **In-app mapping UI** — click a control, set its OSC address / MIDI message /
  label / colour; changes render to the deck live.
- **Bidirectional feedback** — Moss's OSC state (`/play`, `/record`,
  `/repeat`, `/overdub`, `/click`) lights up the transport keys; the optional
  Bitwig controller script does the same for the MIDI path.
- Runs with or without the physical deck (**mock mode** for testing).

## Prerequisites

- **Windows** (the loopMIDI path is Windows-only; the Moss OSC path is not).
- **Python 3.10+** (tested on 3.14).
- **Bitwig Studio** + the **DrivenByMoss** extension (for the default OSC path).
- **StreamDock N4** (with the Mirabox vendor app *closed* while the bridge runs).
- *(Optional, MIDI path only)* **loopMIDI** —
  <https://www.tobias-erichsen.de/software/loopmidi.html>
- The **Mirabox StreamDock Device SDK** (MIT, © MiraboxSpace) is *not*
  committed: `run.bat` clones it into `vendor/` on first run, and
  `build_exe.bat` bundles it into the exe.

## Quick start

```
run.bat
```

The first run creates a virtual environment, installs dependencies and
launches the app; later runs start immediately.

Or manually:

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python main.py
```

Use `python main.py --mock` to run without the physical deck.

### Standalone exe

`build_exe.bat` freezes the app into a single double-clickable executable with
PyInstaller — no Python needed on the target machine:

```
build_exe.bat
```

Result: `dist\StreamDockBitwigBridge.exe`. The vendored StreamDock SDK
(including `transport.dll` and the MSVC runtimes) is bundled inside it.

- The app reads/writes `config/config.json` **next to the executable** — put
  the exe in a folder with your `config/` folder to reuse existing mappings.
- `StreamDockBitwigBridge.exe --check` writes a diagnostics log
  (`bridge_check.log`) next to the exe: SDK / DLL / dependency status, the
  detected MIDI ports and whether the deck is found.
- `StreamDockBitwigBridge.exe --mock` runs without hardware.

### Pre-built executable

Don't want to build? Grab `StreamDockBitwigBridge.exe` from the
[Releases](https://github.com/13thHR/streamdock-bitwig/releases) page — the
StreamDock SDK (including `transport.dll` and the MSVC runtimes) is bundled
inside, so it runs on a plain Windows machine with nothing installed. Put it
in a folder of its own; it creates `config\` next to the exe on first save.
The `--mock` / `--check` flags behave the same as for a self-built exe.

## Setup

### Path A — DrivenByMoss OSC (recommended, default)

1. In Bitwig install/enable the **DrivenByMoss** extension, then
   Settings → Controllers → **Add** → **Open Sound Control** → **Add**.
2. The app's defaults already match a stock Moss controller, so out of the
   box it works. If you changed either side, make them agree in the app's
   mapping panel → **DrivenByMoss OSC endpoint** group:
   - **Moss host** = `127.0.0.1` (same machine as Bitwig).
   - **Moss receive port** = Moss's **"Port to receive on"** (default `8000`).
     This is where the app *sends* your deck's commands.
   - **App feedback port** = Moss's **"Port to send to"** (default `9000`);
     set Moss's "Host to send to / Port to send to" to `127.0.0.1` / this port
     so Moss can push state back. Changing Moss's send ports needs a Bitwig
     restart.
   - **Value max** = Moss's **Value resolution** (default *Low (128)*).
3. The top-bar **Moss only** toggle should be checked (it is by default). The
   deck now sends OSC commands and lights up from Moss — no loopMIDI needed.

> The starter pages are pre-mapped to Moss addresses (see the table under
> [DrivenByMoss](#drivenby-osc-link)). Keys whose label has no known Moss
> command keep an empty address — type one in the mapping panel to assign it.

### Path B — loopMIDI + Generic MIDI (classic)

Uncheck **Moss only** (the button reads **MIDI + Moss**) to reveal the MIDI
port pickers, then:

1. **Create the loopMIDI ports** — open loopMIDI and create two ports:
   `SD→Bitwig` (bridge sends control) and `Bitwig→SD` (Bitwig sends feedback).
   Keep loopMIDI running.
2. **Point the app at the ports** — top bar: **MIDI out** = `SD→Bitwig`,
   **MIDI in** = `Bitwig→SD`, then **Save**.
3. **Bitwig control** — Settings → Controllers → **Add** → **Generic → MIDI
   Keyboard**, set its **MIDI input** to `SD→Bitwig`. Right-click a Bitwig
   parameter → **Map to Controller or Key** → press a deck key / turn a knob.
4. **Bitwig feedback (optional)** — copy the `bitwig/StreamDock` folder into
   `%USERPROFILE%\Documents\Bitwig Studio\Controller Scripts\`, restart
   Bitwig, add the **StreamDock → N4 Bridge Feedback** controller with its
   **MIDI output** = `Bitwig→SD`. Transport play/stop/record and mixer state
   then update on the deck.

> The feedback script is written defensively: if a Bitwig API call is missing
> in your version, transport feedback still works and the mixer part is
> skipped.

## Encoder refinement (coarse / medium / fine)

Each rotary knob has three sensitivity levels so you can sweep fast or make
tiny adjustments:

- **Press** a knob to cycle **Coarse → Medium → Fine → Coarse**.
- **Coarse** moves the assigned CC by a big step (default **16** per detent).
- **Medium** is the default (**4**).
- **Fine** is precise (**1**).

The active level and current value show on the knob in the app. Step sizes are
editable per knob in the mapping panel. When Bitwig sends a parameter value
back, the knob re-syncs automatically.

## Pages

The deck layout is split into **pages** — each page is a complete set of
mappings for the 10 LCD keys, 4 touch keys, 4 encoders and the swipe gesture.
Switching pages re-labels the LCD keys and changes what every control sends.

Nine pages ship by default. In **Moss-only** mode (default) every assigned
control sends its OSC address; the CC numbers apply when you switch to the
MIDI path.

| Page | Notable keys |
|------|--------------|
| **Transport** | Play, Stop, Record, Loop, Metronome + Undo / Redo / Tap Tempo |
| **Track** | Arm, Solo, Mute, Track ◀/▶ + Mon / Add Instr / Add Effect |
| **Device** | Device ◀/▶, Indicator, Page ◀/▶ + Devices Panel / Device Window / Device On/Off |
| **Clips** | Launch, Stop Clip, Stop All, Slot ◀/▶ + Quantize / Rec Clip / Overdub Clip |
| **Editing** | Auto Write, Auto Editor (types `a`), Note Editor, Undo / Redo, Quantize; knobs = arranger zoom / scroll |
| **Navigation** | Layout / Mixer / editor shortcuts; knobs = arranger zoom / scroll |
| **Mixer** | Arm, Solo, Mute, Track ◀/▶ + Mon |
| **Project** | Save, Project ◀/▶, Engine |
| **Custom** | six Moss actions per subpage; Bank ▲/▼ cycles 1-6 / 7-12 / 13-18 / 19-20 |

**Switching pages**

- **On the deck:** the **Deck ◀ / Deck ▶** keys on the top row (right) of
  every page — they double as the page indicator (their label shows the
  live page name).
- **In the app:** click a page tab above the deck view.
- The strip swipe cycles the knobs' control ranges (not pages).

Each key / encoder / swipe can be set to `page_prev` or `page_next` mode in
the mapping panel, so you can also put page navigation on any key. A swipe can
still be switched back to note / CC mode if you'd rather it send MIDI.

> Every slot is pre-mapped; change any key by giving it an OSC address (or a
> MIDI note/CC) in the mapping panel.

## DrivenByMoss (OSC link)

The app acts as a **bidirectional OSC client** of the
[DrivenByMoss](https://mossgrabers.de/Software/Bitwig/Bitwig.html) extension.
There is no special "Moss page" — every control on every page can speak OSC,
and **Moss-only mode** (the default, top-bar toggle) makes the deck use OSC
exclusively and skip loopMIDI entirely.

- **Out:** a key or encoder in mode `osc` sends its address on press / rotate.
  Addresses follow the manual's *Received messages* chapter.
- **Assignable actions:** Moss's 20 configurable actions (Moss Settings →
  Actions) fire as `/action/{1-20}` — the number is part of the address
  path; Moss's ActionModule parses it there and ignores any OSC argument.
  The Custom page shows six per subpage (Bank ▲/▼ cycles), and each key's
  label is the action name you configured in Moss: the bridge reads it from
  Bitwig's settings file (`%LOCALAPPDATA%\Bitwig Studio\prefs`), which Moss
  writes mid-session but never publishes over OSC.
- **In:** Moss sends state back on its **"Port to send to"** — the app's
  **App feedback port** (default 9000). `/play`, `/record`, `/repeat`,
  `/overdub` and `/click` light up the matching transport keys, so you don't
  need the sysex feedback script.
- **Toggle:** the top-bar **Moss only** button switches the whole deck between
  OSC and the classic MIDI mappings. Your MIDI mappings are kept (snapshotted
  in the config), so toggling back and forth never loses them.

### Pre-mapped starter controls (Moss-only)

| Control | OSC address | | Control | OSC address |
|---------|-------------|-|---------|-------------|
| Play | `/play` | | Track ◀ / ▶ | `/track/-` , `/track/+` |
| Stop | `/stop` | | Mute | `/track/selected/mute` |
| Record | `/record` | | Solo | `/track/selected/solo` |
| Overdub | `/overdub` | | Arm | `/track/selected/recarm` |
| Loop | `/repeat` | | Mon | `/track/selected/monitor` |
| Metronome | `/click` | | Track Vol | `/track/selected/volume` |
| Tap Tempo | `/tempo/tap` | | Pan | `/track/selected/pan` |
| Undo / Redo | `/undo` , `/redo` | | Send 1 / 2 | `/track/selected/send/{1,2}/volume` |
| Auto Write | `/autowrite` | | Device On/Off | `/device/bypass` |
| Arranger | `/layout/arrange` | | Knobs 1–4 | `/device/param/{1..4}/value` |

Every pre-mapped address above was verified live against Moss; anything you
map yourself is sent verbatim.

> **Note:** `/layout/arrange` only *looks* inert when Bitwig is already in the
> arrange view — pair it with **Mix view** (`/layout/mix`) to see both switch.
> `/overdub` toggles *arranger* overdub, which only has an audible effect when
> you are recording into the arrangement.

Encoder values are scaled to **Value max** — set it to Moss's **Value
resolution** (its bundled template uses 128) so the full range lines up.

### Keyboard shortcuts (keys mode)

Any button can also **type a keyboard combo** into Bitwig instead of sending
OSC or MIDI: set the button's **Mode** to `keys` and enter the combo in the
**Keyboard combo** field (e.g. `f`, `ctrl+shift+a`, `alt+comma`). The app
brings the Bitwig window to the front first, so the strokes always land in
Bitwig — if Bitwig isn't running the combo is dropped, never typed blind.

Bitwig 6 lets you bind *any* program function to a key combo: **Dashboard →
Settings → Shortcuts**, find the action, click **+**, press your combo. Then
point an N4 key at it. This is the zero-slot way to reach commands Moss
doesn't expose over OSC (e.g. the automation sub-editor).

Notes: combos are case-insensitive; modifiers may be written in any order
(`shift+ctrl+a` = `ctrl+shift+a`); named keys include `f1`–`f24`, `space`,
`enter`, `esc`, `tab`, arrows, `comma`, `period`, `plus`, …; with Bitwig
focused, CAPS LOCK makes the keyboard transmit notes instead of commands.

### Arranger zoom / scroll knobs (sim mode)

On the **Editing** and **Navigation** pages the four rotary knobs are switched
to **sim mode**: instead of sending OSC or MIDI, each one *simulates* a Bitwig
keyboard / mouse shortcut (the same `SendInput` path as keys mode, with Bitwig
auto-focused first). The pad above each knob shows its function and the
shortcut it fires:

| Knob | Simulates | Bitwig action |
|------|-----------|---------------|
| 1 | Ctrl + wheel | Zoom in/out on the timeline |
| 2 | Shift + wheel | Scroll vertically |
| 3 | Ctrl + Alt + wheel | Resize tracks (track height) |
| 4 | Alt + wheel | Scroll horizontally (left/right) |

A clockwise turn is "up" / zoom-in; set **Reverse direction** on the knob to
flip it. These are Bitwig's own arranger shortcuts, so **no Moss action slot
is used**. Any knob can be switched to `sim` mode in the mapping panel — enter
the function as modifier tokens joined by `_` with the action (`wheel` or
`arrows`) last: `ctrl_wheel` (zoom), `shift_wheel` (vertical scroll),
`ctrl_alt_wheel` (resize tracks), `alt_wheel` (horizontal scroll). Modifiers
combine freely (`ctrl_alt_wheel` holds Ctrl **and** Alt).

> Knob *press* no longer cycles the coarse/medium/fine refinement in sim mode
> (there is no value to refine); the strip swipe has no ranges to cycle here
> either. Swipes are the next step for these pages.

#### Navigation: zoom/scroll ↔ volume knob banks

The **Navigation** page's four knobs carry two selectable **banks**, so the
same dials serve arranger *and* mixer work:

| Press | Bank loaded | The knobs then do |
|-------|-------------|-------------------|
| **Layout Mix** or **Mixer** | Mixer | Track Volume / Track Pan / Send 1 / Send 2 (OSC) |
| **Layout Arrange** | Arranger | Zoom / Vert Scroll / Resize Tracks / Horiz Scroll (sim) |

The pads always show the active bank's labels. Each trigger key **also keeps
its normal command** — Layout Mix still opens the mix view, Mixer still opens
the mixer panel, Layout Arrange still switches to the arrange view — so one
press both changes the view *and* swaps the knob set. No Moss action slot is
used. The banks live in `config.py` (`_PAGE_KNOB_BANKS`).

## Configuration

Mappings, labels, colours, pages and port choices live in `config/config.json`
(plain JSON — safe to edit or back up). Delete it to reset to the starter
pages. Older single-page configs are migrated automatically on load; the
pre-migration file is kept as `config/config.json.bak`.

## Troubleshooting

- **"No StreamDock found"** — close the Mirabox / Stream Dock vendor app (it
  holds the USB device exclusively), then restart the bridge. Check USB.
- **Keys do nothing in Bitwig (Moss path)** — confirm the OSC endpoint **Moss
  receive port** matches Moss's "Port to receive on", the **Moss only** toggle
  is on, and the key actually has an OSC address (empty = unassigned). Enable
  Moss's *Log input commands* to see what it receives.
- **Transport keys don't light up** — set Moss's "Host to send to / Port to
  send to" to `127.0.0.1` / the app's **App feedback port**, and restart the
  Moss extension after changing its ports.
- **No control in Bitwig (MIDI path)** — confirm the Generic MIDI controller's
  input is `SD→Bitwig` and you've learned the mapping.
- **Port not listed** — click **Refresh ports**; make sure loopMIDI is running
  and the name matches exactly.
- **Deck keys blank** — the deck shows the app's rendered labels; select a key
  and set a Label (labels auto-contrast against the key background).

## Project layout

```
streamdock-bitwig/
├── main.py                 # entry point
├── run.bat                 # one-click launcher (sets up the venv)
├── build_exe.bat           # standalone exe build (PyInstaller)
├── requirements.txt
├── app/
│   ├── sdk_setup.py        # loads the vendored StreamDock SDK
│   ├── config.py           # mappings + settings (JSON), Moss-only toggle
│   ├── device.py           # real N4 wrapper + mock device
│   ├── midi.py             # loopMIDI in/out (mido)
│   ├── osc.py              # OSC 1.0 encoder/decoder + UDP sender/listener
│   ├── bridge.py           # events → OSC/MIDI + feedback parsing
│   ├── display.py          # LCD rendering
│   ├── icons.py            # Pillow key artwork
│   ├── moss_actions.py     # Moss action names from Bitwig's settings file
│   └── ui/                 # PySide6 window, N4 deck view, mapping drawer
├── bitwig/StreamDock/      # Bitwig feedback controller script (MIDI path)
├── config/                 # config.json (created on first save)
├── vendor/StreamDock-Device-SDK/   # Mirabox SDK (fetched by run.bat)
└── test_*.py               # headless tests (osc, bridge, pages, UI, device)
```

## Tests

```
.venv\Scripts\python test_osc.py        # OSC encode/decode + Moss link
.venv\Scripts\python test_bridge.py     # mapping + encoder logic (MIDI path)
.venv\Scripts\python test_pages.py      # page system + Moss-only toggle
.venv\Scripts\python test_ui.py         # headless UI smoke test
.venv\Scripts\python test_integration.py# end-to-end (real deck if present)
.venv\Scripts\python test_device.py     # live hardware check
```