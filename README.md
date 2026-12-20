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

Open <http://127.0.0.1:8765> in Chrome. `game-companion devices` lists the cameras macOS sees if the card's name differs from "USB3.0 Video".

## Measuring

- `game-companion measure <folder> --answers answers.json` reads every image at 720p and 1080p through the API and scores the fields against an answer sheet keyed by file name, counting invented values separately.
- `game-companion capture --record <folder> --no-send` records one frame a second. `game-companion replay <folder> --goal <mission id>` runs that recording through the reader and the rules into its own store and reports tracker changes, completions held for confirmation, on-course states, cost per hour and how often Sonnet would be called.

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
