# Read and edit a nanoodle workflow file

A saved workflow is a JSON object. Each node does one job. A link takes a
value from one node and supplies it to another. The editor's **Save** button
stores the steps, their settings and layout. Save generated results separately.

## A complete local example

[Download greeting.json](https://nanoodle.com/guide/greeting.json) or copy
this block into a file with that name. It needs no key or model.

```json
{
  "v": 1,
  "nid": 4,
  "lid": 3,
  "nodes": [
    {"id": "n1", "type": "text", "x": 40, "y": 40, "fields": {"text": "Hello"}},
    {"id": "n2", "type": "text", "x": 40, "y": 400, "fields": {"text": "world!"}},
    {"id": "n3", "type": "join", "name": "Greeting", "x": 400, "y": 220, "fields": {"sep": ", "}}
  ],
  "links": [
    {"id": "l1", "from": {"node": "n1", "port": "text"}, "to": {"node": "n3", "port": "a"}},
    {"id": "l2", "from": {"node": "n2", "port": "text"}, "to": {"node": "n3", "port": "b"}}
  ]
}
```

1. Node `n1` supplies `Hello` and `n2` supplies `world!`.
2. Link `l1` sends the first value to input `a` on `n3`. Link `l2` sends the other to `b`.
3. Join inserts a comma and a space. The named output `Greeting` reads `Hello, world!`.

Change `n2`'s text to `reader!` to get `Hello, reader!`. Try an empty
separator (`"sep": ""`) or a line break (`"sep": "\n"`). Omitting `sep`
uses one space. [Change these values for one run](SPEC-io.md) or
[open the example in the editor](https://nanoodle.com/guide/graph-format).

## What the loader reads

- **Steps.** Supply a `nodes` array. Each node needs an `id` and a `type`.
  Use unique, non-empty string IDs. The loader converts finite numeric IDs
  to strings. Use `fields` for settings and `name` for an optional display name.
- **Wires.** Use `links` for connections. Each end identifies a `node` by ID
  and a `port` by name. Omit `links` for independent steps. Two unconditional
  sources cannot both feed the same input. A wire to a field such as `prompt`
  overrides its typed value during the run.
- **Layout.** Use `v: 1` for the current file format. `x`, `y`, `w` and
  `sizes` store the position and dimensions of a card. `view` stores the
  canvas position and zoom. `nid` and `lid` help the editor assign new IDs.
  A runner can execute a graph without these layout fields or counters.
- **Files.** A saved file can include private uploads as `data:` URLs.
  A shared link may leave those inputs blank. Supply missing media explicitly
  before running. Python resolves built-in `examples/` media paths against
  `https://nanoodle.com/`. For your own files, use the runner's
  file inputs. A bare local path in a saved media field can be cleared on load.

Inspect before you run. A malformed node can stop loading. Unknown node
types, missing endpoints and undeclared ports can instead appear as warnings
on a loaded workflow. Fix these problems before calling a model. The runner
rejects invalid wiring before executing the graph. For an old `draw` step,
choose `image` to generate a new picture or `edit` to modify an existing one.

Older `audio` nodes load as `tts`. A legacy `text` input on `music` or `tts`
maps to `prompt`. A `decide-branch` node loads as `decide` with branching
enabled. The selected `yes` or `no` port passes the original input text or,
when absent, the answer. The other route stays inactive.

## Node types and ports

Use the first column for `type`. The port columns list the names you can
put in links. Each wire carries text, an image, audio, video or a 3D model.
A port name can differ from its kind. For example, the output named `model`
on `mupload` carries `model3d` data. Numbered inputs grow as you connect
more files. For example, `clip1…` means `clip1`, `clip2` and so on. Use
one numbering scheme per step. `vid1…` is the older spelling for Combine
videos. A model or run may return only some of the listed outputs.

### Local steps

Local steps need no model credit. A renderer, source file or decoder may
still need to download. See [the runner requirements](SPEC-engine.md#local-media).

| Type | Name | Input ports | Output ports | Common fields |
| --- | --- | --- | --- | --- |
| `text` | Text | — | text | text |
| `choice` | Choice | — | text | options (one per line), selected |
| `join` | Join | a, b | text | sep |
| `upload` | Image input | — | image | image |
| `aupload` | Audio input | — | audio | audio |
| `vupload` | Video input | — | video | video |
| `mupload` | 3D input | — | model | model |
| `resize` | Resize / crop | image | image | mode, width, height |
| `composite` | Composite images | image, image2… | image | layout, gap, background |
| `depthshift` | Depth Shift | image, depth | video | shiftX, shiftY, frames, fps |
| `vframes` | Video → frames | video | frame1…frame48 | frames (1–48), gap, dir, startSec, endSec, stride |
| `combine` | Combine videos | clip1…, vid1… | video | dedup |
| `soundtrack` | Soundtrack | video, audio | video | loop |
| `trim` | Trim audio | audio | audio | start, length |
| `extractaudio` | Extract audio | video | audio | start, length |
| `slice-3d` | Slice 3D | model, paletteImage | sheet, layout, image | preset, clip, frames, slices, resolution, palette, outline, upAxis |
| `sprite-stack-render` | Sprite stack render | sheet | image, video | yaw, pitch, spacing, scale, turntable, duration, fps |
| `render3d` | Render 3D | model | image, video | mode, width, height, azimuth, elevation, distance, turntable, duration, fps |
| `comment` | Comment | — | — | text, color |

For the [walking fox](https://nanoodle.com/guide/examples/slice-3d), wire
`mupload.model` to `slice-3d.model` and `slice-3d.sheet` to
`sprite-stack-render.sheet`. Look for a preview image and a video on the
last step. Render 3D instead takes the original model and draws a still or
video directly.

For [four stills from a video](https://nanoodle.com/#library=inspect-four-frames),
connect `vupload.video` to `vframes.video`. Ask for four frames. A short
range may yield fewer. A saved wire to a higher frame raises the requested
count up to the limit of 48.

### Model calls

These steps can spend NanoGPT credit. Check the selected model, the
data it will receive and the available input roles. For example, an
audio-driven avatar model may accept a voice clip alone. Another model
needs both a portrait and a voice clip.

| Type | Name | Input ports | Output ports | Common fields |
| --- | --- | --- | --- | --- |
| `llm` | LLM | audio, img1… | text | model, system, prompt, temperature, maxTokens, format, reasoningEffort, showThinking |
| `vision` | Vision | image | text | model, q |
| `decide` | Decide | text, img1… | text, image, decision, yes, no | model, mode, question, options, levels, gate, branch |
| `image` | Image | — | image, images | model, prompt, size, variations, seed, customCivitaiAir, negativePrompt, modelOpts |
| `edit` | Edit | image, image2… | image, images, layers | model, prompt, size, seed, modelOpts |
| `inpaint` | Inpaint | image, mask | image, images, layers | model, prompt, size, seed, modelOpts |
| `tvideo` | Text→Video | ref1… | video, matte, cutout, assets | model, prompt, duration, aspect, resolution, modelOpts |
| `ivideo` | Image→Video | image, endframe | video, matte, cutout, assets | model, prompt, duration, aspect, resolution, modelOpts |
| `vedit` | Video edit | video, image, keyframe, background, ref1… | video, matte, cutout, assets | model, prompt, duration, resolution, keyframeTime, modelOpts |
| `lipsync` | Avatar / lipsync | image, audio | video | model, prompt, resolution, modelOpts |
| `model3d` | 3D model | image, model | model, model2…, depth, normals, mask, points, assets | model, prompt, modelOpts |
| `music` | Music | — | audio | model, prompt, lyrics, instrumental, duration, negative_prompt, seed, extraJson |
| `remix` | Remix audio | audio | audio | model, prompt, lyrics, duration, extraJson |
| `tts` | Speech | — | audio | model, prompt, voice, speed, instructions, extraJson |
| `transcribe` | Transcribe | audio | text | model, language |
| `cleanvoice` | Clean voice | audio, video | audio | model, url |

- A wire into `llm.video` requires the browser editor or player. The
  library can load the file and reports the unsupported wire before running.
- A Choice feeding `model` selects a model ID. A 3D asset feeding the
  `model` port on `model3d` supplies an existing mesh for processing.
  Wire more views of the object to `image2`, `image3` and so on. They go
  out as one list when the catalog says the model takes one; otherwise only
  the first image is sent and the run says so.
- For a video edit, an image reference, character, background and timed
  keyframe have different roles. Connect the matching input. A `keyframe`
  uses `keyframeTime` in seconds. [Try the train example](https://nanoodle.com/#field=gingerbread-train).
- `assets`, `matte`, `cutout`, additional images and other secondary outputs
  depend on the response. A 3D job can include extra models named `model2`,
  `model3` and so on. Check what the step actually returned.

### Custom service

This step calls the workflow's own URL. Review the destination, the data
and any service charges before running. Its mode selects the output port.
Keep credentials out of files and links you share.

| Type | Name | Input ports | Output ports | Common fields |
| --- | --- | --- | --- | --- |
| `endpoint` | Custom endpoint | text, image, audio, video, url, mode | text, image, images, video, audio | url, mode, model, prompt, system, auth, size |

## Try a model workflow

The [poster workflow](https://github.com/nanoodlecom/nanoodle-js/blob/main/templates/starter-graph.json)
uses two model calls. Follow `n1.text` to `n2.prompt` and the language
model's response to `n3.prompt`. Inspect the current model IDs and input
values before running. See [inputs and outputs](SPEC-io.md) and
[how the runner executes a workflow](SPEC-engine.md).
