# nanoodle (Python)

**Run visual AI workflows from Python.** Draw a workflow in the
[nanoodle](https://nanoodle.com) editor, save it as `noodle-graph.json`, and run
the same file here, from code or from the command line. Models run at
[NanoGPT](https://nano-gpt.com) with your own key. Many steps are local and free.

The same file runs unchanged with
**[JavaScript](https://github.com/nanoodlecom/nanoodle-js)** and
**[Rust](https://github.com/nanoodlecom/nanoodle-rs)**.

## Which repo do I want?

| I want to… | Go to |
|---|---|
| Design workflows in the browser | [nanoodle.com](https://nanoodle.com) |
| Run them from Python or the command line | **this package** |
| Run them from Node.js | [nanoodle-js](https://github.com/nanoodlecom/nanoodle-js) |
| Run them from Rust, or as one binary | [nanoodle-rs](https://github.com/nanoodlecom/nanoodle-rs) |
| Serve them as MCP tools | [nanoodle-mcp](https://github.com/nanoodlecom/nanoodle-mcp) |
| Run them in GitHub Actions | [run-noodle-action](https://github.com/nanoodlecom/run-noodle-action) |
| Teach an agent to *build* workflows | [nanoodle-skill](https://github.com/nanoodlecom/nanoodle-skill) |
| Use ready-made agent skills | [noodle-skills](https://github.com/nanoodlecom/noodle-skills) |
| Browse ready-made workflows | [awesome-noodles](https://github.com/nanoodlecom/awesome-noodles) |

## At a glance

![Pipeline: nanoodle editor → noodle-graph.json → Python executor → NanoGPT API](https://raw.githubusercontent.com/nanoodlecom/nanoodle-py/main/docs/diagram-pipeline.jpg)

![Execution: Workflow.load → wf.run → topological order / concurrent lanes → result](https://raw.githubusercontent.com/nanoodlecom/nanoodle-py/main/docs/diagram-execution.jpg)

| | |
|---|---|
| **Package** | `nanoodle` on PyPI, with library, command line and type annotations |
| **Runtime** | Python 3.11 or newer |
| **Dependencies** | Pillow, for pictures. Some local steps need FFmpeg or Chromium. |
| **Siblings** | [JavaScript](https://github.com/nanoodlecom/nanoodle-js) and [Rust](https://github.com/nanoodlecom/nanoodle-rs): same files, same behaviour, [few differences](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-report.md#known-differences) |
| **Editor** | [nanoodle.com](https://nanoodle.com) |

To change language, change the command. The rest stays the same:

```sh
nanoodle-py  run greeting.json --input "n2.text=reader!" --json
npx nanoodle run greeting.json --input "n2.text=reader!" --json
nanoodle-rs  run greeting.json --input "n2.text=reader!" --json
```

One difference matters to a program that reads the report. For a saved picture,
sound, video or 3D file, Python gives an object with the path in `file`. The
other two give the path itself.

## Install

```bash
python -m pip install nanoodle
nanoodle-py --version
```

`nanoodle-py` and `python -m nanoodle` are the same command. The
[changelog](https://github.com/nanoodlecom/nanoodle-py/blob/main/CHANGELOG.md) says
what each version added. For work that is not on PyPI yet, install the current source:

```bash
python -m pip install git+https://github.com/nanoodlecom/nanoodle-py
```

## Quickstart (library)

[Download greeting.json](https://nanoodle.com/guide/greeting.json) into your project.
It joins two texts to `Hello, world!`. This program changes the second text and
prints `Hello, reader!`. It uses no key and no model.

```python
from nanoodle import Workflow

wf = Workflow.load("greeting.json")
result = wf.run({"n2.text": "reader!"})
print(result["Greeting"])
```

For a workflow with models, use **Save** in the editor or
[pick an example](https://nanoodle.com/guide/examples/). Look at its inputs and
models before you run it: models are paid from your NanoGPT balance.

## CLI

Try the local example first. It is free.

```bash
nanoodle-py inspect greeting.json
nanoodle-py run greeting.json --input "n2.text=reader!"
```

`inspect` lists the inputs, outputs, settings and steps, and never costs anything.
`run` prints the results as text. Add `--json` to either one for a JSON report.

To make a picture,
[download the poster workflow](https://raw.githubusercontent.com/nanoodlecom/nanoodle-py/main/examples/agent-skill/poster-generator/workflows/poster.noodle-graph.json)
as `poster.noodle-graph.json`. It turns an idea into a prompt, and the prompt into a
picture. Looking at it is free.

```bash
nanoodle-py inspect poster.noodle-graph.json
```

Set `NANOGPT_API_KEY` in your environment before the next command. **It pays for one
language-model call and one 2K image.** Running it again costs money again.

```bash
nanoodle-py run poster.noodle-graph.json --input "Idea=A ramen shop on a rainy night, warm inside and blue outside" --out ./renders
```

| Flag | Meaning |
|---|---|
| `--input KEY=VALUE` | Set an input. `KEY=@FILE` reads a file. |
| `--set KEY=VALUE` | Change a setting, such as `n3.model=flux-pro`. |
| `--out DIR` | Where files go. Default `./noodle-out`. Nothing is ever overwritten. |
| `--save-step ID` | Also keep the results of a step in the middle. |
| `--json` | Print one JSON report. Without `--out` it saves no outputs and gives each file in `url`. |
| `--env-file FILE` | Read `NANOGPT_API_KEY` from a `.env` file. |
| `--timeout-ms N` | Stop after this many milliseconds. `--timeout` is in seconds. |
| `--catalog FILE` | A saved list of models, for better checks and for settings that only some models take. |

Exit codes: `0` success, `1` failed, `2` typed wrong, `130` stopped with Ctrl-C. After
Ctrl-C the report still has every finished output and the ids of accepted jobs, which
go on at NanoGPT and are billed.
[All flags, the report and every error code](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-report.md).

### Keep a step that another step uses

`inspect` shows the id of each step. Here `n2` supplies the second word.

```bash
nanoodle-py run greeting.json --input "n2.text=reader!" --save-step n2 --out ./review --json
```

`stepFiles.n2.text` in the report is the path of a file with just `reader!`. Repeat
the flag to keep more steps.

### Check the spacing between pictures

This free example takes four stills from a video. It needs FFmpeg. Save
[inspect-four-frames.json](https://nanoodle.com/examples/library/inspect-four-frames.json)
and [1-pixverse-multi-clip.mp4](https://nanoodle.com/examples/practice/1-pixverse-multi-clip.mp4)
in one folder.

```bash
nanoodle-py run inspect-four-frames.json --input take.video=@1-pixverse-multi-clip.mp4 --out ./stills
```

You get four JPEGs, 2.5 seconds apart, because `frames.gap` is 2.5. For four pictures
in a row, add `--set frames.stride=1`.

### Use the selected video settings

Each video model has its own names for length, resolution and frame rate. A run
looks up the public model list for free when it needs those names. To check the
settings offline or use the same list for a forecast and a run, save
[NanoGPT’s list](https://nano-gpt.com/api/v1/video-models) as `video-models.json`.
Inspecting is free. Generating a video costs money.

```sh
nanoodle-py inspect film.json --catalog video-models.json
nanoodle-py run film.json --catalog video-models.json --out ./film
```

In code, pass `catalog={"video": models["data"]}` to `Workflow.load`, where `models` is
the parsed file. Lists for chat, image, audio, 3D and decision models
[work too](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#catalogs).
Most settings of pictures and sound, such as `aspect` and the language of speech, need the
image and the audio list in the same way.

With the list, a model that cannot work with what you wired is also refused before anything
is paid: one that takes no reference, fewer pictures, or only a public link, or one that
[needs a sound or a picture](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#what-a-model-needs)
which the step has no input for.

A wire that brings a text, from a `text`, `split` or `llm` step for example, can set a
length, a shape, a voice or an option of the model, such as `duration`, `size` or
`modelOpts.quality`, and turn a switch such as `instrumental`. The text is
[read as a person would](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#text-wires-into-settings):
`about 8 seconds` is 8. A run without the list gets it from NanoGPT first, which is free.

### Load an editor link

Choose **Share workflow** in the editor and copy the link. Quote it, because of the `#`.

```bash
nanoodle-py inspect "https://nanoodle.com/#g=..."
```

Full `#g=`, `#j=` and `#a=` links are read on your computer. Short links need a request.
For `#example=`, `#library=` and `#field=`, open the link in the editor and save the file.

A server that reads links from strangers should refuse short links, because looking one
up sends a request to the address in the link, and should refuse damaged ones:

```python
from nanoodle import Workflow, decode_share_url

decoded = decode_share_url(link, follow_short_links=False, salvage=False)
wf = Workflow(decoded["graph"])
```

Do not pass a stranger's text to `Workflow.load`: it also opens files.

## Supported nodes

| runs | node types |
|---|---|
| local | text, upload (image/audio/video), mupload (3D asset), dupload (PDF or text file), choice, join, split, compare, comment, collisionnet, effectsnet, steeringnet, voicenet, composite, mask, qr, lettering, vlettering†, slice-3d, sprite-stack-render, render3d, lipsync3d, spellforge, livingworlds, endpoint (POST to a URL in the graph; no NanoGPT key) |
| local media† | localskeleton, moveset, resize, particles, animate2d, transitionimage, transitionvideo, vframes, combine, soundtrack, trim, trimvideo, overlayvideo, extractaudio, mixaudio |
| NanoGPT | llm (incl. picture, sound, video and document input), image, edit, inpaint* (all three also make several pictures at once), vision, decide, tvideo, ivideo (both also from a list of shots), model3d‡, vedit (also new lips for a clip and films from a 3D layout), lipsync, music (also from a picture or a video by public link), remix, tts (also in the voice of a recording), transcribe, cleanvoice§, splitsong§, videosound§, game¶, draw2d¶, build3d¶, trainnet¶, animated¶, skeleton, facerig¶, motiondirector, artdirector¶ |

Python also runs **depthshift**, a local step that makes a video out of a picture and
its depth map with FFmpeg.
[Every step with its ports, fields and needs](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-format.md#node-types-and-ports).

- † **FFmpeg:** these steps need `ffmpeg` and `ffprobe` on your `PATH`. Without them only `resize`,
  trimming of PCM WAV and joining of matching MP4 files with `dedup: false` work.
- **Chromium:** `render3d`, `lettering`, `vlettering`, `particles`, `animate2d`,
  `transitionimage`, `lipsync3d`, `spellforge`, `livingworlds`, most looks of `qr`, the steps marked ¶ and
  every step that has to draw an SVG need it. [How to get it](#render-a-3d-model-locally).
- **composite, mask:** `composite` puts several pictures into one. `mask` makes a black and white
  picture for `inpaint` out of a cutout or by brightness.
- **compare:** answers yes or no without a model: is the number in a text high enough, or is a
  word in it. Wire its `yes` or `no` into `runIf`, a port of almost every step, and that step
  [only runs](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#run-only-if)
  for that answer.
- \* **inpaint:** white in the mask is painted, black is kept, whatever the model expects. A
  cutout, a picture without its background, is painted over in its shape.
- **decide:** picks a picture, chooses a label, scores, or answers yes or no. With
  pictures it needs FFmpeg.
- ‡ **model3d:** turns pictures or a prompt into a 3D file, or works on a file you have.
  The output port is `model`, and models that also give depth, masks, points or a report
  have [ports for those](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#what-a-3d-job-returns).
- § **cleanvoice**, **splitsong** (a song into voice, drums, bass and more) and **videosound** (a clip
  gets the sounds you describe) need a public `http(s)` link to the sound or video.
- **localskeleton** fits a static standing humanoid GLB in the browser. A bundled model writes
  a Patchling edit from the measurements and short notes such as `lower wrists 2 points` or
  `wrists=41`. Check the joint sheet before animating. For a chat or vision model, choose
  **skeleton** instead. Each run of **skeleton** uses one model request. **moveset** runs
  locally on its saved rig. Pick a pack or list clips such as `Idle, Walk, Jump, Punch, Flinch`.
  For a **build3d** input, ask for a standing character with separate feet, hands clear
  of the waist, no ground and `clips: {}`. Pass the model to **localskeleton**, then **moveset**.
  Connect the resulting GLB to Game. All three steps use Chromium. See the [catalog](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#skeleton-and-moveset).
- ¶ **game, draw2d, build3d, trainnet:** a chat model writes a browser game, a drawing, a 3D model or
  the examples for a network as code.
  The step runs it in Chromium and lets the model improve it. [See below](#build-a-game).
- ¶ **animated** adds a motion clip to a GLB. A chat model edits keyframes with Patchling.
  Chromium previews and checks the result locally.

Try [joining two shots](https://github.com/nanoodlecom/awesome-noodles/blob/main/recipes/join-two-shots.md) without a key.

### Design spells and worlds

**Spell Forge** and **Living Worlds** run locally in Chromium without an API key.
Choose a seed to repeat a design. Connect a picture to `image` to take its palette,
or enter an accent such as `#48c4ab`.

- **Spell Forge** combines two spells into a transparent loop. Connect `sheet` to Animate 2D's `image` and `layout` to its `layout` on the same step.
- **Living Worlds** builds a miniature island. Pick a biome, adjust its forest, river and village and reuse the GLB and JSON `map`.

Each step returns a `plan` you can replay on another step of the same type.
For a text edit, connect the plan to **Art Director**. Its `target` defaults to
`spellforge`. Choose `livingworlds` for an island. Set `model` to a chat model
such as `google/gemini-4-helium`. Art Director makes one paid model call and
applies the edit with Patchling. Palette pictures stay on the local steps.

Try “Mix lightning into the portal, keep the seed and make it last three seconds.”
Connect Art Director's `plan` to a new Spell Forge.
Use `--save-step` with a node ID to save its plan, sprite layout or world map as JSON.
The [Thunder Gate and Blossom Island examples](https://github.com/nanoodlecom/nanoodle/tree/main/examples/atelier)
include `-local.json` files that replay the design without another model call.

For a character, [open the Apricot sample](https://github.com/nanoodlecom/nanoodle/blob/main/examples/atelier/apricot-local.json)
to reuse a hosted GLB without a model call. To make your own, try the
[Build 3D example](https://github.com/nanoodlecom/nanoodle/blob/main/examples/atelier/apricot.json).
[Build 3D](#draw-a-sprite-sheet-or-build-a-3d-model) (`build3d`) uses a paid chat model.
Connect its `image` to either local step to match the character's colors, or pass
its `model` to Render 3D for a new view.

### Long recordings and texts

`transcribe` takes a recording of an hour and more, and `tts` a text of any length up to 40 times the
limit of its model. What a model does not take whole goes out in parts, one paid request each, and
you get one result. A recording that is no WAV needs `ffmpeg` for that.

When a part fails or you stop the run, nothing that you paid for is lost: run the same command again,
with the same `--out`. It sends only what is missing. The parts wait in `unfinished-parts` in that folder.
In code, the next `wf.run` of the same workflow does that. To keep parts for another process, pass
`parts=PartsFolder("./parts")` to `Workflow.load`.

### Build a game

The `game` step asks a chat model for a whole browser game. Then it plays the game in
Chromium, shows the model what went wrong, and applies the repairs. It stops when every
check holds. One check is a win that the step repeats from its keys on a fresh page.

Save this as `game.json`. **A game costs about 0.10 to 2 USD.**

```json
{
  "nodes": [{ "id": "game", "type": "game", "fields": { "model": "google/gemini-4-helium" } }],
  "links": []
}
```

```sh
nanoodle-py run game.json --input "Game idea=A frog crosses a pond at night" --out ./frog
```

`frog/Game.html` is the finished game. It is one file that plays in any browser. Beside it
are pictures of the start, the whole map and every character with its animations. The
report is in `extraOutputs`, and says on its first line whether the game is finished.

To change a game, wire it into another `game` step, or give a saved one to the same step. The
prompt then says what to change:

```sh
nanoodle-py run game.json --input "Game to change=@./frog/Game.html" --input "Game idea=Add a second pond with ice" --out ./frog2
```

Few models can do this. Those that did it in our test are in `GAME_BUILDERS` in
[a file of nanoodle-js](https://github.com/nanoodlecom/nanoodle-js/blob/main/src/model-rules.mjs).

Wire 3D models (GLB files) into `mesh`, `mesh2` and so on for a 3D game. It uses their
animations. Wire videos into `vid1`, `vid2` and so on: behind the title, as a cutscene, or on a
screen in the game's world. Videos need FFmpeg.

To add a local network, connect its `network` output to the matching input on Game.
For example, connect `effectsnet.network` to `game.effects`, choose `bloom` and ask
Game to show a burst of petals whenever the frog lands.

| Local step | Game input | Settings, default first |
| --- | --- | --- |
| `collisionnet` | `collision` | `rubber`, `stone`, `gel` |
| `effectsnet` | `effects` | `sparks`, `dust`, `bloom` |
| `steeringnet` | `steering` | `seek`, `orbit`, `evade` |
| `voicenet` | `voice` | speaker, delivery, pace, pronunciations and optional cast |

The first three networks accept a whole-number `strength` from 0 to 100 (default 70) and a `seed`
from 0 to 9999 (default 1). Running just these steps makes repeatable JSON recipes
without a browser or API key. Game still uses paid chat for the build. The saved
page runs the selected networks locally through `window.kitNetwork`.

The game is code that a model wrote, so it runs in Chromium's own sandbox and reaches no
network. Where that sandbox cannot start, as in most containers, the step says so. Set
`NANOODLE_CHROME_NO_SANDBOX=1` only inside a container that you would throw away.

### Train a network for a game

`trainnet` trains a small neural network for one thing that your game needs: waves, flames,
dungeon floors, creatures, a height map. In the game it makes new ones while you play.

```sh
nanoodle-py run ocean.json --input "What should it learn?=The sea from above, from calm to a storm" --out ./ocean
```

A chat model writes a program that makes examples, and the step checks and improves it. Then the
network learns from 512 of them on your computer, in Chromium, which takes one to five minutes and
costs nothing. The `network` output goes into `trained` on a Game step, which tells its model how
to use it. `preview` is a small page that runs the network, `guide` explains it, and `report` says
how close it came to real examples. To change it, wire `network` into another `trainnet` step.

It draws 32 × 32 pixels, as a still or as a clip of 8 frames, which the game scales up smoothly.
Large, soft shapes come out best. See
[A network trained for a game](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#a-network-trained-for-a-game).

### Draw a sprite sheet or build a 3D model

`draw2d` and `build3d` ask a chat model for code instead of pixels. The step runs the code
in Chromium, shows the model its own work, and applies its improvements. Change `game` to
`build3d` in `game.json` and save it as `knight.json`:

```sh
nanoodle-py run knight.json --input "3D model=A stout knight. Clips: idle, walk, attack" --out ./knight
```

- `draw2d` gives a picture with a see-through background, a sprite sheet with every clip,
  and `layout`, which says where each frame is.
- `build3d` gives a GLB file with named parts and animations, and pictures of its poses.
- To change a result, wire it into another step of the same kind. `build3d` also takes any
  other GLB file, also one with a skeleton, and adds parts and animations to it.

With `google/gemini-4-helium`, one drawing or model cost 0.05 to 0.12 USD in our tests.

### Give a character a voice

1. **Voice.** Connect `voicenet.network` to `game.voice`. This is enough for a narrator, even in a 2D game. Select `speaker` (`bright`, `warm`, `clear` or `deep`), `delivery` (`natural`, `upbeat` or `gentle`) and an integer `pace` from 75 to 125 percent. The defaults are Bright, Natural and 100%.
2. **Optional face.** Connect a fitted GLB to `lipsync3d.mesh`. Set `fields.mode` to `"game"` and connect `lipsync3d.model` to `game.mesh`. For an unfitted face with named parts or shape keys, run `facerig` first, inspect the pose sheet and save the GLB. Fitting uses one chat edit. A vision model sees four small views.
3. **When to speak.** In the Game prompt, try “Each time I catch a star, say how many stars are left. Show captions and offer a mute button.” Use `game.audio` for other sounds.

Voice Network runs locally and gives the player settings for a built-in ParticleGAN voice. The finished game synthesizes short English lines on the device. No recording, network call or system speech service is needed during play. Lip Sync 3D runs locally in Chromium. Generating the game can cost money.

With Voice Network connected, game code creates `const host = kitNetwork.voice()` once and calls `host.say("Score " + score)` after player input. For a speaking face, create `const pip = kitNetwork.voice(hero)`, draw the actor with `{ model: hero, speech: pip }` each frame and use `pip.text` for captions. Each Game needs its own Voice Network connection, including edits. Disconnect it to leave speech out of the next build.

For **several characters**, set `cast` in the same Voice Network. Use one assignment per line.

```text
Pip = bright
Sol = warm
Lux = clear
Moss = deep
```

Ask Game to use the names, for example “Pip asks which door to open. Sol replies with the number on the key.” The saved graph keeps these assignments. Each name has its own captions, timing and mouth shapes. Repeating `kitNetwork.voice("Pip")` in the same game returns the same speaker. Bind a fitted model on the first call with `kitNetwork.voice("Pip", hero)`. Names ignore case. `kitNetwork.voice.names` lists the available IDs.

```js
const pip = kitNetwork.voice("Pip")
const sol = kitNetwork.voice("Sol")
pip.say("Which door?", { delivery: "upbeat" })
sol.prepare("The third door.")
// On a later game event
sol.say("The third door.")
pip.stop() // Sol keeps speaking
```

For a **recording**, keep the default mode and wire a recording or `tts.audio` to `lipsync3d.audio`. Use 0.05 to 60 seconds of speech up to 12 MiB. Optionally supply the exact English words in `dialogue` or edit `cues`. Connect both `model` and `audio` to Game. Set `speech: voice.currentTime` to follow pauses and seeks. See [Face Rig and Lip Sync 3D](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#face-rig-and-lip-sync-3d).

### Animate a 3D model

Wire the `model` output of a 3D input, `build3d` or another `animated` step to `mesh`.
Describe a movement in `prompt`, for example “Lean forward, lift one foot, and settle back
on both feet.” Optional pose references go to `image`, `image2` and so on with a vision model.

```json
{"id":"bow","type":"animated","fields":{"model":"google/gemini-4-helium","prompt":"Bow slowly and hold the bow","clip":"Bow","duration":1.5,"loop":false}}
```

- `loop` defaults to `true`. A cycle returns to its starting pose. With `false` the preview
  plays once and holds the last pose. Other GLB viewers may set their own playback mode.
- `duration` is 0.25–30 seconds (default 2). `clip` defaults to `Motion`. A number is added
  if the name is already taken.
- The step moves existing joints and parts. It can move a solid mesh as a whole.
  It needs a self-contained GLB. It does not add a skeleton.
- One chat request makes the edit. `rounds` sets a limit of 0–6 additional paid attempts
  if a check fails (default 2). Set it to 0 for a single request.

The `model` output is the original GLB with the new clip first. The step also gives a
preview `image`, a `sheet` of poses and a text `report`. Wire `model` to `render3d` in video
mode, set `turntable` to 0 and match the clip length to film it from a fixed camera.

### Animate a picture locally

With [Chromium](#render-a-3d-model-locally) and FFmpeg installed, save this as `swim.json`.
It makes a jellyfish swim in a figure eight, with lights behind it. The result is a
silent MP4 that loops. This works offline without a key.

```json
{
  "nodes": [
    { "id": "film", "type": "animate2d",
      "fields": { "path": "figure8", "backdrop": "sea", "effect": "current", "duration": 3 } }
  ],
  "links": []
}
```

```sh
nanoodle-py run swim.json --out ./swim
```

- To move your own picture, wire it to `image`. A sprite sheet from `draw2d` needs two
  wires, from `sheet` to `image` and from `layout` to `layout`. Set `clip` to pick a row.
- For the moving lights alone, use `particles`. Both steps also take a picture at `background`.
- Set `size` from 1 to 100 percent of the shorter side of the frame. Set `travel` from
  0 to 45 percent of each axis. The defaults are 42 and 18. A partial plan such as
  `{"size":65}` keeps the step's `path` and `travel`. Motion director supplies all three.
- For a custom path, give `animate2d` a [motion plan](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-motion-diff.md#the-plan)
  at `plan`.

### Change one picture into another

Save this as `morph.json` and run `nanoodle-py run morph.json --out ./morph`.
The particles form the word SPRING. The film uses built-in art and runs offline.

```json
{
  "nodes": [
    { "id": "film", "type": "transitionimage",
      "fields": { "effect": "particlemorph", "word": "SPRING", "scatter": 95, "duration": 3, "playback": "once" } }
  ],
  "links": []
}
```

Wire a starting picture to `image`. To end on another picture instead of a
word, wire it to `image2`. Set `morphFit` to `auto` to center the visible subjects and
trim transparent margins. The default, `original`, preserves the padding in both
pictures. Use `mode` `scatter` or `gather` with just the first picture.
For a wash of ink between pictures, set `effect` to `inktransition` and set
`direction` to `left`, `right`, `up`, `down` or `center`. Both transitions
make silent MP4s at 24 fps. Set `playback` to `loop` to return to the start.

To edit the movement with **Motion director**, set its `target` to
`animate2d` (the default), `particlemorph` or `inktransition`. Wire its
`text` output to `plan` on the step with the matching effect. Motion director uses **one
paid chat request**. It sends your description with the starting plan and
applies the edit locally. An edit that fails validation still costs that
request. It never asks for a repair.

Old `particlemorph` and `inktransition` steps still run. They load as `transitionimage` with
the matching `effect` and keep their original output names.

**Transition video** (`transitionvideo`) joins clips on `video` and `video2`. Set `effect` to
`crossfade` (default), `wipeleft`, `wiperight`, `wipeup` or `wipedown`. The sound fades over the
same overlap. Set `duration` to 0.1 through 10 seconds (default 1). Short clips reduce the
overlap automatically. Two 3-second clips with a 1-second overlap make a 5-second MP4.
This step runs locally with FFmpeg. Use `combine` for straight cuts.

### Render a 3D model locally

`render3d` turns a GLB, or a glTF in one file, into a picture or a turning video.
[Try it with the fox](https://nanoodle.com/guide/run-headless#render-3d), which is free.
It needs an extra package and Chromium. For a video, install FFmpeg too.

```bash
python -m pip install 'nanoodle[render3d]'
python -m playwright install chromium
```

To use a Chrome or Chromium that you already have, set `NANOODLE_CHROME` to its path and
skip the second command.

### Draw words and textures locally

All of this is free. `qr` makes a code out of a link or a text, alone or on a picture. With
`"look": "plain"` it is black and white and needs no other program. The other looks, such as `snow`
and `marble`, need Chromium and about half a minute. So does a code that has a color or texture of
its own, or one behind it (`codeColor`, `backTexture`), or a picture wired to `material` or
`background`.

An image input can hold a recipe of the editor's Texture maker in place of a file, and draws it
when it runs. That needs Chromium too.

`lettering` sews words onto cloth. Wire a picture to `material` or `background` to make the
letters or the ground from it. `"backing": "transparent"` gives the words alone, as a PNG, and
`"shape": "background"` a picture in the shape of the wired background. `x` and `y` put the
middle of the words somewhere else, in percent of the picture: `"x": 30, "y": 80` is left of the
middle and low. Save this as `sign.json`:

```json
{
  "nodes": [{ "id": "sign", "type": "lettering", "fields": { "text": "Corner Café" } }],
  "links": []
}
```

```sh
nanoodle-py run sign.json --input Words="Open late" --set sign.finish=thread --out ./sign
```

`vlettering` makes a film in which the words arrive, move and leave: titles over a clip that you
wire to `video`, a lyric video for a song wired to `audio`, or a film of the words alone.
Change `lettering` to `vlettering` in `sign.json` and try

```sh
nanoodle-py run sign.json --set sign.finish=neon --set sign.duration=3 --out ./sign
```

Glowing letters take their time to draw: this film about a minute. An empty line starts a new
page, and `[0:12]` before a line shows it at that moment. `x` and `y` work here too.
[All settings](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#video-lettering).

### Make a sprite animation

Save this [workflow](https://nanoodle.com/examples/gallery/slice-3d/graph.json)
as `fox-walk.json` next to [Fox.glb](https://nanoodle.com/examples/gallery/slice-3d/Fox.glb).
It runs without a key.

```sh
nanoodle-py run fox-walk.json --input fox.model=@Fox.glb --out ./walk --json
```

Open `walk/Sprite_stack_render_video.mp4` to see the fox walk. `Sprite_stack_render.png`
is the first pose. In the report, the path of the video is
`extraOutputs.render.video.file`. For another movement, add `--set slice.clip=Run`.

| Slice setting | Effect |
| --- | --- |
| `frames: 1` (default) | One pose. Set `clip` to a name to use the first pose of that clip. |
| `frames: 2` to `64` | One full cycle of the clip named in `clip`, or of the first clip. |
| `preset: "character"` | 80 layers of 128 × 128 pixels with the original colors and an outline. Other fields override it. |

Wire `slice-3d.sheet` to `sprite-stack-render.sheet`. The slicer reads GLB, glTF in one
file, and uncompressed Gaussian PLY.
[All settings](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#local-media).

## Inputs, outputs, settings

After loading, `wf.inputs`, `wf.outputs` and `wf.settings` list what you can set and get.

```python
wf.inputs    # [InputSpec(key="Text", node_id="n1", field="text", kind="textarea", ...)]
wf.outputs   # [OutputSpec(key="Image", node_id="n3", type="image", ports=["image"])]
wf.settings  # [SettingSpec(key="n3.model", kind="model", default="nano-banana-2-fast", ...)]
```

An input is named by the step's own name (`Text`) or by `node_id.field` (`n2.system`). A
workflow with exactly one required input also takes a bare value: `wf.run("hello")`.
[All rules](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-io.md).

### Media inputs

```python
from nanoodle import media_from_file

wf.run({"Image": media_from_file("photo.jpg")})        # local file
wf.run({"Document": media_from_file("report.pdf")})    # also .txt, .md and .csv
wf.run({"Image": "https://example.com/photo.jpg"})     # link
wf.run({"Image": raw_bytes})                           # bytes
```

A saved graph can hold such a link in the `url` of an image, audio or video input. There it has
to start with `https://`, and it must not lead to your own computer or network.

Files travel inside the request, so they are limited to about 4.4 MB (3.5 MB for
Transcribe). Larger pictures are compressed, and made smaller only when that is not enough.
`result.notices` then has both sizes. Other files are refused before paying. A Trim video step
makes a video small enough. A public `https` link to a recording goes to Transcribe as a link,
so it can be longer.

### Progress and errors

```python
result = wf.run(
    {"Text": "sunset harbor"},
    settings={"n3.model": "flux-dev", "n3.size": "1024x1024"},
    timeout=300,    # seconds
    on_progress=lambda event: print(event["type"], event.get("name", "")),
)
```

- What is certain to fail is refused with a `NanoodleError` before anything is sent.
- When an output fails, `run()` raises a `RunError`. `error.result` has what did finish
  and what it cost.
- `error.code` is [a stable word](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-report.md#error-codes),
  such as `missing-input`, `no-model` or `timeout`.
- Steps that do not depend on each other run at the same time, at most 32.

[All options, the result and a complete program](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/DESIGN.md#use-it-in-a-program).

### Gates and routes (Decide)

A `decide` step asks a model a question. With **gate** on, a no stops everything after
it. That is a result and not an error: `run()` returns, the skipped steps cost nothing,
and `result.gated` says why. With **branch** on, its `yes` and `no` ports lead to
different steps, and only one side runs.
[Details](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md#gates-and-routes).

In [this example](https://github.com/nanoodlecom/nanoodle-py/blob/main/tests/fixtures/decider-branches.json)
two decisions choose one of three writers.

### Per-node timeout, skip on failure, locked nodes

Three keys in the `fields` of any step, saved with the file:

- `timeoutMs`: a time limit for this step alone.
- `onError: "skip"`: when it fails, the run goes on without it. The failure stays in `errors`.
- `locked: true`: its inputs and settings cannot be changed from outside.

### Prompt length caps

Some models refuse long prompts. A prompt over the limit is cut at the end of a sentence
or word, and `result.prompt_trims` lists each cut. The library also exports the parts:
`prompt_cap`, `fit_prompt_text`, `is_prompt_too_long`, `prompt_cap_from_error` and `PROMPT_CAPS`.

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

## API key and cost

Models need a key from [nano-gpt.com](https://nano-gpt.com) with balance. **Every run
with model steps spends money.** Loading, inspecting and local steps are free. Nothing
is collected about you, and the key goes only to the provider.

- `result.cost_usd` is what NanoGPT said the run cost.
- `result.cost_exact` is `False` when a price is missing, so that the total is a minimum.
- `result.remaining_balance` is the last balance it reported.
- `result.nodes[id].run_id` is the job id of a video, 3D or audio step, also after a failure.

`wf.estimate(catalogs)` forecasts the cost from saved model lists, without sending
anything. [How it works and what it leaves open](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/ESTIMATE.md).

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
nanoodle-py run greeting.json --input "n2.text=reader!" --pay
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

`result.payments` lists every payment that was asked for, also when the run failed. A
callback can fail after the money was sent, so check the payment's status there before
you pay again.

See [the complete payment examples](https://github.com/nanoodlecom/nanoodle-py/tree/main/examples/x402).

### Accountless image, start to finish

**Paid run.** The starter calls a text model to write a prompt and an image
model to illustrate it. Inspect the inputs and current model choices first.
If you want to pay for those requests, run the second command and review
each invoice.

```bash
nanoodle-py inspect noodle-graph.json
nanoodle-py run noodle-graph.json --input Text="a cozy ramen shop on a rainy night" --pay --out ./noodle-out
```

Open the path printed for `Image`. The file extension depends on the
returned media. This saved example shows one result from an earlier run.

![An earlier accountless run of the starter graph produced a bowl of ramen](https://raw.githubusercontent.com/nanoodlecom/nanoodle-py/main/docs/x402-image-output.jpg)

## Specs and testing

What all three executors must do is written down, and a shared set of cases checks it.

| Document | What is in it |
|---|---|
| [SPEC-format](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-format.md) | The file, all steps and their ports, share links |
| [SPEC-io](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-io.md) | Names and values of inputs, settings and outputs |
| [SPEC-engine](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-engine.md) | Order, failures, cost, requests, local media |
| [SPEC-motion-diff](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-motion-diff.md) | Motion plans and how Motion director edits one |
| [SPEC-report](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/SPEC-report.md) | Command line, report, error codes, differences between the languages |
| [report.schema.json](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/report.schema.json) | The report as a JSON Schema |
| [Conformance kit](https://github.com/nanoodlecom/nanoodle-py/blob/main/conformance/README.md) | The shared cases |

In a checkout, `python -m unittest discover -s tests -t .` runs the tests against a local
mock. No key is needed. `scripts/live-spot-check.py` is the one script that spends money.

## Docs

- [AGENTS.md](https://github.com/nanoodlecom/nanoodle-py/blob/main/AGENTS.md): change this package, for people and coding agents
- [DESIGN.md](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/DESIGN.md): library options, how a run works inside, how to add a step type
- [ESTIMATE.md](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/ESTIMATE.md): price forecasts
- [Agent skills](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/agent-skills.md)
- [Trace a sticker into SVG or extend a video twice](https://github.com/nanoodlecom/nanoodle-py/blob/main/docs/vector-and-video-workflows.md)

These files are also in the installed package. The last line of `nanoodle-py --help`
names their folder, and `AGENTS.md` is one folder above it.

## Publishing to PyPI

A new version in `pyproject.toml` and `src/nanoodle/__init__.py` on `main` is tested,
published to PyPI and tagged `v<version>` by CI. To publish a version that is already on
`main`, run the `Publish to PyPI` workflow from `main` and enter that version.

The workflow uploads with the token in the repository secret `PYPY_API_TOKEN`, in the
environment `pypi`.

## License

MIT, see [LICENSE](https://github.com/nanoodlecom/nanoodle-py/blob/main/LICENSE). Not affiliated with NanoGPT.
