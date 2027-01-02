# How the Python executor works

For people who change this package or build it into a program. How to use it is in the [README](https://github.com/nanoodlecom/nanoodle-py#readme). What all three executors must do is in the specs: [file format](SPEC-format.md), [inputs and settings](SPEC-io.md), [running](SPEC-engine.md), [command line and report](SPEC-report.md).

File names on this page are in `src/nanoodle/`. In an installed package that is the folder above this one.

## Follow one run

Save [greeting.json](https://nanoodle.com/guide/greeting.json), or copy it from [the format](SPEC-format.md#a-complete-local-example). It needs no key and costs nothing.

```bash
nanoodle-py inspect greeting.json
nanoodle-py run greeting.json --input "n2.text=reader!"
```

| Stage | What happens | Code |
| --- | --- | --- |
| Load | Read the file or link, turn old forms into new ones, collect warnings. | `share.py`, `graph.py` |
| List | Work out inputs, outputs and settings: `n1.text`, `n2.text`, `n3.sep` and the output `Greeting`. | `iodef.py` |
| Prepare | Copy the graph, put the values in, and refuse what is certain to fail. | `workflow.py`, `inputs.py`, `preflight.py`, `requirements.py` |
| Run | Start each step when everything it depends on has settled, at most 32 at a time. | `scheduler.py`, `branches.py` |
| Work | One function per step type. Join puts the two words together here. | `engine.py` |
| Result | Collect outputs, errors, cost and payments. | `scheduler.py`, `result.py` |
| Report | Save files and print text or JSON (command line only). | `cli/save.py`, `cli/report.py` |

`GraphRun` in `scheduler.py` runs in the caller's thread. It alone decides what starts and what a step's outcome means for the others. Worker threads each run one step and hand the outcome back through a queue. They are daemon threads, so a step that was given up on does not keep the program alive.

## Use it in a program

Save this as `greet.py` next to `greeting.json`. It is free.

```python
import sys

from nanoodle import NanoodleError, RunError, Workflow

wf = Workflow.load("greeting.json")
for warning in wf.warnings:
    print("warning:", warning, file=sys.stderr)
print([spec.key for spec in wf.inputs])


def show(event):
    if event["type"] == "node-done":
        print("done:", event["name"])


try:
    result = wf.run({"n2.text": "reader!"}, settings={"n3.sep": " — "}, timeout=60, on_progress=show)
except RunError as error:          # an output failed, or the run was stopped
    sys.exit(f"{error.code}: {error} (cost so far: ${error.result.cost_usd})")
except NanoodleError as error:     # refused, nothing was sent
    sys.exit(f"{error.code}: {error}")

print(result["Greeting"])
print(result.cost_usd, result.cost_exact)
```

It prints:

```text
['Text', 'Text 2']
done: Text
done: Text
done: Greeting
Hello — reader!
0.0 True
```

- `Workflow.load(source, **options)` takes a path or a share link. `Workflow.from_dict(graph, **options)` takes a parsed graph or JSON text.
- `run()` waits until the run has ended. In asyncio, use `await asyncio.to_thread(wf.run, inputs)`.
- One `Workflow` can be run many times, also from several threads at once. A run does not change it.

### Load options

| Option | Default | Meaning |
| --- | --- | --- |
| `api_key` | the variable `NANOGPT_API_KEY` | Provider key. `""` means no key, and the variable is not read. `None` reads it. |
| `base_url` | `https://nano-gpt.com` | Provider address. The library does not read `NANOGPT_BASE_URL`; the command line does. |
| `catalog` | none | `{"chat", "image", "video", "audio", "model3d", "decision"}`, lists of [models](SPEC-engine.md#catalogs), which also say when a run downloads one. |
| `payment` | none | Function that gets an invoice, for [paying per run](https://github.com/nanoodlecom/nanoodle-py#no-account-at-all-pay-per-run-in-nano-x402). |
| `timeouts` | `submit` 1800, `http` 120, `video` none, `audio` 300, `model3d` 1500, `transcribe` 1800 | Seconds. `submit` is for one request that can bill, `http` for a status check or download, the others for a whole job. `None` is no limit. `http` without `submit` covers both. |
| `poll_intervals` | `video` and `model3d` 5, `audio`, `transcribe` and `x402` 3 | Seconds between status checks. |
| `max_poll_failures` | 60 | Status checks in a row that may fail before a job is given up. |
| `parts` | in memory, for this `Workflow` | Where the [paid parts](SPEC-engine.md#paid-parts) of long texts and recordings are kept until their step is done: a `PaidParts()` that several workflows share, or a `PartsFolder(folder, on_failure=None)`, which outlives the process. |
| `http` | the built-in one | Your own transport, for tests or proxies: `http(method, url, headers=None, body=None, timeout=None)`. See below. |

For share links, `Workflow.load` also takes `follow_short_links` and `salvage`. Both are on. Turn them off for links from strangers.

An `http` function returns `HttpResponse(status, headers, body)` from `nanoodle.transport`, with `body` as bytes. It must return error answers and redirects as they are, not raise or follow them: this package decides which redirect is safe for the key. The built-in one keeps connections open and uses the proxy variables of the environment.

### Run options

`wf.run(inputs, settings=None, timeout=None, on_progress=None, *, cancel=None, max_concurrency=32, timeout_ms=None)`

| Option | Default | Meaning |
| --- | --- | --- |
| `inputs` | none | Values by [input name](SPEC-io.md#input-names): text, a `MediaRef`, `bytes` or a link. A workflow with one required input takes a bare value. |
| `settings` | none | Overrides by `node_id.field`. |
| `timeout` | none | Seconds for the whole run. `0` starts no work. |
| `timeout_ms` | none | The same in milliseconds, where `0` is no limit. The nearer limit counts. |
| `cancel` | none | A `threading.Event`, or an object with `is_set()`. Once set, the run stops. |
| `max_concurrency` | 32 | Steps that work at the same time. |
| `on_progress` | none | Function that gets [events](SPEC-report.md#progress-events) as dicts. |

`on_progress` is called from several threads, sometimes at the same time. An exception in it is ignored. Python spells the fields with underscores, such as `node_id`, `cost_usd` and `run_id`, and calls the remark event `node-note`. `game`, `draw2d`, `build3d` and `trainnet` also send `node-live` while the model writes, up to five times a second, and `trainnet` while it trains.

### The result

| Name | Meaning |
| --- | --- |
| `result["Greeting"]` | One output, by name or step id. Raises `KeyError` when there is none, and `GatedOutputError`, which is a `KeyError` too, when a gate held it back. |
| `result.get(name, default=None)` | The same without an exception. |
| `outputs` | All outputs, by name and by step id. Text is a `str`, a file is a `MediaRef`. |
| `nodes` | Every step by id: `status`, `out` (values by port), `error`, `code`, `cost_usd`, `ms`, `run_id`, `skip_reason`, `gated_by`, `gate`. |
| `notices` | What a step left out or sent otherwise than wired or set: `code`, `message`, `node_id`, `name`. The codes are `input-dropped`, `setting-dropped`, `file-not-opened`, `output-missing`, `image-resized`, `audio-trimmed`, `sound-reduced`, `text-cut` and `qr-colors`, and `download` for a lost file. |
| `errors`, `gated`, `prompt_trims`, `payments`, `cost_usd`, `cost_exact`, `remaining_balance` | As in [the report](SPEC-report.md#the-run-report), with underscores. |

A `MediaRef` has `url`, `mime`, `bytes()`, `save(path)` and `suggested_extension()`. `save` replaces an existing file and adds no extension:

```python
for spec in wf.outputs:
    value = result.get(spec.key)
    if isinstance(value, MediaRef):
        value.save(f"{spec.node_id}.{value.suggested_extension()}")
```

### When it fails

`run()` raises in three ways:

- `NanoodleError`: refused before anything was sent. Nothing was billed. It has no `result`.
- `RunError`: an output failed or the run was stopped. `error.result` has what finished, what it cost and the ids of jobs that are still going. It is a `NanoodleError` too, so catch it first.
- `KeyboardInterrupt`: Ctrl-C. Its `result` is there when the run had started.

The first two have a `code` from [this list](SPEC-report.md#error-codes). `node_id` and `node_name` say which step is to blame for a refusal.

`Workflow.load` raises Python's own `OSError` for a file that it cannot open, and `NanoodleError` for one that is not a workflow.

## Modules

Every file in `src/nanoodle/`, by task:

| Files | Task |
| --- | --- |
| `__init__.py`, `errors.py`, `result.py` | What the package exports, exceptions, the result |
| `workflow.py`, `preflight.py`, `scheduler.py`, `branches.py`, `run_only_if.py` | Prepare a run, check it, schedule steps, routes, gates and "run only if" |
| `wired_media.py`, `wired_model.py`, `quiet_wires.py`, `missing_outputs.py` | What wires bring: which links may be opened, a model that comes by wire, wires that bring nothing |
| `graph.py`, `input_wires.py`, `shared_inputs.py`, `picture_lists.py`, `share.py` | Step types and wires, how many wires a port takes, two that always bring a value into one input, which inputs take a whole list of pictures, load graphs and links |
| `iodef.py`, `inputs.py`, `fields.py`, `unset.py` | Inputs, outputs, settings and how values are read |
| `public_link.py`, `web_address.py` | The `url` of an Image, Audio or Video input, addresses as a browser reads them, and which hosts are not public |
| `requirements.py`, `known_picture.py`, `model_settings.py`, `models.py`, `catalog.py`, `prompt_caps.py` | What a step needs, which of its settings a model gets, and what single models need |
| `model_needs.py`, `link_only.py`, `own_links.py`, `open_options.py` | What stops a step before anything is paid: an input that the model needs and the step has no port for, more files than it takes, a file where only a public link will do, a text with a link to the user's own network, and all of this while an earlier step still writes an option of the model |
| `setting_ports.py`, `setting_kit.py`, `wired_settings.py`, `planned_settings.py`, `saved_settings.py`, `model_lists.py` | Text wires into settings, how to read a text, which saved settings need model lists and what can be known before the run |
| `engine.py`, `steps.py` | Run one step: the table of runners, what they share, cost, polling, stopping |
| `magixx.py`, `pixverse.py` | Select the MAGIXX job or PixVerse provider. Check its media, options and prompt before a request |
| `video_reference.py`, `video_jobs.py`, `shot_list.py`, `model3d_request.py` | What a video or 3D model takes besides its text, and which job it does: how a portrait that talks, new lips and a film from a layout are asked for and priced, and a list of shots in place of the prompt |
| `chat_nodes.py`, `decide.py`, `image_nodes.py`, `inline_images.py`, `lora.py`, `video_nodes.py`, `audio_nodes.py`, `voice_sample.py`, `music_files.py`, `cleanvoice.py`, `endpoint.py` | What each kind of step sends and reads |
| `image_options.py`, `own_mask.py` | The settings of picture models that the catalog declares, those that it leaves out (`page_assets/image-settings.json`) and what they cost, and the models that take the mask in a way of their own |
| `reply.py`, `transcript.py`, `job_files.py`, `model3d_result.py`, `result_files.py`, `picture_sets.py` | What comes back: which value in an answer is a link and what a chat model said, lines, subtitles and speakers of a transcription, the outputs of a video or 3D job, files that have to be opened to know what they are, and several pictures of one step |
| `paid_parts.py`, `parts_folder.py` | [Paid parts](SPEC-engine.md#paid-parts): sends them one after another, and keeps them in memory or in a folder until the step has its result |
| `speech_parts.py`, `long_recording.py`, `fitted_sound.py`, `sound_files.py`, `sound_length.py`, `linked_sound.py`, `sound_limit.py` | Where a long text and a long recording are cut and how the answers become one, smaller copies of sounds that share a request, sound files joined without decoding them and how long one plays by its own bytes, the steps `splitsong` and `videosound`, and the longest sound that a video model takes |
| `transport.py`, `http_pool.py`, `content.py`, `billing.py`, `x402.py` | Requests, redirects, open connections, links to results, prices, payments |
| `estimate.py`, `parts_forecast.py`, `video_price.py`, `area_price.py`, `price_tables.py` | [Price forecast](ESTIMATE.md). The second one says how many requests a long text or recording takes, the third has the rates of edits, longer clips and references, the fourth the prices by megapixel |
| `media.py`, `pictures.py`, `mask.py`, `picture_size.py`, `source_shape.py`, `wav.py`, `mp4cat.py`, `local_media.py`, `audio_mix.py`, `video_trim.py`, `video_transition.py`, `video_overlay.py` | Files, and local media steps with and without ffmpeg |
| `render3d.py`, `mesh_file.py`, `sprite_animation.py`, `sprite_avif.py`, `sprite_bmp.py`, `sprite_codecs.py`, `sprite_geometry.py`, `sprite_gif.py`, `sprite_gltf_tracks.py`, `sprite_model.py`, `sprite_orientation.py`, `sprite_stack.py`, `sprite_video.py` | Local 3D. The second one tells the kinds of 3D files apart |
| `chromium.py` | Finds Chromium, and opens one of our pages in it, for Render 3D and the two rows below |
| `page_drawing.py`, `drawing_turns.py`, `texture_recipe.py`, `page_assets/` | Lettering, QR codes in a material and Texture maker recipes, drawn by the website's own modules [one at a time](SPEC-engine.md#local-media), and SVG as pixels |
| `vlettering.py`, `motion.py`, `page_film.py` | Video lettering, Particle backdrop, Animate 2D and Transition image stream frames from Chromium to ffmpeg |
| `motion_plan.py`, `motion_director.py`, `motion_diff.py` | Validate a [motion plan](SPEC-motion-diff.md), make one chat request and apply the reply in memory |
| `makers.py`, `saved_drawing.py`, `sealed_browser.py`, `chat_stream.py` | [Game, Draw 2D and Build 3D](#game-draw-2d-and-build-3d), the script inside a picture of Draw 2D, the Chromium for pages that nobody should trust, and answers that arrive bit by bit |
| `atelier.py` | [Design plans](#design-plans), their connections and Art Director briefs |
| `game_networks.py` | Validate local collision, effects and steering settings and write recipes that Game reads separately from media |
| `trained_network.py` | Check saved Train Network records, editable source and the four network slots in a Game before a writer starts |
| `qr_code.py` | What the code of a `qr` step holds, and its black and white look |
| `documents.py`, `split_text.py`, `compare.py` | Reading and checking the file of a Document input, what a Split text step takes out of a text, and what a Compare answers |
| `__main__.py`, `cli/__init__.py`, `cli/args.py`, `cli/load.py`, `cli/values.py`, `cli/run.py`, `cli/inspect.py`, `cli/save.py`, `cli/report.py` | The command: flags, the key and the graph, values, the two commands, files, the JSON |

`page_assets/` and `render3d_assets/` are copies from nanoodle-js, where `conformance/sync.mjs` puts them here. Playwright is an optional extra, so it is imported only when a step needs a browser.

## Game, Draw 2D and Build 3D

These steps are a loop: a chat model writes a page, Chromium plays it, the model repairs it. Python does not translate that loop. `page_assets/makers/page.html` has the code of nanoodle-js, and `makers.py` runs it in a Chromium of its own and answers its questions: files, stills of a video, chat requests, and plays in a second Chromium. The [protocol](https://github.com/nanoodlecom/nanoodle-py/blob/main/src/nanoodle/page_assets/makers/README.md) says what is asked and what must be refused.

- The page reads what models write, so it is not trusted. Check every message, and add no question that gives it more than the step needs.
- `sealed_browser.py` starts both browsers. The sandbox is on, each request but the one for the page is refused, and each play gets a fresh profile. Playwright turns the sandbox off unless it is told otherwise, and keeps downloads.
- Each browser has a Playwright of its own. A game can send so much that Playwright's helper program ends. That ends the plays only, and the game that was paid for stays. No repair follows: the error of a play has the code `media-failed` when its browser has gone, and none for what a page does wrong.
- Each of these steps has one asyncio loop on a thread of its own. Requests and files go through `engine` on other threads, so a step limit, Ctrl-C and SIGTERM end both browsers also while a page hangs.
- What goes to Playwright in a message takes long, half a minute for 60 MB. So its helper program fetches each page from a `PageServer` on this computer, once for all plays of that page.
- `chat_stream.py` puts a streamed answer together. When the stream breaks, what came so far is kept and paid for, and nothing is sent again.

## Design plans

Spell Forge and Living Worlds share the makers page. Their jobs can read an optional palette image and open a local renderer. Art Director can request one text edit with low reasoning effort. The host keeps its file and rendering methods unavailable to that step.

Art Director defaults to Spell Forge when the target is absent. The setting definitions for the selected generator bound each edit. A hand-written plan can override individual controls. Plans from either generator or Art Director supply every control. Check the source and target after applying overrides, and check conditional wires again when they deliver a value.

Build 3D creates character models as a separate paid step. Its preview image can supply a palette to either generator. Loading an unknown step never converts it to a paid build.

Both generators use ParticleGAN's `unified_v22` training recipe and synthetic data from the
[MIT-licensed Nanoodle project](https://github.com/nanoodlecom/nanoodle/blob/main/LICENSE).
The packaged page includes the exported weights.

| Generator and training code | Synthetic data | Training report |
| --- | --- | --- |
| [Spell Forge](https://github.com/nanoodlecom/nanoodle/blob/main/scripts/atelier/spell/train.py) | 16,384 examples of cyclic motion | [6,000 steps](https://github.com/nanoodlecom/nanoodle/blob/main/scripts/atelier/spell/results.json) |
| [Living Worlds](https://github.com/nanoodlecom/nanoodle/blob/main/scripts/atelier/world/train.py) | 65,536 island profiles | [9,000 steps](https://github.com/nanoodlecom/nanoodle/blob/main/scripts/atelier/world/results.json) |

## Motion director

Motion director shares its [plan format](SPEC-motion-diff.md#the-plan) with the
animation named in `target`. `motion_plan.py` reads Animate 2D paths. `motion.py`
reads [transition plans](SPEC-motion-diff.md#transition-plans) for Particle morph
and Ink transition, preserving the line order of `motion.json`. A partial plan
on a film step leaves its other controls in effect. A director supplies every
plan value, so a saved control underneath that wire can be ignored.

Preflight rejects mismatched targets, invalid plans and files in text fields before a request. The normal
chat path accounts for the cost even when the step cannot use the answer.
`motion_diff.py` applies only edits to `motion.json`, entirely in memory. The director
checks every setting and rejects a missing, repeated or invalid key, or a plan
that did not change. It makes no repair requests. The four local film steps use the
packaged editor modules in Chromium. The director itself needs no browser.

## Money and keys in the code

- `_post` and `_post_json` in `engine.py` send a request that can bill, once. From then on a missing price makes `cost_exact` false. A new paid request must go through them.
- A step passes every answer to `engine._billed_json(response, on_cost)`, which counts the price before the answer is looked at.
- Only status checks and downloads are repeated, but for the [two refusals in the spec](SPEC-engine.md#sent-once).
- `send` in `transport.py` follows redirects by hand, so that the key stays on the provider's address.
- `engine.note_run_id` keeps a job id before the first status check. It must survive every later failure.
- A step that needs several paid requests for one result sends them with `engine.in_parts`. Then a stop or a failure in the middle does not lose what is paid for.

## Add a step type

The specs, `conformance/nodes.json` and the cases are shared, so the step begins in [nanoodle-js](https://github.com/nanoodlecom/nanoodle-js/blob/main/docs/DESIGN.md#add-a-step-type). An example for each place is the step type closest to yours.

1. In nanoodle-js: write the specs and the JavaScript step. `node conformance/gen-nodes.mjs` then writes its entry in `conformance/nodes.json`: ports, fields that take a wire, defaults, limits, required inputs and programs. Add cases in `conformance/cases/`: the request it sends, the output, a missing input and a failure. [How to write one](../conformance/README.md#a-case).
2. In nanoodle-js: `node conformance/sync.mjs --to ../nanoodle-py`. The new cases now fail here. The next steps repeat in Python what `nodes.json` says.
3. `NODE_TYPES` in `graph.py`: title, `outputs` with the main port first, `static` input ports, `dynamic` patterns for numbered ports, and `network` when it calls the provider. `_WIRE_FIELDS` lists the fields that take a wire. One whose text is read as a person would read it goes into `setting_ports.py`.
4. `INPUT_SPECS` and `SETTING_SPECS` in `iodef.py`, with defaults and limits.
5. `requirements.py`: `_MEDIA` for ports that must be there, `_NO_PROMPT` for a prompt that must, `_LOCAL_CHECKS` for settings that cannot work, `_TOOLS` for programs. These checks run before anything is paid for.
6. A function in `engine.py` or in the file of its kind, and its entry in `_EXECUTORS` in `engine.py`.
7. When it costs money: `MODEL_KINDS` in `catalog.py`, and the price rules in `estimate.py` if they are new.
8. `node conformance/run.mjs --cmd "PYTHONPATH=./src python -m nanoodle"` until it passes.
9. A test in `tests/` and a line in the [changelog](https://github.com/nanoodlecom/nanoodle-py/blob/main/CHANGELOG.md).

A local step that writes text in capitals would need just this:

```python
# graph.py
NODE_TYPES["shout"] = {"title": "Shout", "outputs": [("text", "text")], "static": ["text"]}
_WIRE_FIELDS["shout"] = ("mark",)

# iodef.py
SETTING_SPECS["shout"] = [("mark", "Mark", "text", "!", None)]

# requirements.py
_MEDIA["shout"] = (("text", "wire a text into Shout"),)

# engine.py
def _run_shout(engine, node, inp, on_cost):
    return {"text": inp["text"].upper() + text_field(node, "mark", "!")}

_EXECUTORS["shout"] = _run_shout
```

In the files these are entries of the tables. A runner gets the engine, the step, the wired values by port, and `on_cost`. `node.fields` already has inputs, settings and wired fields, but not the defaults of settings: the runner fills those in, as here. It returns values by port name. Files go out as `engine._media_ref(url)`.
