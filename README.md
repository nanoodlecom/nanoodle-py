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
python -m nanoodle --version
```

This guide describes version 0.10. What changed is in the [changelog](https://github.com/nanoodlecom/nanoodle-py/blob/main/CHANGELOG.md).
Local video and sound steps need `ffmpeg` on your path. Render 3D needs the
[installation with Chromium](#render-a-3d-model-locally).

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

A server that decodes links sent by strangers should decode strictly and
never resolve a short link, because resolving one makes the server request
whatever URL the link names:

```python
from nanoodle import Workflow, decode_share_url, share_fragment_of

share_fragment_of(link)   # the #g=/#j=/#a= fragment read offline, or None for a short link
decoded = decode_share_url(link, follow_short_links=False, salvage=False)
wf = Workflow(decoded["graph"])
```

`follow_short_links=False` refuses a link without a share fragment (error
`code` `"short-link"`) before any request. A link counts as a share link only
when its first `#` starts the fragment, so `…/x##g=` and `…/x#y#g=` are short
links. `salvage=False` refuses a damaged payload instead of salvaging it. Both
options keep their permissive default only when left out or set to `True`; any
other value (`"false"`, `0`, `None`) counts as `False`. `Workflow.load` takes
both options as well and applies them before reading the link.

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
before any paid call. An inline picture for an LLM, Vision or Edit step that is over the
limit is made smaller instead, with a notice.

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

`Workflow(timeouts={...})` sets the limits of single steps and requests, in seconds: `video`,
`model3d` and `audio` for a whole job, `submit` (1800) for a request that can bill and `http` (120) for
status checks and downloads. An `http` limit without a `submit` one covers both. A request
that can bill is sent once and never again by itself; when its answer does not come in time
the step fails with code `timeout` and `cost_exact` is false. A status check that fails is
made again, and after 60 failures in a row (`Workflow(max_poll_failures=60)`) the step fails
with code `poll-timeout` and the job id.

The deadline bounds the run, and nothing else. Media a node already produced
stays fetchable after it: `result["Image"].save("out.png")` works once the
deadline has passed, and works for a lane that finished while another lane
timed out.

`timeout_ms=` is the same limit in milliseconds, where `0` means none, as in the other
nanoodle executors. A step can have its own limit in its saved `timeoutMs` field; the step
then fails with code `timeout` and the rest of the run goes on.

`cancel=` takes a `threading.Event`. Setting it from another thread ends the run promptly,
with everything already paid for on the error's `.result`. A `KeyboardInterrupt` carries the
same `.result`. `max_concurrency=` (32) is how many steps may be in flight at once.

`run()` raises `RunError` when an output (sink) node fails or the run is stopped.
`error.result` still has partial results, per-node statuses, and cost so far. Failures in
lanes no output depends on only appear in `result.errors`, in the graph's order. A step
saved with `onError: "skip"` does not end the run when it fails: its status is `skipped`
with `skip_reason` `"error"`, and the steps after it run without its value.

What is certain to fail is refused **before** anything is spent: unknown node types,
missing inputs, media or models, too few options, bad values and names, a missing
API key, and a missing ffmpeg, H.264 encoder or Chromium for a step that needs it. A step that may not run, because it
is behind a Decide gate or route or is saved with `onError: "skip"`, is checked when its turn comes.

Errors, `result.errors` entries and `result.nodes[id]` have a `code` that stays the
same when a message changes: `no-key`, `auth`, `funds`, `http`, `network`, `timeout`,
`cancelled`, `missing-input`, `no-model`, `invalid-setting`, `upstream-failed` and so on.
`redirect` means that a server sent the request on to another host: the key and the prompt
are not sent there. `download` means that a finished result could not be fetched, and names
the job. `x402` means that a Nano payment did not work out: when a deposit was already sent, the
message names it. `unsupported-model-input` means that the catalog you passed says the model cannot
take the wired picture or sound. `empty-result` means that an answer had nothing usable in
it; what it cost is kept. A run refused before it starts names the step in the error's
`node_id` and `node_name`, when one step is the reason.

`result.notices` lists wired media that a step left out because the model does not take it,
as `{"code": "input-dropped", "message", "node_id", "name"}`, and with the code
`output-dropped` an extra picture or companion file of a finished step that could not be fetched.

