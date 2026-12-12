# nanoodle (Python)

**Run visual AI workflows from Python.** Design them in the
[nanoodle](https://nanoodle.com) editor, save as `noodle-graph.json`, then load
and re-run them here — same graph, same [NanoGPT](https://nano-gpt.com) API,
your own key.

The package installs the library and CLI. Sprite nodes use the Python standard library and Pillow for JPEG, WebP and AVIF image decoding.

Looking for JavaScript / Node? → **[nanoodle-js](https://github.com/nanoodlecom/nanoodle-js)**
Running graphs in GitHub CI → [run-noodle-action](https://github.com/nanoodlecom/run-noodle-action) · saved graphs as AI-agent tools → [nanoodle-mcp](https://github.com/nanoodlecom/nanoodle-mcp) · Agent Skills → [nanoodle-skill](https://github.com/nanoodlecom/nanoodle-skill) / [noodle-skills](https://github.com/nanoodlecom/noodle-skills)

## At a glance

![Pipeline: nanoodle editor → noodle-graph.json → Python executor → NanoGPT API](docs/diagram-pipeline.jpg)

**Build once, run anywhere.** The browser app is for designing and testing.
This package is for automating the same workflows in scripts, servers, and
agents.

![Execution: Workflow.load → wf.run → topological order / concurrent lanes → result](docs/diagram-execution.jpg)

| | |
|---|---|
| **Package** | `nanoodle` on PyPI |
| **Runtime** | Python ≥ 3.11 · Pillow for image codecs |
| **Sibling** | [JavaScript package](https://github.com/nanoodlecom/nanoodle-js) (same graphs, same semantics) |
| **Editor** | [nanoodle.com](https://nanoodle.com) — wire nodes, hit 💾, download the graph |

## Install

```bash
python -m pip install nanoodle
python -m nanoodle inspect --help
```

**For video edits or Render 3D**, look for `--video-models` in the help.
If it’s missing, use the current source. With Git installed, activate your
project’s virtual environment first. This replaces Nanoodle and its dependencies
in that environment, even if the version number stays the same.

```bash
python -m pip install --force-reinstall git+https://github.com/nanoodlecom/nanoodle-py.git
python -m nanoodle inspect --help
```

Older builds can miss the Render 3D step, cut a soundtrack short or save just
the first still. To use Render 3D, choose the
[installation with Chromium](#render-a-3d-model-locally) instead.

## Quickstart (library)

[Download greeting.json](https://nanoodle.com/guide/greeting.json) into your project.
Two text inputs feed a Join step. The saved graph says `Hello, world!`.
This version changes the second input and prints `Hello, reader!`.
It uses no key and makes no model calls.

```python
from nanoodle import Workflow

wf = Workflow.load("greeting.json")
result = wf.run({"n2.text": "reader!"})
print(result["Greeting"])
```

For a model workflow, [browse the worked examples](https://nanoodle.com/guide/examples/).
Use **Save** in the editor to download the current JSON. Replace `greeting.json`
and inspect its inputs and outputs before running it. Models use your NanoGPT
balance. Review any text and media you send.

### Load an editor link

Choose **Share workflow** in the editor to copy the full link. In Bash,
type `read -r link` and press Enter. Paste the link on the next line and
press Enter again. Inspect it without running any models.

```bash
python -m nanoodle inspect "$link"
```

Full `#g=` and `#j=` workflow links and the graph inside an `#a=` app link
decode locally. Shortened links need a network request. The names `#example=`,
`#library=` and `#field=` point to the latest examples in the browser.
Open those first, then save the file or copy a full share link.
[What’s included when you share](https://nanoodle.com/guide/share-links).

Links mangled in transit (a character flipped or dropped by a chat app or a
copy/paste) are recovered best-effort: the graph's nodes and wires are salvaged
and a warning is surfaced on `wf.warnings`. Only damage inside the graph itself
makes a link unrecoverable.

### Discover a workflow’s interface

```python
wf.inputs    # [InputSpec(key="Text", node_id="n1", field="text", kind="textarea", ...)]
wf.outputs   # [OutputSpec(key="Image", node_id="n3", type="image", ports=["image"])]
wf.settings  # [SettingSpec(key="n3.size", kind="select", default="1k", ...)]
```

Input keys are flexible (case-insensitive): the node’s custom name, `nodeId.field`
(`"n2.system"`), or the input’s label when unique. A workflow with exactly one
required input also accepts a bare value: `wf.run("hello")`.

An input node the author marked **optional** in the editor (the checkbox, saved as
`fields.optional`) is skippable: `spec.optional` is `True`, and a run that omits it
proceeds with an empty value that consumers drop — an optional style reference costs
you nothing when you leave it out.

#### Breaking in 0.5.0: named nodes now name their input key

A node with a custom name that surfaces exactly one input uses that name as the input key,
even when the input is optional. This matches nanoodle-js 0.8.0, so one set of keys now
works in both languages. It **renames advertised keys** on published workflows. Run
`nanoodle-py inspect <graph>` to see the current keys, or use `nodeId.field`
(`"n2.system"`), which never changes.

| workflow | 0.4.0 key | 0.5.0 key | old key still resolves? |
|---|---|---|---|
| pr-describe | `System prompt` | `Drafter` | no — now ambiguous across 3 nodes |
| pr-describe | `System prompt 2` | `Auditor` | no |
| pr-describe | `System prompt 3` | `Final PR body` | no |
| jingle | `System prompt` | `Lyric writer` | no — now ambiguous across 2 nodes |
| jingle | `System prompt 2` | `Style writer` | no |
| visual-judge | `System prompt` | `Verdict` | yes — the label is unique |
| narrated-poem | `System prompt` | `Poet` | yes |
| video-teaser | `System prompt` | `Shot writer` | yes |

Where the old label still names exactly one input it keeps resolving, so those calls need
no change. Where two or more nodes shared it, the old key now raises `ambiguous` (or
`unknown input` for the numbered forms) instead of silently picking one — the call fails
loudly and costs nothing.

### Media inputs

```python
from nanoodle import media_from_file

wf.run({"Image": media_from_file("photo.jpg")})            # local file
wf.run({"Image": "https://example.com/photo.jpg"})         # hosted or data: URL
wf.run({"Image": raw_bytes})                               # raw bytes (MIME sniffed)
```

Media is sent inline as base64 (NanoGPT has no upload endpoint). Files over
~4.4 MB (~3.5 MB for transcription) are refused locally with a clear error
before any paid call.

### Settings, progress, errors

```python
result = wf.run(
    {"Text": "sunset harbor"},
    settings={"n3.model": "flux-dev", "n3.size": "1k"},
    timeout=600,
    on_progress=lambda evt: print(evt["type"], evt.get("name", "")),
)
```

`timeout=` bounds the whole run. `None` leaves the run without an overall deadline, and `0`
starts no work. A numeric timeout must be finite, non-negative, and at most
`threading.TIMEOUT_MAX` seconds on the current platform. Ctrl-C cancels pending work promptly.
When the deadline fires, `run()` returns straight away and the in-flight nodes stop polling within about a second, so the process is
free to exit. Without `timeout=`, each node still waits out its own limit
(video has no default limit, audio 300 s, 3D 25 minutes).

The deadline bounds the run, and nothing else. Media a node already produced
stays fetchable after it: `result["Image"].save("out.png")` works once the
deadline has passed, and works for a lane that finished while another lane
timed out.

`run()` raises `RunError` when an output (sink) node fails — `error.result`
still has partial results, per-node statuses, and cost so far. Failures in
lanes no output depends on only appear in `result.errors`. Unknown/unsupported
node types, missing required inputs, bad keys, and a missing API key all fail
**before** anything is spent.

### Gates (Decide said no)

A ⚖️ `decide` node in yes/no mode with **gate** on stops its branch when the
answer is no. That is a result, not an error, so `run()` returns normally:

```python
result.gated
# [{'node_id': 'n4', 'name': 'Decide', 'yes': 0.12, 'skipped': ['n5', 'n6'],
#   'message': 'gate closed — the answer was no (yes 12%), so nothing downstream ran'}]
result.nodes["n4"]   # NodeRun(status='gated', ..., gate={'yes': 0.12, 'message': ...}); .out = {'text': 'no', ...}
result.nodes["n5"]   # NodeRun(status='skipped', cost_usd=None, ..., gated_by='n4') — never ran, never billed
result["Image"]      # raises GatedOutputError (a KeyError): the gate 'Decide' answered no
```

`result.errors` stays empty, progress emits `node-gated` / `node-skipped`, and
the CLI exits 0 with `gated` in its `--json` summary. A node fed by both a
closed gate and a real failure is still an error.

### Prompt length caps

Many image and video models reject a prompt over a fixed character count (HTTP 400,
`prompt_too_long`) before anything is charged. In a graph that prompt is usually written
by an upstream LLM, so there is nothing you can shorten. nanoodle trims the prompt to the
model's cap at a sentence boundary and tells you it did:

```python
result = wf.run({"Text": "..."}, on_progress=print)
# {'node_id': 'n3', 'name': 'Image', 'from': 1440, 'to': 780, 'cap': 800, 'type': 'prompt-trimmed'}
result.prompt_trims   # the same records, for a caller that passed no on_progress
```

Every trim is also reported as a `RuntimeWarning`. Reporting can never fail your run: if
you run with warnings as errors (`PYTHONWARNINGS=error`), the same sentence goes to stderr
instead, and the run continues.

A cap counts **UTF-16 code units**, which is what the model route counts and what
nanoodle-js reports — not Python code points. One emoji is 1 code point and 2 code units,
so `"🎉" * 450` is 450 to `len()` and 900 to the API. `from` and `to` in the trim record are
code units for the same reason, and `nanoodle.prompt_caps.utf16_len` measures them.

A cap this library does not know yet is learned from the live 400 and applied on the next
run of the same `Workflow`. That applies to image, video and audio nodes. An `llm` or
`vision` node is never fitted (its real limit is tokens), so its rejection is relayed
exactly as the API worded it, with no promise that a retry would behave differently.

Your own prompts are never rewritten, summarised or added to — the library only ever cuts
an over-length prompt at the end, and always says so. `PROMPT_CAPS`, `prompt_cap`,
`fit_prompt_text`, `is_prompt_too_long` and `prompt_cap_from_error` are public, for
callers that do their own orchestration.

### Conditional Decide branches

A saved `decide-branch` node uses the same model and question fields as Decide.
Wire its `yes` and `no` outputs to the respective branch entries. The selected port
forwards the input text, or the answer when no text was supplied. Join nodes receive
only active routed inputs. An invalid or missing answer opens neither port.

Unselected nodes have `status == "skipped"` with `skip_reason == "branch"` and incur
no provider cost. Existing `decide` nodes and closed gates retain their original behavior.
Use an executor with branch support for new branch graphs.

## CLI

Use `nanoodle-py` or `python -m nanoodle`. Both commands below work
offline with the greeting file from the quickstart.

```bash
python -m nanoodle inspect greeting.json
python -m nanoodle run greeting.json --input "n2.text=reader!"
```

For a paid example,
[download the poster workflow](https://raw.githubusercontent.com/nanoodlecom/nanoodle-py/main/examples/agent-skill/poster-generator/workflows/poster.noodle-graph.json).
Save it as `poster.noodle-graph.json`. Inspect the `Idea` input and `Poster`
output, then set `NANOGPT_API_KEY` in your environment. **Run pays for a
prompt writer and one 2K image.** Check the lighting against the description.

```bash
python -m nanoodle inspect poster.noodle-graph.json
python -m nanoodle run poster.noodle-graph.json --input "Idea=A ramen shop on a rainy night, warm inside and blue outside" --out ./renders
```

- `--out DIR` — save media outputs to files. When a Video to frames node is a final output, the CLI saves every extracted frame in order. With `--json`, `outputs` keeps the first image. For multiple frames, `frameFiles` lists their paths by output name.
- `--json` — machine-readable result
- `--env-file PATH` — load `.env`-style `KEY=VALUE` lines (existing env vars win)

With `--json`, a **failed** run still prints the same JSON on stdout — per-node
`status` and `error`, the outputs that did complete, the cost already spent, any
prompt trims (`promptTrims`) and any Nano deposit the run asked for (`payments`,
empty unless you ran `--pay`) — and exits 1. Without `--json` a failed run prints
`error: …` on stderr and exits 1, as before.

That includes a failure caught **before** the first node runs (a missing required input,
an unknown key, an unreadable graph). Nothing executed, so `nodes` is `{}` and `costUsd`
is `0.0`, and the reason is in `errors[0].message`:

```json
{"outputs": {"Answer": null}, "costUsd": 0.0, "costExact": true, "remainingBalance": null,
 "nodes": {}, "errors": [{"node_id": null, "name": null,
                          "message": "missing required input: Answer"}],
 "promptTrims": [], "payments": []}
```

When an output cannot be saved, the CLI continues saving the other media.
`--json` reports the save error and the unsaved output’s URL alongside the run result.

### Use the selected video settings

For a graph that generates video, save [NanoGPT’s public video models](https://nano-gpt.com/api/v1/video-models) as `video-models.json`.
Use a recent copy so that the runner knows which settings the model accepts.
For example, one model calls the clip length `duration` and another calls it `seconds`.
Without this file, the Python runner uses the standard field names saved in the graph.

```sh
python -m nanoodle inspect film.json --video-models video-models.json
# Review the models, inputs and price before running. This step can spend balance.
python -m nanoodle run film.json --video-models video-models.json --out ./film
```

Both commands read the file locally. The settings file is optional. Local edits
like trimming a saved clip work without it. In code, pass the same list to the workflow.

```python
import json
from nanoodle import Workflow

with open("video-models.json", encoding="utf-8") as source:
    video = json.load(source)["data"]
wf = Workflow.load("film.json", catalog={"video": video})
```

## Supported nodes

| runs | node types |
|---|---|
| local | text, upload (image/audio/video/3D model), choice, join, comment, endpoint‡, slice-3d, sprite-stack-render, render3d |
| local media† | resize, vframes, combine, soundtrack, trim, extractaudio |
| NanoGPT | llm (incl. vision + audio input), image, edit, inpaint*, vision, decide†, tvideo, ivideo, model3d, vedit, lipsync, music, remix, tts, transcribe, cleanvoice |

### Render a 3D model locally

The optional `render3d` step uses the same local Three.js scene as the JavaScript
executor. It reads a GLB or self-contained glTF model and renders a PNG or an
H.264 turntable. Video output requires `ffmpeg` on your path. Inspecting the
workflow requires none of these tools.

[The kettle example](https://nanoodle.com/#field=seed3d-kettle) uses two paid
model steps to make the asset. To practice for free, replace those steps
with a **3D input** and connect its `model` output to **Render 3D**. Load
a model you already have, such as the
[example fox](https://nanoodle.com/examples/gallery/slice-3d/Fox.glb).
[Try the two-step fox workflow](https://nanoodle.com/guide/run-headless#render-3d)
to compare two camera angles with the same file.
Start with a still to check the camera before recording a rotation.

With Git installed, run these commands in your project’s virtual environment.

```bash
python -m pip install --force-reinstall 'nanoodle[render3d] @ git+https://github.com/nanoodlecom/nanoodle-py.git'
python -m playwright install chromium
```

To reuse an existing Chromium executable, set `NANOODLE_CHROME` to its path
and skip the second command. A 3D generation step upstream still uses
your NanoGPT balance.

### Make a sprite animation

**Try the walking fox.** Save the [workflow](https://nanoodle.com/examples/gallery/slice-3d/graph.json)
as `fox-walk.json` alongside [Fox.glb](https://nanoodle.com/examples/gallery/slice-3d/Fox.glb).
The model already contains the walk. This runs locally without an API key.

Look for `sprite videos` in `python -m nanoodle run --help`. If it’s missing,
[install the current source](#install) first. Run this from the folder with both files.

```sh
python -m nanoodle run fox-walk.json --input fox.model=@Fox.glb --out ./walk --json
```

Open `walk/Sprite_stack_render_video.mp4` and watch the paws change places.
The camera stays fixed for all 12 poses. `Sprite_stack_render.png` shows
the first pose. For a different gait, add `--set slice.clip=Run` and compare
both loops. Walk lasts about 0.71 seconds and Run about 1.16.

The report keeps the poster under `outputs` and gives the video
path in `extraOutputs.render.video.file`. Here `render` is the last step’s ID.
A still pose without a turntable has no video.

Wire `mupload.model` or Idol Max Turbo’s `model` output to `slice-3d.model`, then connect `slice-3d.sheet` to `sprite-stack-render.sheet`. The slicer accepts self-contained glTF/GLB triangle meshes, including skinned characters, and uncompressed Gaussian PLY. For CLI file inputs, use `--input m.model=@knight.gltf` or `--input m.model=@cloud.ply`, replacing `m` with the model upload node’s ID. A single frame with the clip field empty slices the authored rest pose. Select `preset: "character"` for 128-pixel tiles, 80 layers, source colors and an outline. Explicit fields override individual preset values.

For an animated model, set `frames` to 2–64 and optionally set `clip` to the exact animation name. For example, `{"clip":"Walk","frames":12,"preset":"character"}` samples twelve poses over one walk cycle. A blank clip selects the first animation when multiple poses are requested. All poses share bounds, scale and baseline. The sheet output is a PNG for a single pose and a looping APNG of horizontal layer strips for multiple poses. The layout output contains the world bounds plus the selected clip, duration and sample times for a sequence.

Sprite stack render previews the first pose and automatically produces a fixed-yaw H.264 MP4 from an animated Slice 3D sheet. Enable `turntable` to orbit the stack during playback. A static sheet still produces a single image by default. A shallow pitch can help separate silhouettes on edge-on views.

Python reads PNG, JPEG, GIF, WebP, BMP, ICO, CUR and AVIF images. It projects the layers and encodes the MP4 in-process. glTF materials can select WebP textures with `EXT_texture_webp`. Installing `nanoodle` also installs Pillow.

† `decide` asks a NanoGPT decision model one typed question (`POST /api/v1/decisions`): pick the best of the wired `img1…` images, choose a label, score on a scale, or yes/no. Text-only decisions need nothing extra; wired images are shrunk to the model's limits with ffmpeg. A yes/no gate that answers no is not a failure: that node settles as `gated`, everything downstream is `skipped` unbilled, and the run succeeds (see [Gates](#gates-decide-said-no)).

`model3d` posts to the video job API and returns a GLB (`model/gltf-binary`). `cleanvoice` posts a public audio URL to `/api/v1/audio/speech` (`elevenlabs/audio-isolation` by default, or `veed/clean-audio`) and polls `/api/tts/status`. A `data:` clip is refused before any request.

‡ `endpoint` POSTs a NanoGPT-shaped body to a URL in the graph. It never sends the NanoGPT API key. `http` is only for localhost, loopback, RFC1918, link-local, and `.local`.

`wf.estimate(catalogs)` forecasts one run from a catalog you supply. Nothing is fetched. An untouched video audio switch is priced at the catalog default (what NanoGPT bills when the key is omitted). An explicit audio-off stays on the silent tier.

† **Local media** needs `ffmpeg` and `ffprobe` on your `PATH`. Install both with your system package manager. Combine fits each shot inside the first shot’s frame and keeps the sound in sync, including silent sections. It follows the numbered inputs, even if you use the same file twice. By default it skips the opening frame of each later clip to avoid a repeated picture. For independent takes, set `"dedup": false` in the Combine node’s `fields`. Try [joining two shots](https://github.com/nanoodlecom/awesome-noodles/blob/main/recipes/join-two-shots.md) without a key.

\* **inpaint:** the browser app composites the mask onto black at the source
pixel size; this library passes your mask through verbatim. Supply a
black/white mask matching the source dimensions.

## Use it as an agent skill

A saved workflow plus a short `SKILL.md` playbook is a skill any coding agent
can run — Claude Code, Cursor, Grok, or anything that reads markdown and runs
shell. Recipe and template: [docs/agent-skills.md](docs/agent-skills.md).

**Example skill** (idea → LLM prompt → poster image):

```bash
npx skills add nanoodlecom/nanoodle-py@poster-generator -g -y
pip install nanoodle   # CLI used by the skill
```

Source: [examples/agent-skill/poster-generator/](examples/agent-skill/poster-generator/).
Media is saved as `Poster.<ext>` (MIME-derived; often `.jpg`) — use the path the
CLI prints. The JavaScript package ships the same skill name; installing both
overwrites — pick one runtime (see [agent-skills.md](docs/agent-skills.md)).

## Cost

Bring your own NanoGPT API key; NanoGPT bills your balance per generation and
reports the price on each response.

- `result.cost_usd` — total of prices returned
- `result.cost_exact` — `False` if any call omitted a price or work was abandoned at timeout (total is then a floor)
- `result.remaining_balance` — freshest balance the API reported

A price of `0` means known-included (subscription), not unknown. No telemetry,
no analytics; the API key is never logged.

## No account at all: pay per run in Nano (x402)

NanoGPT supports x402 accountless payments: call the API with no key, get an
HTTP 402 invoice, settle it in Nano (XNO — instant, feeless), and the call
completes. nanoodle wires that up end to end:

```bash
# each paid call prints a Nano invoice (nano: URI + address) on stderr and waits
python -m nanoodle run "https://nanoodle.com/#g=..." --input Text="hello" --pay
```

```python
wf = Workflow.load(url, payment=lambda inv:
    my_wallet.send(inv["payTo"], inv["amountRaw"]))  # YOUR signer does the send
```

The library **never touches funds or keys**: ``payment`` must be a callable —
passing a seed or private-key string raises. Do the send inside the callback
with your own wallet/signer, or show ``inv["uri"]`` for a human to scan. Each
API call pays at most once; graphs with several paid nodes produce one small
invoice per node. The invoice dict is field-identical to nanoodle-js's, so
payment callbacks port between the two libraries unchanged.

Money that leaves the wallet stays traceable. `result.payments` lists every
deposit the run asked for (`payment_id`, `amount`, `pay_to`, `explorer_url`,
`status`, `send_error`, `redeemed`), and a deposit that never bought its request
is named in the node's error message too — including when a `timeout=` abandoned
the node that sent it, and when the paid call itself answered an error. `status`
records the callback outcome: `sent` means your callback returned, `failed` means it raised,
and `sending` means it had not returned when the result was captured. A raised callback
may already have broadcast a deposit. Verify the payment ID before paying again.
A settlement-only confirmation authorizes one request with the original payment ID,
even if the run deadline has passed. If completion is unreadable, the node's error
keeps the original payment ID and status link for recovery. The CLI reports the same list as `payments` in its `--json`
output, so an agent caller never has to re-derive a payment id from stderr.

Copy-paste scripts (CLI, print callback, wallet stub):
[examples/x402/](examples/x402/).

### Accountless image, start to finish

The starter graph (text → LLM prompt-writer → image), run with **no NanoGPT
account and no API key** — pay the Nano invoice, and the image node settles
for a few cents of XNO:

```bash
python -m nanoodle run noodle-graph.json --input Text="a cozy ramen shop on a rainy night" --pay --out ./noodle-out
# → LLM node runs, image node prints a nano: invoice, waits for the deposit,
#   then writes noodle-out/Image.jpg
```

![Accountless x402 run of the starter graph — a bowl of ramen generated with no account and no API key](docs/x402-image-output.jpg)

## Testing

Tests run fully offline against a mock NanoGPT server (`tests/harness/`):

```bash
python -m unittest discover -s tests -t .
```

Opt-in live probe (spends a fraction of a cent):
`python3 scripts/live-spot-check.py` (add `--image` to also run the starter
graph’s image step).

## Docs

Design contract and format/engine/io specs live in [`docs/`](docs/):
`DESIGN.md`, `SPEC-format.md`, `SPEC-engine.md`, `SPEC-io.md`.

Same contract as the [JavaScript package](https://github.com/nanoodlecom/nanoodle-js).

## License

MIT — see [LICENSE](LICENSE). Not affiliated with NanoGPT. Build workflows at
[nanoodle.com](https://nanoodle.com).

## Publishing to PyPI

A version change on `main` publishes the tested wheel and source distribution
if that version is absent from PyPI. Bump the versions in `pyproject.toml` and
`src/nanoodle/__init__.py` together in a release PR. To release a version
already declared on `main`, run the `Publish to PyPI` workflow from `main` and
enter the exact package version.

Configure PyPI Trusted Publishing for [nanoodle](https://pypi.org/manage/project/nanoodle/settings/publishing/)
with owner `nanoodlecom`, repository `nanoodle-py`, workflow `publish.yml`,
and environment `pypi`. The GitHub environment allows publishes from `main`.
