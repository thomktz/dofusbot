# dofus-agent

A Dofus assistant for macOS: a local dashboard, passive game-state listener,
OCR and a control layer that sends UI input behind a kill switch. The dashboard
and a locally configured model run on the Mac; game login and traffic use Ankama's servers,
and on-demand walkthroughs can be fetched from their external websites.

```
webapp/  (Vite + React)  ⇄  WebSocket ws://127.0.0.1:8765/ws  ⇄  brain/ (dofus_brain)  →  control/ (dofus_control, macOS)
```

The contract between the three parts is [`shared/protocol.md`](shared/protocol.md).

| part | what | docs |
|---|---|---|
| `webapp/` | dashboard, steering, slot for the Dofus window, in-browser mock backend | [webapp/README.md](webapp/README.md) |
| `brain/` | backend server, agent loop, perception, game state, planners, LLM client | [brain/README.md](brain/README.md) |
| `control/` | window find/align/capture, humanlike mouse and keyboard, kill switch | [control/README.md](control/README.md) |

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e 'brain[mac,dev]' -e control
(cd webapp && npm install)
# optional, for the vision LLM (see brain/README.md):
ollama serve &
ollama pull qwen3.5:4b
```

Give the terminal **Accessibility** permission (`python -m dofus_control perms`).
Screen Recording is optional: it is used only for frame preview, OCR, or visual
recovery—not for passive protocol listening or normal UI clicks.

## Native macOS workflow

This is the supported runtime. Start Dofus normally with the official Ankama
Launcher, then start the local dashboard:

1. Open Dofus and enter the character normally.
2. Run `./run.sh` and open the dashboard.
3. Press **Start listening** in the World panel. macOS asks for an
   administrator password only for the isolated `tcpdump` capture process;
   the dashboard and Dofus remain your normal desktop user.
4. The live listener supplies the current map, actors, monster packs,
   clickables, fights, inventory and quests from observed traffic. Installed
   game assets enrich that state with names, terrain and icons.
5. Save the current Dofus window size in Settings and perform the three player
   movement calibration samples before using UI controls.

Native actions are deliberately UI-based: they focus the real Dofus window and
make a calibrated click or key press. They never inject into, modify, or proxy
the Dofus process. A saved capture is read-only; a UI action requires the live
listener to be running.

## Map and quest preparation

The **Map** tab combines the current map with an exploration atlas. It records
resource nodes, workshop skills and monster packs as the listener observes
maps, in `brain/data/map-observations.sqlite3`. Search by region, resource or
monster; selecting a map shows its recorded sightings. The atlas displays a
route when the current goal or navigation action has a destination.

**Scan region** indexes installed map assets in batches. Asset matches are
marked as possible resources, and recorded sightings show when they were last
seen: neither proves that a node or monster pack is available now. Map IDs
and world-map IDs distinguish maps that share coordinates. A route uses the
installed world graph; some transition conditions cannot yet be verified.
The live map shows game item icons when available and dims depleted resources.
Older resource locations without an explicit on-map flag are labelled as
unverified; the planner prefers confirmed historical sightings.

The Agent view shows grouped recipe ingredients and known workshops for active
quest steps. Missing materials can be delegated to a gathering or hunting
subgoal, after which the runner returns to the quest. Installed quest and
recipe data, walkthroughs and live inventory inform the plan; an unobserved
future objective is not an instruction to click. These workflows still need
live verification across different maps, recipes and characters.

The crafting plan also includes AstraBot's small static workshop map list,
labelled **Astra static reference**. A reference is not a live station: the
runner can route to one in the current subarea only if the world graph has an
executable route, then checks the current map for the matching enabled skill.
The native workflow continues to interact through game-window clicks and OCR;
protocol observations supply state and acknowledgements.

## Run

```bash
./run.sh                    # native Mac backend (official Launcher + passive listener + UI control)
./run.sh --mock             # no game: fixture screenshots + mock LLM
./run.sh --app TextEdit     # try the real pipeline on any window
BRAIN_PORT=8770 ./run.sh    # if 8765 is taken; the page URL then carries ?ws=...
```

Open http://localhost:5173. Ctrl+C stops both processes.

## Safety

- The backend starts in **observe** mode and sends no input until you pick assist or auto in the dashboard.
- Kill switch: **ctrl+alt+cmd+K**, the mouse slammed into the top-left screen corner, moving the mouse yourself while an action runs, or **Esc** in the dashboard.

## Tests

```bash
(cd control && python -m pytest -q)
(cd brain && python -m pytest -q)
(cd webapp && npm test)
python control/scripts/smoke_macos.py      # live, on a new TextEdit document
```
# Restarting a running session

With the app already running under `sudo ./run.sh`, run
`.venv/bin/python restart-app.py cra1` (or omit `cra1` to use the selected
profile). The command pauses an active goal, closes that managed game,
requests a backend restart from the existing supervisor, relaunches the
profile, and waits for a live character and map. It checks the frontend is
responding; Vite remains running and applies frontend edits through hot reload.
The goal stays paused. Other running profiles must be closed first.

### Optional local data

World routing needs a locally installed world graph. Set `DOFUS_WORLD_GRAPH` to its path. The RL combat worker needs a local `fight-rl/live` installation with its model and data.