Settings are checked before the first request too. A switch takes `true` or
`false` (`True`, `yes`, `1`, `on`, `no`, `0` and `off` also work). A number must be a
finite number within the setting's range. A fixed choice such as an LLM's
`format` or a Decide `mode` must be one of the listed options, in any case.
Model-dependent choices (image size, video aspect, length and resolution,
reasoning effort) and text pass through as typed.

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

In the [three-writer example](tests/fixtures/decider-branches.json), follow **Request**
to the first decision. Only a No from **Technical topic?** reaches the
**Creative topic?** step.

| Try this request | Expected decisions | Writer |
| --- | --- | --- |
| How does a phone know which way is up? | Yes | Technical answer |
| Tell a tiny story about a lost mitten. | No → Yes | Playful answer |
| Make a grocery list for a picnic. | No → No | Direct answer |

Each writer keeps its own instructions. The chosen writer gets the original request
and one point from **Shared context**. **Answer** receives just that writer’s reply.

Live decisions can vary and use balance. From this checkout, test all three routes
with simulated responses for free.

```sh
PYTHONPATH=src python -m unittest tests.test_decider_branches
```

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
To compare the written prompt with the picture, add `--save-step n2` to
the run command before you start. Running again costs money.

`--base-url` sends the requests to another address. Without it `NANOGPT_BASE_URL` is used,
and NanoGPT when that is not set either. `--submit-timeout-ms` is the longest wait for the
answer to one request that can bill (1800000).

```bash
python -m nanoodle inspect poster.noodle-graph.json
python -m nanoodle run poster.noodle-graph.json --input "Idea=A ramen shop on a rainy night, warm inside and blue outside" --out ./renders
```

- `--out DIR` — save media outputs to files. The folder is checked before the run starts. Without `--out`, a plain run saves media under `./noodle-out`, and `--json` returns each media URL in the payload instead of saving it. A file never replaces an earlier one: if `Image.png` exists, the run saves `Image_2.png`, then `Image_3.png`, and prints the name it used. When a Video to frames node is a final output, the CLI saves every extracted frame in order. With `--json`, `outputs` keeps the first image. For multiple frames, `frameFiles` lists their paths by output name.
- `--json` — print one JSON report on stdout, whether the run finishes, fails or never starts. `inspect --json` prints the inputs, outputs, settings and steps.
- `--input NAME=@FILE` and `--set NODE.FIELD=@FILE` — read the value from a file: UTF-8 text for a text input, the bytes for a picture, sound, video or 3D input. Write `@@` for a value that starts with `@`.
- `--api-key K`, `--env-file PATH` — the first of the flag, the file and the `NANOGPT_API_KEY` variable that is given is used. The CLI warns when the file and the variable hold different keys. Other variables in the file count unless they are already set.
- `--timeout-ms N` (or `--timeout SECONDS`), `--max-concurrency N`, `--poll-interval-ms N` — limits of the run

`python -m nanoodle --help` lists every flag and where the installed docs are.

| exit code | meaning |
|---|---|
| 0 | success, also when a Decide gate said no |
| 1 | the run or the graph failed, or an output could not be saved |
| 2 | wrong usage: an unknown flag, a missing or malformed value |
| 130 | stopped with Ctrl-C or SIGTERM |

A **failed** run still gives you what it made. Without `--json` the finished outputs are
printed and saved, and stderr has the cost and the errors. With `--json` the report has the
same keys as for a run that succeeded, and `runError` says why it failed. A run refused
before its first step (a missing input, an unknown key, an unreadable graph) has no `nodes`
and cost nothing:

```json
{"contract": 1, "outputs": {"Answer": null}, "costUsd": 0.0, "costExact": true, "remainingBalance": null,
 "errors": [{"nodeId": "n1", "name": "Answer", "code": "missing-input",
             "message": "missing required input: Answer (n1.prompt)", "node_id": "n1"}],
 "gated": [], "promptTrims": [], "payments": [], "warnings": [],
 "runError": {"code": "missing-input", "message": "missing required input: Answer (n1.prompt)"}, "nodes": {}}
```

Match on `code`, not on the message. `payments` lists the Nano deposits a `--pay` run asked for.

