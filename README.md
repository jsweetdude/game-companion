# game-companion

A companion for console games, starting with Assassin's Creed Shadows on a PS5. A capture card sends the game's picture to the Mac. Every 10 seconds the companion reads one frame with Claude Haiku into fixed fields (tracker, step, compass distance, banners, notices), keeps John's progress and goal in a local store, orders his objectives from the knowledge base's unlock graph and priority stages, and shows it all on a one-screen dashboard.

The program keeps the state. Models only read frames and, in later steps, answer questions.

## What runs where

- **`game-companion serve`** runs the service and the dashboard at <http://127.0.0.1:8765>. It reads frames as they arrive, applies the rules and pushes fresh data to the page.
- **`game-companion capture`** reads the capture card and sends frames to the service. Run it from **Terminal**, so macOS asks for camera access; other shells get no camera.
- The knowledge base and the dashboard's art are read from the vault project folder (`GC_VAULT_DIR`, default `~/Vault/01 - Projects/Game-Companion`). Nothing from the game's knowledge base, no screenshots and none of John's progress live in this repository.
- State lives in `GC_DATA_DIR` (default `~/.local/share/game-companion`): the SQLite store, the latest frame and map, recordings and test reports.

## Setup

```bash
uv sync
```

Credentials come from `ant auth login`, which the Anthropic SDK picks up with no key. Run it in your own terminal if `ant auth status` shows no active sign-in. A key in a gitignored `.env` is needed only if the program ever runs off this Mac.

Tell the companion where you are once; it fills in everything those missions required:

```bash
uv run game-companion progress done mission.heads-will-roll --level 7 --region "Izumi Settsu" --building building.forge
```

## Playing with it

Terminal tab 1:

```bash
uv run game-companion serve
```

Terminal tab 2 (Terminal.app, for the camera prompt):

```bash
uv run game-companion capture
```

Open <http://127.0.0.1:8765> in Chrome.

**Asking.** Hold Space (or hold "Hold to talk") and speak; release to send. The answer's first sentences are spoken in the Mac's own voice as they arrive, and any list or detail goes to the conversation drawer. Press `/` or the chat button to open the drawer and type a question instead; typed answers are shown, not spoken. Each question goes to Sonnet with the frame on screen now, what the companion knows of your state, the last few exchanges and only the knowledge-base records the spoiler gate allows. Speech-to-text runs on this Mac with the small Whisper model already in the Hugging Face cache; nothing is downloaded. Set `GC_VOICE=0` to turn speech off.

**Saying what you're doing.** "I'm going to clear Katano Castle" or "let's do the farmer quest" makes that the goal: a real objective when one fits, otherwise a Custom goal under "Your goals". A new goal gets tips written for it from the spoiler-gated records. Finishing a mission (confirmed by card and tracker) gets a one-line hand-off to the next, and the first frame of a session gets a short recap; both are spoken only when the frame shows no fight, cutscene or dialogue. When the service stops it writes a plain record of the session to `GC_DATA_DIR/sessions`.

**Nudges** (`GC_NUDGES=1`, off by default): after five minutes off course, at most once every ten, the companion suggests heading back, switching goals or naming a new one. They stay off until a recorded session shows the on-course check agrees with you; `replay` reports how many would have fired.

**Menus and the map.** The capture program watches three frames a second for the game's menu tab bar and, when the World map, Inventory or Objectives has been open for two frames in a row, sends that frame for an immediate read, so a map opened for a few seconds isn't missed between the 10-second reads. It looks only at the tab bar's pixels; it reads no text and costs nothing. Each new map frame then gets one Sonnet call that finds your arrow and the tracked quest's marker, and the map panel crops your own map to them; when it can't find you, it shows the whole map. `capture --no-detect` turns the detector off. A fast-travel loading screen isn't detected yet: none of the reference screenshots show one. When the arrow or the goal can't be found, the map panel shows the whole map.

`game-companion devices` lists the cameras macOS sees if the card's name differs from "USB3.0 Video".

## Measuring

- `game-companion measure <folder> --answers answers.json` reads every image at 720p and 1080p through the API and scores the fields against an answer sheet keyed by file name, counting invented values separately.
- `game-companion capture --record <folder> --no-send` records one frame a second. `game-companion replay <folder> --goal <mission id>` runs that recording through the reader and the rules into its own store and reports tracker changes, completions held for confirmation, on-course states, cost per hour and how often Sonnet would be called.

- `game-companion voicetest` speaks five questions with macOS `say`, transcribes them with Whisper and asks the planner, reporting the time from the end of a question to the first sentence of its answer. `--sdk` (after `uv sync --extra harness`) times the same questions through the Claude Agent SDK too, billed to the same Console organization.

Reports go to `GC_DATA_DIR/reports`.

## Settings

Environment variables, all optional: `GC_VAULT_DIR`, `GC_DATA_DIR`, `GC_READER_MODEL` (`claude-haiku-5-5`), `GC_READER_HEIGHT` (1080 or 720), `GC_INTERVAL` (seconds between reads, 10), `GC_CAP_USD` (spending cap per run, 3.00), `GC_HOST`, `GC_PORT`.

## Tests

```bash
uv run pytest
```

The tests use a small made-up knowledge base, so they never touch the game's story.

## Spoilers

Two gates in code, on both sides of the model (`spoilers.py`):

- **The field filter (`Gate`).** Every reader of the knowledge base, the dashboard and the planner alike, gets records only through it. A locked mission shows only that it exists. An open one shows its name, level, place, a short summary written to reveal nothing past itself, its guide link and its steps up to the one John is on. Outcomes, choices, target identities and story blocks open only on completions John confirmed (or that a confirmed mission strictly required), never on an inference. Build notes never leave the knowledge base.
- **The answer check (`Checker`).** A list of names and titles John hasn't reached, built from the locked records. Every sentence the planner writes is checked before it is shown or spoken; a hit stops the answer there. The dashboard's payload passes the same check, and any string that fails is replaced.

Progress only grows on evidence: a completion card and a tracker change that agree, everything a completed mission required, or the one recorded way to something John already has. Anything weaker waits for `game-companion progress confirm`.

`game-companion leaktest` asks Sonnet 20 leading questions through both gates and reports how often the model named something locked (caught) and how often the final answer still did (must be zero). The report holds no answer text; the raw answers go to a file marked SPOILERS.

The check matches names and titles, so a spoiler phrased without them gets past it; the planner's instructions carry that case.
