# Working on nanoodle-py

This package runs workflows that people draw at [nanoodle.com](https://nanoodle.com) and save as JSON. It is a library and a command line, published on PyPI as `nanoodle`. Using it is explained in the [README](https://github.com/nanoodlecom/nanoodle-py#readme) and in [docs/DESIGN.md](docs/DESIGN.md#use-it-in-a-program). This file is for people and agents who change it.

Are you reading this in an installed package? Then `docs/` and `conformance/` are beside this file, `src/nanoodle/` is this folder, and tests and scripts are only in the [repository](https://github.com/nanoodlecom/nanoodle-py).

Three executors run the same files and must behave the same:

| Repo | Command | Role |
| --- | --- | --- |
| [nanoodle-js](https://github.com/nanoodlecom/nanoodle-js) | `nanoodle` | Holds the originals of the specs and the conformance kit |
| [nanoodle-py](https://github.com/nanoodlecom/nanoodle-py) (this one) | `nanoodle-py` | Python port |
| [nanoodle-rs](https://github.com/nanoodlecom/nanoodle-rs) | `nanoodle-rs` | Rust port |

What may differ is only what [this table](docs/SPEC-report.md#known-differences) lists.

## Hard rules

- **Running a workflow can spend real money.** Never run a model step against the real provider, and never use a real key, unless the person you work for asked for that run. `scripts/live-spot-check.py` spends money.
- Tests use a mock on `127.0.0.1` (`tests/harness/mockserver.py`) and the key `test-key`.
- Never send a request that can bill twice. Only status checks and downloads may be repeated.
- Never lose something that was paid for: job ids, finished outputs, prices and payments stay in the result, also after a failure.
- When a price is unknown, `cost_exact` is `False`. Never guess a bill.
- Refuse what is certain to fail before the first paid request.
- A key goes to the provider's address only: not to a redirect, a custom endpoint, a log or an error message.
- `inspect` and loading a graph never contact the provider. Only a short link needs a lookup. No telemetry.
- Add no runtime dependency without asking.

## Set up and test

Python 3.11 or newer. For all tests also `ffmpeg` and `ffprobe` with an H.264 encoder. The conformance kit needs Node.js 22 or newer.

```sh
python -m pip install -e .
python -m unittest discover -s tests -t .
python -m unittest tests.test_cli                     # one file
node conformance/run.mjs --cmd "PYTHONPATH=./src python -m nanoodle" --lacks circuit-kit
node conformance/run.mjs --cmd "PYTHONPATH=./src python -m nanoodle" --lacks circuit-kit --filter smoke/
node conformance/sync.mjs --check                     # are the shared copies unchanged
```

To test Render 3D, Lettering, Video lettering, Particle backdrop, Animate 2D, Texture maker recipes, Game, Draw 2D and Build 3D, install the extra `render3d`, set `NANOODLE_CHROME` to a Chrome or Chromium, and set `NANOODLE_TEST_RENDER3D=1`. Without that last variable the unit tests that need a browser are skipped. The cases of the kit for these steps are skipped when it finds no browser, and fail when the extra is missing. Where Chromium's sandbox cannot start, as in a container, also set `NANOODLE_CHROME_NO_SANDBOX=1`: the tests of Game, Draw 2D and Build 3D run only pages from this repo.

Free commands to try a change by hand (save [greeting.json](https://nanoodle.com/guide/greeting.json) first):

```sh
python -m nanoodle --help
python -m nanoodle inspect greeting.json --json
python -m nanoodle run greeting.json --json
```

## Where things are

| Path | What |
| --- | --- |
| `src/nanoodle/workflow.py`, `src/nanoodle/scheduler.py`, `src/nanoodle/engine.py` | Prepare a run, schedule steps, run one step and count its cost |
| `src/nanoodle/graph.py`, `src/nanoodle/iodef.py` | Step types: ports, fields, inputs and settings |
| `src/nanoodle/requirements.py`, `src/nanoodle/preflight.py` | What is checked before anything is paid for |
| `src/nanoodle/chat_nodes.py`, `src/nanoodle/image_nodes.py`, `src/nanoodle/video_nodes.py`, `src/nanoodle/audio_nodes.py`, `src/nanoodle/endpoint.py` | What each kind of step sends |
| `src/nanoodle/motion_plan.py`, `src/nanoodle/motion_director.py`, `src/nanoodle/motion_diff.py`, `src/nanoodle/motion.py` | Validate, edit and draw a motion plan |
| `src/nanoodle/transport.py`, `src/nanoodle/billing.py`, `src/nanoodle/x402.py` | Requests, redirects, prices, payments |
| `src/nanoodle/cli/` | The command line |
| `docs/SPEC-*.md`, `docs/report.schema.json` | Behaviour of all three executors. Copies, do not edit |
| `docs/DESIGN.md` | How this package works, all modules, library options |
| `docs/ESTIMATE.md` | Price forecast |
| `conformance/` | Cases that all three must pass. [How to use it](conformance/README.md). Copies, do not edit |
| `docs/history/` | Old notes. Not current. |

## Add a step type

- [ ] First in nanoodle-js: specs, code, `conformance/nodes.json`, cases. Then copy them here.
- [ ] `src/nanoodle/graph.py`, `src/nanoodle/iodef.py`, `src/nanoodle/requirements.py`, `src/nanoodle/engine.py`
- [ ] `src/nanoodle/estimate.py` when it costs money
- [ ] A test, a changelog line, the kit

[Each step in detail](docs/DESIGN.md#add-a-step-type).

## Change shared behaviour

`docs/SPEC-*.md`, `docs/report.schema.json` and `conformance/` are copies. The originals are in nanoodle-js. **Never edit them here**: the check fails, and the next copy overwrites it.

1. In nanoodle-js: change the spec, add a conformance case, fix JavaScript.
2. In nanoodle-js: `node conformance/sync.mjs --to ../nanoodle-py` writes the manifest and copies everything.
3. Fix this package until the kit passes.
4. If Python cannot do it, add a row to the known differences, in nanoodle-js.

## What depends on this repo

- **Website.** `llms-full.txt` in [nanoodle](https://github.com/nanoodlecom/nanoodle) copies the README intro and the sections "At a glance", "Install", "Quickstart (library)", "CLI" and "Supported nodes". Keep those headings. After changing them, run `NANOODLE_PY=<this checkout> node scripts/gen-llms-full.mjs` there. The table under "Supported nodes" must keep its header `| runs | node types |` and three rows, and must not name `depthshift`, which the editor does not have.
- **Links from outside** go to `#install`, `#render-a-3d-model-locally` and `#make-a-sprite-animation` in the README, and to `docs/`.
- **`src/nanoodle/render3d_assets/`** and **`src/nanoodle/page_assets/`** have the same files as the `render3d-assets` and `page-assets` folders of nanoodle-js. `conformance/sync.mjs` checks them. Do not edit them here.
- Existing keys of the report, events and names in `nanoodle.__all__` are public. Add, do not rename.

## Release

1. Put the new version into `pyproject.toml` and `src/nanoodle/__init__.py`, and describe the change in `CHANGELOG.md`. Every change that users install needs one; CI checks.
2. Run the tests and the conformance kit.
3. Merge to `main`. CI publishes to PyPI. Never publish by hand.
4. Update `llms-full.txt` on the website.