Ctrl-C and SIGTERM stop the run, save what finished and print the same report. A step already
sent may still be billed, so `costExact` is then `false`. The job ID of a video, 3D or music
step is on stderr as soon as NanoGPT accepts the job. A second Ctrl-C does not wait for files.

When an output cannot be saved, the CLI continues saving the other media and exits 1.
The entry in `errors` has the code `output-save-failed` and the unsaved result's `url`, or its `text`.

### Keep a step that another step uses

Try this free example with the same `greeting.json`. In `inspect`, find the
step ID in the first column under **Nodes**. Here `n2` supplies the second
word and `n3` joins the words.

```bash
python -m nanoodle run greeting.json --input "n2.text=reader!" --save-step n2 --out ./review --json
```

The greeting is `Hello, reader!`. Open the path in `stepFiles.n2.text` to see
just `reader!`. In a new folder that file is `review/step-n2.txt`.

Repeat `--save-step ID` to keep several results in one run. You get each
step’s main output, all extracted frames and any animated sprite movie.
The runner reuses final media files and skips steps that didn’t run.

Without `--out`, this option uses `./noodle-out`. If a step file already
exists, the new one gets a number like `step-n2_2.txt`. Check `stepFiles`
for the paths. Use a new folder to keep previous final outputs as well.

### Check the spacing between pictures

[Open the lighthouse example](https://nanoodle.com/#library=inspect-four-frames)
and choose **Use sample**, then **Run**. You should see the dark tower, a wave,
a paw at the switch and a beam of light. To try it in a terminal, save
[inspect-four-frames.json](https://nanoodle.com/examples/library/inspect-four-frames.json)
and [1-pixverse-multi-clip.mp4](https://nanoodle.com/examples/practice/1-pixverse-multi-clip.mp4)
in one folder. You need FFmpeg and ffprobe.

```bash
python -m nanoodle inspect inspect-four-frames.json
python -m nanoodle run inspect-four-frames.json --input take.video=@1-pixverse-multi-clip.mp4 --out ./stills
```

Look for four JPEGs in `stills`. In the inspection report, `frames.gap` is 2.5 seconds
and `frames.stride` has no value. A stride counts frames and takes priority over
the gap. To take four consecutive pictures, add `--set frames.stride=1` and change
the output folder to `./close`. Now all four should show the dark tower.
If the stride line is missing, [install the current version](#install).

### Use the selected video settings

For a graph that generates video, save [NanoGPT’s public video models](https://nano-gpt.com/api/v1/video-models) as `video-models.json`.
Use a recent copy so that the runner knows which settings the model accepts.
For example, one model calls the clip length `duration` and another calls it `seconds`.
Without this file, the Python runner uses the standard field names saved in the graph.

```sh
python -m nanoodle inspect film.json --catalog video-models.json
# Review the models, inputs and price before running. This step can spend balance.
python -m nanoodle run film.json --catalog video-models.json --out ./film
```

Both commands read the file locally. The settings file is optional. `--video-models` is the older name of `--catalog`,
which also takes lists under `chat`, `image`, `video`, `audio` and `model3d` in one file. Local edits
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
| local media† | resize, composite, depthshift, vframes, combine, soundtrack, trim, extractaudio |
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

Run these commands in your project’s virtual environment.

```bash
python -m pip install 'nanoodle[render3d]'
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

`wf.estimate(catalogs)` forecasts one run from a catalog you supply. Nothing is fetched. An untouched video audio switch is priced at the catalog default (what NanoGPT bills when the key is omitted). An explicit audio-off stays on the silent tier. Give each kind (`"video"`, `"audio"`, …) as the list `/api/v1/*-models` returns. The run reads a model's limits (other than a 3D model's inputs) from a list only, so the estimate does too: a kind given in another shape, such as a dict keyed by id, leaves its steps unpriced.

The estimate prices what the run sends. A video is priced at the resolution and duration it sends. With none set, that is the catalog's default tier, and a duration below the catalog's minimum billable duration (or the minimum its duration parameter or pricing block gives) is priced at that minimum. When the run sends no duration and the catalog states no default length, the provider's own default is unknown: the longest length the catalog lists is priced, as a guess. A length the model's duration list (its duration select, else the lengths its pricing block lists) does not offer is not known to bill as asked: the next listed length up is priced (the requested length above the longest), as a guess. A fraction of a second on a duration parameter that takes whole seconds is priced at the next whole second, as a guess. A `modelOpts` duration, which goes out when the node sets none, is held to the same rules. A wired reference image is priced whenever the runner sends it, including the reference seconds the catalog bills for that mode (Wan 2.7). A video edit whose catalog gives its billing as text (by the source video's length, say) is a guess. An Image→Video step with an end frame is priced at the catalog's start-to-end (transition) rates when it lists them. An image with no size is priced at the `1024x1024` the runner sends. An Image step is priced at the number of images its `variations` asks for, which the runner sends as asked. When that is more than the catalog says the model returns (`max_output_images`, else 1), every image asked for is priced, as a guess when the count changes the price. An Edit is priced as the one image it requests, with the reference images it sends and the catalog's surcharges for them. A model the catalog bills per sample or per song is priced at the count the run sends, else the catalog's default. A Music or Remix step sends no song count, so where the catalog names no default the count is a guess at the most it allows. The catalog's minimum charge applies to every video pricing shape.

A setting left empty is not set, for the run and the estimate alike. Empty means no value, a blank string, `False`, `0`, a string that reads as zero (`"0"`, `" 0 "`, `"00"`), or anything that is not text or a number (a list such as `[0]` or `["5"]`, a dict, `True`, an infinite number). An empty video duration or aspect goes out as the catalog default, else not at all. An empty resolution, `maxTokens`, or Music or Remix length is left out, and an empty image size goes out as `1024x1024`. So a duration of `0` is priced as the provider's default length, not the shortest one. Other text in a video setting, such as `"5s"` or `"auto"`, goes out as written; a Music or Remix length that is not a number is left out, and one too large for a number (`"1e400"`) goes out as `null` wherever a length goes out, priced as no length. A video length that is not a plain number of seconds (`"5s"`, `"-5"`, digits too long for a number) is priced as a guess, unless the model's duration parameter lists it in that spelling (Luma lists `"5s"`). The one exception is a model metered by requested whole seconds: its length is read as a number, so `"4e0"` or `"0x4"` is priced as 4 seconds while the text is sent as written. A server that sells runs should refuse such spellings. A listed `"auto"` names no length, so it is a guess too, and so is a negative Music or Remix length sent to a model that lists a duration range. A `maxTokens` below 1 (`"0.5"`, `-5`) goes out as its whole-number part (`"0.5"` sends `0`), but no provider bills it as a cap, so that node is unpriced. A video's `modelOpts` length or resolution goes out as written when the node sends none, so one that is not text or a number is priced as a guess. An empty length is no hint either: an Avatar, Clean Voice or video edit step fed by a step with an empty length is priced as if the length were left out.

Text→Video and Image→Video send their length even to a model whose catalog lists no duration parameter. That provider may bill its own length instead, so where the length changes the price the item is a guess. A Video Edit or Avatar step sends no length to a model whose catalog entry lists parameters but no duration. Its length is priced only as a hint of the input's length, as a guess. With no length on the step, it is priced at the catalog's default length, as the catalog's price, although a provider that bills the input's length bills a longer input for more. Music sends its own length when the model's catalog entry gives a length range (`min_duration` and `max_duration` in `supported_parameters`), and Remix when the entry also bills by the second (`pricing.per_second`; a per-second rate beside another price, such as one per generation, is still a price the estimate does not use, so the item is a guess, as on Music). Both send it unchecked with no catalog, for a model the catalog does not list, or for an entry whose `supported_parameters` is missing or empty-valued (`null`, `false`, `0`, `""`); an empty `supported_parameters` (`{}`) keeps it out. Speech never sends its own length. A length sent to a model whose entry gives no range may be billed as sent or replaced by the provider's own default, so where the length changes the price the item is a guess at the dearer of the two. The length changes the price where any two lengths in play bill differently: a short and a long clip, the catalog's default, 30 seconds, and every length the request sends. A sent length that is not a number (`"1000s"`, `True`, `[30]`) may be read as any length, so it counts as its leading number and as a clip at least a day long; where that changes the price the item is a guess, priced at the dearer of its leading number and the default. A minimum charge or a long billing interval that covers a short clip still counts when the default or a longer reading costs more. A Music, Speech or Remix step that sends no length is priced at the catalog's default length. Where the catalog states none, 30 seconds is priced, as a guess when the price depends on the length. A Music, Speech or Remix price per minute bills every started minute of the length the request sends (at least one). A video's audio is off only when its `modelOpts` sets the catalog's own audio switch to `False`, `"false"`, `0`, `"0"`, `"off"` or `"no"`; an audio field on the node itself is not sent. A switch left empty, or another audio key (one with audio in its name, or `sound`) that is not set on, keeps the catalog default; any of them set on (`True`, `"true"`, `1`, `"1"`, `"on"` or `"yes"`) is priced with audio. `generate_sound`, `with_sound` and `enable_sound` set on ask for audio too, but a provider whose entry does not list the key may ignore it: where audio on and off bill differently, or the catalog cannot price one of them for sure, the dearer is priced, as a guess. Where the entry lists the key, its own reading stands, unless reading the key as no switch at all bills more; the dearer is then a guess too. Any other value on the catalog's own switch goes out as written and may read as on, so it is priced with audio, as a guess.

`modelOpts` (Image, Edit, Inpaint, video and 3D steps) and `extraJson` (Music, Speech and Remix) go out with the request after the step's own settings, and a key there can replace one of them. An image request keeps its own model, prompt, size, `n`, image and mask, and a video request keeps the length, resolution and aspect the step sets. The estimate prices the keys it reads: a video length under the model's own name, a resolution (and the `target_resolution` of a model billed by a frame limit), an audio switch, a frame rate, a variant or tier, a per-sample count, and a Music, Speech or Remix `duration`. A `duration` in `extraJson` that differs from the step's own is priced at the dearer of the two, as a guess where the length changes the price. A value on the catalog's own tier setting that names no tier it prices (`"turbo"` where it lists standard and pro) is a guess. Other keys are matched by name, and one of these makes the item a guess where it can change the price: another model or a version of it (`model_version`); a count of outputs or a cap on it (`n`, `num_images`, `quantity`, `candidate_count`, `num_images_per_prompt`, `max_images`); media (a link, an inline file or a list of them); a LoRA; a length under another name (`seconds`, `num_frames`, `end_time`, `max_new_tokens`) or a bound on it (`max_duration`); a size under another name (`width`, `image_size`, `output_resolution`); on an image step, an aspect ratio or a scale, where sizes bill differently; on a video step, a quality, a `video_resolution` or an upscale that names no tier the catalog prices, where reading it as the resolution changes the price (the dearer reading is priced); and text in place of a prompt priced by the character (`input`, `text`, `script`), unless the runner drops it (a model that takes its text as `prompt` gets no `input`). A length under another name also counts where it is past the lengths a table of clip prices lists. Without `strict`, a key under any other name is not read, and the catalog's price stands even if the provider bills by it. Names cannot list every key a provider bills by, so with `strict=True` a step whose `modelOpts` or `extraJson` is not empty is a guess, and is left unpriced, on every node type and whatever the keys. A field is empty when it is absent, `None`, `False`, `""`, a dict with no key or a list with no item; `extraJson` text is also empty when it is blank or an empty object (`{}`). Any other `modelOpts` text is not empty either: this runner sends `modelOpts` only as a dict, and the JavaScript library, which sends text one character per key, draws the same line. An image step's own LoRA rows go out too, to a model that takes them, so a LoRA price in its catalog entry applies and the item is a guess.

The run reads the first catalog entry with a model's id, and so does the estimate. Where the catalog lists the id again with another entry, each entry is priced and the dearest is a guess. The runner's catalog checks (a Music or Remix length, a video's dims, references and keyframes) look the model up by its id as written and compare it as it is, while the estimate finds the entry by the id as text: where a check finds no entry (an entry listed with the number `7` for the model `"7"`, say), the item is a guess, and so is a 3D step whose input check reads another entry (it reads the last one with the id). A 3D model priced by its input is priced for the input the runner sends: an image only to a model that takes one, and never a list of views. Where that differs from what is wired, the dearer of the two is a guess. Where the catalog lists no price for what is wired, the dearer of the model's run price and the sent input's price is priced: a guess where they differ, and the catalog's price where the run price is the sent input's own. A mesh the runner sends replaces a saved `model_url`. Image links saved in `modelOpts` go out as saved, so where the inputs bill differently the item is a guess. A wire into a priced setting (the model, a length, a size or resolution, a count, a token cap, `modelOpts`, `extraJson` or a LoRA) replaces it at run time, so the item is a guess priced at the value saved on the node. A wired prompt is not one of these: like any prompt, its length is a forecast, even where a Music, Speech or Remix model bills by the character.

`wf.estimate()` returns an `Estimate` with `usd`, `exact`, `priced`, `unpriced`, `guessed` and `items`: one dict per billable node, `{"node_id", "type", "kind", "model", "usd", "exact", "basis", "guesses"}`. `basis` is `"catalog"` when every price field that applies to the request was read from the catalog. It is `"guess"` when the catalog does not price exactly what the run sends: a size or tier it does not list, a clip length that neither the request nor the catalog states, billing by the length of an input the estimator cannot measure, a pricing shape or field it does not model, a `modelOpts` or `extraJson` key of the kinds listed above (with `strict=True`, any `modelOpts` or `extraJson` that is not empty), a model the catalog lists twice with different entries, and a setting a wire replaces at run time. `guesses` gives the reasons. Where the catalog bounds the unknown, a guess is priced at the dearest figure it allows (the dearest tier, the longest listed clip); otherwise the run can cost more, and a catalog whose only figure is a minimum charge is priced at that minimum with a guess that says so. A guess is never `exact`, and models billed on actual usage are never `exact`. `wf.estimate(catalogs, strict=True)` (or `estimate_graph_cost(graph, catalogs, strict=True)`) leaves guessed nodes out of `usd` and counts them as `unpriced`, for servers that hold a stranger's money against the forecast.

† **Local media** needs `ffmpeg` and `ffprobe` on your `PATH`, except for `resize`, `composite`, trims of WAV sound and joins of matching MP4 clips with `"dedup": false`. Install both with your system package manager. Combine fits each shot inside the first shot’s frame and keeps the sound in sync, including silent sections. It follows the numbered inputs, even if you use the same file twice. By default it skips the opening frame of each later clip to avoid a repeated picture. For independent takes, set `"dedup": false` in the Combine node’s `fields`. Try [joining two shots](https://github.com/nanoodlecom/awesome-noodles/blob/main/recipes/join-two-shots.md) without a key.

\* **inpaint:** white is repainted. The mask is put on black and scaled to the
source's size before it is sent, so any size works and transparent parts are kept.

## Use it as an agent skill

An agent skill combines the saved graph with instructions for a coding
agent. [Build one with a free greeting](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/agent-skills.md)
or [read the poster skill](https://github.com/nanoodlecom/nanoodle-py/blob/main/examples/agent-skill/poster-generator/SKILL.md).
The poster workflow calls a text model and an image model. Running it can
spend credit. Listing the files and installing the skill do not run the models.

```bash
npx skills add nanoodlecom/nanoodle-py --list
npx skills add nanoodlecom/nanoodle-py --skill poster-generator
```

Choose one runtime per skills folder. Both packages use the same
`poster-generator` name. The Python example uses `--out` and `--json`.
Open the path returned in `outputs.Poster.file`.

## Cost

Bring your own NanoGPT API key; NanoGPT bills your balance per generation and
reports the price on each response.

- `result.cost_usd` — total of prices returned
- `result.cost_exact` — `False` if a request that can bill was sent and no price came
  back: it failed, omitted the price, was still open when the run stopped, or reported
  something that is not a cost (negative, NaN, infinite, or text that is not a plain
  decimal number). The total is then a floor
- `result.remaining_balance` — freshest balance the API reported

A price of `0` means known-included (subscription), not unknown. No telemetry,
no analytics; the API key is never logged.

## No account at all: pay per run in Nano (x402)

[NanoGPT's x402 option](https://nano-gpt.com/x402) lets you pay for a
supported request with Nano (XNO). The CLI's `--pay` option ignores the
configured NanoGPT key. The CLI displays the invoice and waits. You decide
whether to pay it from your wallet. Review the destination, amount and
expiry first. A workflow can ask for more than one payment.

**Try the command without spending.** Use the
[greeting file](https://nanoodle.com/guide/greeting.json) from the quickstart.
It has no model calls, so it prints `Hello, reader!` without an invoice.

```bash
python -m nanoodle run greeting.json --input "n2.text=reader!" --pay
```

**Set up the library.** Save the [poster starter](https://raw.githubusercontent.com/nanoodlecom/nanoodle-js/main/templates/starter-graph.json) as `noodle-graph.json`.
In Python, set `api_key=""`. An omitted value or `None`
can pick up `NANOGPT_API_KEY` from the environment and charge that account.
The following snippet only reads the file and lists its output, `Image`.
If you later call `wf.run` on this graph, the callback displays the invoice
URI for manual payment. Keep wallet secrets out of the code and workflow.

```python
from nanoodle import Workflow

wf = Workflow.load(
    "noodle-graph.json", api_key="",
    payment=lambda invoice: print(invoice["uri"]),
)
print([output.key for output in wf.outputs])
```

`result.payments` lists every
deposit the run asked for (`payment_id`, `amount`, `pay_to`, `explorer_url`,
`status`, `send_error`, `redeemed`), and a deposit that never bought its request
is named in the node's error message too — including when a `timeout=` abandoned
the node that sent it, and when the paid call itself answered an error. `status`
records the callback outcome. `sent` means your callback returned, `failed` means it raised,
and `sending` means it had not returned when the result was captured. A raised callback
may already have broadcast a deposit. Verify the payment ID before paying again.
A settlement-only confirmation authorizes one request with the original payment ID,
even if the run deadline has passed. If completion is unreadable, the node's error
keeps the original payment ID and status link for recovery. The CLI reports the same list as `payments` in its `--json`
output, so an agent caller never has to re-derive a payment id from stderr.

See [the complete payment examples](https://github.com/nanoodlecom/nanoodle-py/tree/main/examples/x402) for the CLI,
an invoice display and a wallet callback that sends no funds.

### Accountless image, start to finish

**Paid run.** The starter calls a text model to write a prompt and an image
model to illustrate it. Inspect the inputs and current model choices first.
If you want to pay for those requests, run the second command and review
each invoice.

```bash
python -m nanoodle inspect noodle-graph.json
python -m nanoodle run noodle-graph.json --input Text="a cozy ramen shop on a rainy night" --pay --out ./noodle-out
```

Open the path printed for `Image`. The file extension depends on the
returned media. This saved example shows one result from an earlier run.

![An earlier accountless run of the starter graph produced a bowl of ramen](https://raw.githubusercontent.com/nanoodlecom/nanoodle-py/main/docs/x402-image-output.jpg)

## Testing

Run these commands in a source checkout after installing the package there with `python -m pip install -e .`.
The first runs the examples in the documentation. The second runs the full
suite. Tests for model requests use local responses and need no API key.

```bash
python -m unittest tests.test_workflow_reference
python -m unittest discover -s tests -t .
```

**Optional paid check.** `python scripts/live-spot-check.py`
calls a live text model. Adding `--image` also pays for image generation.
Check the selected models and rates before using either option.

## Docs

- [Read a saved graph and look up its ports](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-format.md).
- [Change inputs and settings, then read the result](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-io.md).
- [Check local requirements, model requests and timeouts](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md).
- [Trace a sticker into SVG or extend a video twice](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/vector-and-video-workflows.md).
- [Trace a run through the Python code](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/DESIGN.md).
- [See what changed between versions](https://github.com/nanoodlecom/nanoodle-py/blob/main/CHANGELOG.md).
- [Use the same greeting in JavaScript](https://github.com/nanoodlecom/nanoodle-js#quickstart-library).

## License

MIT — see [LICENSE](LICENSE). Not affiliated with NanoGPT. Build workflows at
[nanoodle.com](https://nanoodle.com).

## Publishing to PyPI

A version change on `main` publishes the tested wheel and source distribution
if that version is absent from PyPI. Bump the versions in `pyproject.toml` and
`src/nanoodle/__init__.py` together in a release PR and describe the changes in
`CHANGELOG.md`. CI refuses changes under `src/` without a new version. To release a version
already declared on `main`, run the `Publish to PyPI` workflow from `main` and
enter the exact package version.

Configure PyPI Trusted Publishing for [nanoodle](https://pypi.org/manage/project/nanoodle/settings/publishing/)
with owner `nanoodlecom`, repository `nanoodle-py`, workflow `publish.yml`,
and environment `pypi`. The GitHub environment allows publishes from `main`.
