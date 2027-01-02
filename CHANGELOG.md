# Changelog

## 0.29.3 (2027-01-02)

### Fixed
- Saved workflows using `wavespeed-ai/magixx` now send `magixx` to the video provider. Both names use the same validation and price estimates. The saved workflow stays unchanged.
- Changing the selected video model now wins over a stale MAGIXX name in the saved options or an incoming JSON wire. Other model overrides keep their existing behavior.
- When a writer chooses the video model, the executor looks up the catalog once before running the writer. A known MAGIXX step with no listing stops before a writer can spend money preparing options.

## 0.29.2 (2027-01-02)

### Fixed
- Game checks its four trained network inputs before making a paid request. A new wire replaces the saved network at the same input. Both Game and Train Network check locally available network data before an unrelated writer can start.
- Two-speaker avatars use the active speaker setting, including overrides from JSON and individual wires. Missing or incompatible voices stop a job before a paid request. LongCat 1.6 accepts recordings beyond 64 seconds and trims them to its billing limit.
- VEED Fabric 2.0 defaults to 720p. Version and resolution wires now take effect before the first paid step. An unsupported pair or a recording over the selected version’s limit stops the job.
- Avatar forecasts use the selected MagiHuman duration, the voice at 1080p for LTX 2.5, and the measured track for VibeMV. Fabric and PixVerse follow their selected versions and providers. Incompatible jobs and recordings outside published limits have no quote.
- LTX 2.5 edits use the source dimensions and the selected operation’s billing rule. Where the output size is unknown the estimate uses the highest applicable rate and marks it as a guess.
- MAGIXX now sends the intended text, starting frame, references, edit or extension. Check the prompt, seed, media and sound options before a writer or another paid step runs.
- Video steps stop before spending on inputs the model cannot take. Estimates leave these steps unpriced. PixVerse v7 uses the selected provider's rates and checks the media and UTF-8 prompt limit for fal.
- Source-video estimates account for measured clip lengths, reference totals, per-job rounding, output tiers, language, subtitle presets and sample counts. A minimum or an example clip no longer stands in for an unknown processing price. A strict estimate omits uncertain quotes.

## 0.29.1 (2027-01-02)

### Fixed
- A Train Network step could end with "the loop page failed: Promise was collected" in Chrome 151. The browser lost an answer of the page when it freed memory just before the delivery. The page now keeps it, as in nanoodle-js 0.43.2. Chromium 160 was not affected.

## 0.29.0 (2027-01-02)

### Added
- **Train Network** (`trainnet`), as in nanoodle-js 0.43.0. It trains a small neural network for a game: waves, flames, floors, creatures, heights. A chat model writes a program that makes examples, the step checks and improves it, and the network learns from 512 of them in Chromium on your own computer. The training costs nothing.
- Its `network` output goes into the new `trained`, `trained2`… inputs of Game. The Game model is told what the network shows and how to call it, and the finished game runs it offline. Other outputs are a small `preview` page, pictures, a `guide` and a `report`.
- `node-live` has `step`, `steps`, `examples`, `closeness`, `fight` and `training` while a network trains.

### Fixed
- With Pillow 13.1.0, which a new installation gets since 2027-01-02, PNG files with a palette lost their see-through parts.

## 0.28.3 (2027-01-02)

### Changed
- A graph with a Circuit, Case or Program step stops with `unknown-node-type` before anything is paid, as before. These steps are new in nanoodle-js 0.42.0 and run only there and on the website for now. The shared specs describe them.

## 0.28.2 (2027-01-02)

### Fixed
- Game, Draw 2D and Build 3D apply an edit that adds lines in two places and ends with blank lines past the end of the file. They often asked the repair model about such an edit, which cost a second request. The Patchling in the page they run is now 0.4.2.

## 0.28.1 (2027-01-02)

### Fixed
- Speech honors the selected format, speed range and voice instructions, including values from wires and `--set`. Qwen Audio 4 keeps an explicit MP3 choice when the model defaults to WAV.
- Long speech splits on the model's actual limits, including Qwen's double weight for Han characters and Kotoba's UTF-8 byte limit. If a saved input or a known wire cannot fit, the run stops before other steps send requests.
- Transcribe prepares local audio for Qwen Audio 4 ASR, splits long recordings and checks the language, output and minimum duration before upload. It refuses requests for timestamps or speakers on this model.
- Estimates follow the words sent in each request and the catalog's duration default. Transcription prices respect whole-second reservations and proportional billing, including the ten-second minimum on Scribe v3.
- A long file path no longer hides a silent video's missing audio stream. Mixing in a soundtrack works, and a damaged file with similar words in its name still fails.

## 0.28.0 (2027-01-02)

### Changed
- The delivery ParticleGAN takes Natural, Upbeat or Gentle as an input. Compare the same character, line and take with different deliveries. Captions and mouth movements follow each reading.
- The English spelling ParticleGAN gets 175 more pronunciations exactly right on 12,633 held-out words. Custom name readings still take precedence.

## 0.27.0 (2027-01-01)

### Changed
- Games with a Voice Network now use eleven conditional ParticleGANs, including pronunciation, timing, accent selection and sound refinement. The same speaker, line and take repeat consistently offline. Existing graphs and cast settings still work.

## 0.26.2 (2027-01-01)

### Changed
- Motion director places edits by the rules of Patchling 0.4.0. It accepts more diffs: mixed line endings, a blank line between two hunks, a hunk that starts with `@@ @@`. It now refuses an edit with a wrong end-of-file mark, a last hunk with too few lines when nothing closes the fence of the diff, and a few edits whose place is in doubt. The rules are in [SPEC-motion-diff](docs/SPEC-motion-diff.md).
- Patchling 0.4.0 now applies the edits of Game, Draw 2D and Build 3D. More edits with slightly wrong lines or old names fit at once, so fewer repairs need a second request. The small model for repairs may also answer with edit blocks.

### Fixed
- In Game, Draw 2D and Build 3D, an edit that is already in the page a few lines from its number no longer goes to a second copy of the same code. This includes an edit that only removes lines.
- When a part of an answer is in the page already, its lines now count for the line numbers of the parts below it. One of those could go to a wrong copy of the same line before.
- Several edit blocks in one fence, each with the name of the file, are now applied.
- A part that the end of the answer cuts off is no longer applied. The next repair request names it, without a request to the small model. This also goes for a part that belongs to another file, which was dropped without a word before.

## 0.26.1 (2027-01-01)

### Fixed
- Avatar and lip-sync estimates use the measured length of an uploaded recording even when a saved duration is missing or stale. An 8.15-second voice now counts as nine seconds before the model’s billing limits apply.
- Text steps keep the temperature within the limits the selected model declares for automatic routing. This includes the default value and settings supplied by a wire. When a saved number or `--set` override needs adjusting, the run reports the value it used and leaves the workflow unchanged.

## 0.26.0 (2027-01-01)

### Added
- A game can give a character four readings of a line. Pass `{ take: 2 }` to `prepare` and `say` to use the second reading. Each take has its own timing for captions and mouth movements.

### Changed
- Voice Network games use a new offline English model. The same four speakers can change rhythm and emphasis across repeated phrases. Existing cast assignments and voice wires still work.

## 0.25.3 (2027-01-01)

### Fixed
- In Game, Draw 2D and Build 3D, an edit that fits several places needs a clear line number or more context. Even a single ambiguous edit now gets one repair attempt before it is reported.
- Repeating a numbered change in the same reply no longer sends it to a second copy of the code. A change already visible at its numbered lines can stay in place when the rest of the reply is applied.

## 0.25.2 (2027-01-01)

### Fixed
- Game, Draw 2D and Build 3D keep more of a model’s edit. When one part of it does not fit, every other part that fits still goes in, also one without a line number.
- Line numbers now follow the parts of an edit that went in before. A part with the right number no longer lands in the same lines further up. When the same lines stand in several places and the number is not clearly nearest to one of them, the part is asked for once more instead of guessed.
- A part that the small model leaves out of its answer is named in the next repair request. Before, it was forgotten without a word.
- In a page with Windows line endings, the last line of a part keeps its own when the edit has them too.

## 0.25.1 (2027-01-01)

### Fixed
- Chat estimates honor the catalog’s `max_billable_prompt_tokens` limit on input charges. The full input still selects the context tier, and output charges and request fees are unchanged.

## 0.25.0 (2027-01-01)

### Added
- One Voice Network can give a Game up to four persistent characters. Set Cast to one assignment per line, such as `Pip = bright` and `Sol = deep`. Use `kitNetwork.voice("Pip")` for Pip’s speech, captions and mouth. Each character can speak or stop independently.
- Clear and Deep join Bright and Warm. A shared conditional ParticleGAN model speaks English locally. Existing games can keep using `kitNetwork.voice()`.

## 0.24.1 (2026-12-31)

### Fixed
- Lip Sync 3D now rejects saved arrays and objects for speech mode, expression and blink before starting paid work. A wire can still replace a stale setting.

## 0.24.0 (2026-12-31)

### Added
- **Voice Network** gives a Game an offline English voice. Connect `voicenet.network` to `game.voice` through the same Network input as Collision, Effects and Steering for spoken announcements or character dialogue. Pick Bright or Warm, delivery and pace. Set pronunciations for names and abbreviations. The game uses embedded ParticleGAN models and needs no speech service.
- **Lip Sync 3D** can prepare a fitted face for live dialogue in `game` mode. Wire the model to Game alongside Voice Network. Recording mode still follows one audio file.

### Changed
- **Effects Network** now draws individual particles from its learned ParticleGAN rows. Each event keeps its overall profile, count and forces. Replays are deterministic, though the individual sparks differ from earlier builds.

## 0.23.3 (2026-12-31)

### Fixed
- When Ctrl-C or SIGTERM stops FFmpeg before Python handles the signal, the run and the interrupted step now both report `cancelled`.

## 0.23.2 (2026-12-31)

### Fixed
- Seedance 2.6 estimates use the source clip’s length for extensions, edits and motion control. Extensions also bill the new segment. A missing source length or rate leaves the step unpriced.
- Seedance 2.6 and Flash reference mode now prices the video wired into Video Edit. An unknown duration, a clip over 30 seconds or extra reference videos leave the price unknown.
- Seedance 2.0 Turbo and Mini edits now bill source and output separately. Seedance 2.5 Flash enforces whole source seconds and each job’s duration limits.
- Seedance 2.5 Standard and Turbo edits now bill the sum of source and requested seconds. Fractional source lengths give an approximate price because the catalog provides no rounding rule.
- Estimates use the source length for 3D to Video, Background Remover Pro, Depth Pro 2, Kandinsky Video SR, DreamActor V2 and MAGI 2.5 edits. MAGI extensions bill only the added seconds after checking the source minimum.
- MP4 durations account for reordered video frames, avoiding an undercount when a clip crosses a billing boundary.

## 0.23.1 (2026-12-31)

### Fixed
- When a saved setting is an object or list, `--set` and library overrides now validate the replacement even if its text matches the old value’s string representation. Invalid overrides return `invalid-setting` before any request.

## 0.23.0 (2026-12-31)

### Added
- Collision Network, Effects Network and Steering Network make JSON recipes locally. Game accepts each on its own input and embeds the selected networks in the playable page.

## 0.22.1 (2026-12-31)

### Fixed
- Skeleton and Local Skeleton now reject inline media in fitting notes even when the address touches non-ASCII text. Their word and whitespace checks match the editor.
- Check fitting notes and clip selections before asking for a missing mesh.
- Moveset checks the playback speed before asking for a missing mesh. A connected value takes precedence over the saved speed.

## 0.22.0 (2026-12-31)

### Added
- **Local Skeleton** uses a compact model and Patchling in your browser. No key is required.
- **Skeleton** fits a standing GLB with one Patchling edit and shows the joints from two angles.
- Follow long gloves past the wrist, keep material seams together and repair damaged normals on generated meshes.
- Share one skin across compatible Build 3D solids and track the corners of flat boot soles as they roll.
- **Moveset** runs locally. It gives a fitted character 24 moves with eight variations each. Choose one take or export all 192 clips in one model. Wire the resulting GLB to Game.
- Game can blend Moveset clips locally, keeping boots above the floor and guiding arms around the character.
- One-shot clips from Moveset reach the last pose in Render 3D and Slice 3D. Game can select a few moves from a large library.
- Choose a different take for each clip in one **Moveset**. For example, `All, Walk@3, Kick@7` keeps the other 22 clips on the default take. Clip names stay the same for Game.

## 0.21.1 (2026-12-30)

- Resize / crop now keeps the position chosen in the editor with `focusX` and `focusY`. Older workflows still crop the center.
- Overlay video honors `fitInside` when a clip would extend beyond the frame. The default still allows clipping.
- Overlay video rounds half-pixel positions up on both axes, including when the top clip extends beyond the frame.
- The Composite images step respects each overlay's size, position and stack order, even with an empty optional upload. Use `--set` to edit individual layers by their picture number.
- The report schema accepts Document inputs and outputs. The conformance runner checks each JSON report against that schema.
- Keep output names in the same order as the other executors when a saved wire leads from a sticky note.
- Video edit lists a keyframe time once even when several saved wire names refer to it.
- Choice no longer asks callers for a selection that a wire already supplies.
- Video edit and Avatar accept `size`, `aspect` and `duration` through `--set`. Omitting them still leaves the choice to the source and model.

## 0.21.0 (2026-12-30)

### Changed
- **Art Director** edits plans for **Spell Forge** and **Living Worlds**. A missing target now selects Spell Forge. Invalid targets stop the workflow before a model request.
- For character models, add **Build 3D** explicitly. It uses a paid chat model. Workflows with the retired character generator stop before making requests.

## 0.20.0 (2026-12-29)

### Added
- **Creature Breeder**, **Spell Forge** and **Living Worlds** generate assets locally from seeds, settings and an optional palette image. Reuse a creature's DNA, animate a spell sheet with its layout or export an island as a GLB with a map.
- **Art Director** uses a single Patchling chat edit to turn a brief into a reusable design plan. Python checks settings, parent DNA, matching plan connections and spell sheet layouts before a paid request whenever their values are known.

## 0.19.0 (2026-12-29)

### Added
- **Game** gives the model named references, clip timing and compact previews. Large images keep their resolution in the playable file when space allows. Edits send the new art and a playtest, and repairs reuse the file descriptions. Inline media are restored locally after each patch.
- **Draw 2D** sprite sheets carry their clip layout. Wire a sheet to Game to use the animations by name, including in saved games.
- **Game** exposes local measurements in `window.artInfo`, including visible image bounds and colors, 3D bounds and clip times, audio markers and estimated activity, and changes between sampled video frames.
- **Draw 2D, Build 3D and Animated** share compact reference previews. Repairs keep the current result and the measurements they need. Inline media in editable drawing and model programs stay local.

## 0.18.0 (2026-12-29)

### Added
- **Face Rig** (`facerig`) uses one Patchling edit to place speech and expression controls on an uploaded or built GLB.
- **Lip Sync 3D** (`lipsync3d`) turns a voice into a one-shot morph animation locally. Edit timings, choose a ParticleGAN take and keep the original audio.
- **Game** accepts per-character facial controls and speech timed to an audio clock. The game runs with the assets locally. Its model sees the face interface, with no mesh, voice, trained weights or face screenshots.

## 0.17.0 (2026-12-29)

### New

- **Animated** (`animated`) adds a motion clip to an existing GLB. Describe the move, name the clip and choose its duration. A chat model edits keyframes with Patchling. The step checks the resulting motion and outputs the model, a preview, a pose sheet and a report. It preserves the mesh, materials, skin and existing clips.
- `loop` defaults to true. Turn it off for a motion that ends in a held pose. Render 3D videos play the newest Animated clip by default and honor its loop setting.

## 0.16.1 (2026-12-29)

### Fixed

- Game, Lettering and other Chromium steps can start even when the system temporary directory is too long for a Unix socket. The runner uses a short, private directory and removes it when the browser closes.
- On Linux the runner prefers the installed Chrome over a Playwright download so Game can use its sandbox. An explicit `NANOODLE_CHROME` path still wins and is checked before model calls.

## 0.16.0 (2026-12-28)

### New

- **Transition image** (`transitionimage`) offers Particle morph and Ink transition under one `effect` setting. Existing `particlemorph` and `inktransition` workflows keep their effect, connections and output names. Motion director targets the selected effect.
- **Transition video** (`transitionvideo`) joins two clips with a crossfade or a wipe in any of four directions. `duration` sets the overlap in seconds. Sound fades across the join. If the sound starts before the first picture or ends after the last, the video holds that picture. The step runs locally with FFmpeg.
- **Motion director** (`motiondirector`) edits an animation or transition plan with
  one chat request. Set `target` to `animate2d`, `particlemorph` or `inktransition`.
  Only an omitted target defaults to `animate2d`. Runs and cost estimates reject
  blank, null and unrecognized targets. Python checks the starting plan and rejects
  files in text inputs before spending. It also stops before the chat request if
  an animation would use the entire plan as a single setting such as size or path.
  It applies the reply in memory and validates the result. If the reply cannot be used,
  the step reports `empty-result` with its cost and makes no further requests.
- **Animate 2D** (`animate2d`) moves a cutout or a Draw 2D sprite sheet along a path.
  Set `path`, `size` and `travel` directly. A partial plan replaces just the controls
  it names. A plan from Motion director replaces all three.
- **Particle backdrop** (`particles`) renders a loop of moving lights.
- **Particle morph** turns a picture into particles that form a
  word or another picture. Use `morphFit` set to `auto` to center both visible subjects,
  or keep `original` for existing artwork. **Ink transition** reveals a second
  picture along a spreading ink edge. Both accept a partial plan on `plan`.
  These animations use the editor’s drawing code, Chromium and FFmpeg
  to make silent MP4s.

### Changed

- Runs look up public model lists when a saved setting needs the model’s supported
  options. The lookup sends no API key. Inspection and cost estimates stay offline.
- Video requests and estimates use the sound switch spelling the model accepts.
  A wired options object can choose a different video job. Preflight rejects an
  input only when none of the possible jobs take it.
- Saved image shapes, MOSS LoRAs and Texture maker v3 recipes now follow the editor.
- Known invalid numbers, colors, JSON, links and timeouts on wires stop the run
  before paid work. Wire errors identify the affected nodes and suggest a fix.
  Very deeply nested JSON is rejected and a one-character speech limit keeps
  an emoji intact.

## 0.14.0 (2026-12-27)

### New
- **New step `overlayvideo`**: lays one video over another, such as a cutout or a small picture in a corner. It has the inputs `video` and `top`. `place` or `x` and `y` say where the upper one goes, `scale` how wide it is in percent, `start` when it appears, `ending` whether its last picture stays, it starts again or it goes away, and `sound` which of the two is heard. Clear parts of a WebM or MOV let the lower video through. It is free and runs with FFmpeg. The same videos and settings always give the same file.
- A text on a wire can set `scale`, `x`, `y` and `start` of that step. `30%` counts as 30 there.
- **Words at a place of their own.** `lettering` and `vlettering` have the settings `x` and `y`: where the middle of the words goes, in percent of the picture. 0 is the left or top edge, 100 the right or bottom one. The words stay whole, and beside an edge they get smaller or take more lines. A text on a wire can set both, `30` or `30%`. In a film `y` takes over from `place`. Without them the pictures and films are the same as before.
- **More models make a portrait talk.** `lipsync` works with models that also make plain clips: Seedance 2.6, HappyWan and P-Video 2 Pro. It always asks them for that job, sends no length and no shape, and refuses a sound that is too long for it. Such a step used to get a plain clip when the mode was not saved.
- **New lips for a clip.** `vedit` with the mode `lipsync` gives the people in a clip new lips for the sound at `audio` (P-Video 2 Pro). The run used to be refused.
- **A list of shots in place of the prompt.** Models that take either one, such as Kling 3.0 Turbo, get the list from `multi_prompt` alone. `tvideo` then needs no prompt. The durations of the shots set the length of the clip, and a sum that the model does not make is refused before anything is paid.
- **Several keyframes, each with its time.** `vedit` has `keyframe2`, `keyframe3` and so on, with the settings `keyframeTime2` and `keyframeTime3`, for LTX-2.5 Shot Edit. Two at the same time, a later one without a time, and that model without any are refused.
- **Pictures in the middle.** `ivideo` has `middle1`, `middle2` and so on, for the pictures between the first and the last one (Kling 4.0).
- **A film from a 3D layout.** `vedit` with the mode `layout-to-render` gives the video of a 3D scene the look of the picture at `look` (LTX-2.5 Upscale).
- **Background music.** `tvideo` and `vedit` have the port `background_music` for models that load music from a link (Copycat).
- **A picture or a video for Music.** `music` has the inputs `image` and `video`, for models whose entry in the catalog names a key for one: Lyria 3.5 takes a picture and Mirelo SFX 2.0 a video. Only a public `https` link will do. A file, a picture that an earlier step draws, and a model that takes none are refused before anything is paid.
- **Text wires reach the settings of about 160 more picture models**, which the catalog leaves out: steps, guidance, styles, file formats, upscale factors, reasoning and more. A wired model also keeps those of the saved settings that it has. A run without such wires sends what it sent before.
- **All pictures of a step go to more steps.** A wire from `images` brings the whole list to `composite`, `game`, `draw2d`, `build3d`, to the references and the middle pictures of a video step, and to a `model3d` model that takes several pictures and names no sides, as views of one object. So one wire is enough for a `composite`. What is over the limit of the model is left out with the notice `input-dropped`.
- **A 3D file that the next step cannot read is refused before anything is paid.** The kind of the file in a 3D input is read from its first bytes, its name, its type or its link, and the message says what the step takes: an STL is no use to `tripo3d/smart-segment/model`, and Render 3D opens GLB and glTF. A file of an unknown kind still goes out. A file for a Tripo model is refused too, because these models open only a public link.
- **The estimate knows more prices**: those of all these jobs, of models with a price for each mode, and of the picture settings that the catalog leaves out. Max mode doubles the price of `flux-kontext`, and HD detail makes a Midjourney picture cost half as much again. Where nobody says how much more a setting costs, the price is a guess. Bria Upscale Exact is priced by the size of its result, and version `2.7-pro` of Riverflow by its own list. Every picture of a list counts, and so does the length of a sound for a video.

### Changed
- **Drawings in Chromium take turns.** `lettering`, `qr` in a decorated look and Texture maker pictures are drawn one at a time in a process, and the two minutes count from the turn of a step. Several at once could all run out of time on a computer without a graphics chip.
- **`game`, `draw2d` and `build3d` are refused before anything is paid when Chromium cannot start its sandbox.** Only a start tells, so it is started once before the run and closed again.
- A `draw2d` step whose wired `drawing` is a file without a script is refused before anything is paid.
- VP9 without a named matrix is read as BT.601 at any size, as a browser does. It used to be BT.709 from 720 lines on.
- **More graphs that are sure to fail are refused before anything is paid.** Two wires that always bring two values into one input are now found also when a text that nobody knows yet opens both steps at `runIf`, when other parts of the workflow hold more than 8 yes-or-no answers, and when there are more than 8 before the step itself and the two wires always bring something.
- **A known text that is no use to its step stops the run before anything is paid**: a blank one for a prompt, and words where a picture, sound, clip or 3D file belongs. The step used to fail at its turn, after others were paid for.
- **More files are refused before the run where only a public link will do.** The run now looks through a Decide at the pictures that it can hand on, at the text that a wire brings to an input step or to the `start` of a Trim video, and past one that was left empty. When several wires can bring the file, the best of them counts. A picture that Image, Edit or Inpaint makes is refused as the `background` of `vedit`. Models of Recraft can answer with a link, so they start.
- **More than one picture for a 3D model that is not in `catalog`**: the run asks NanoGPT for its public list of 3D models, which is free, and sends all of them under the names of that model. The same goes for a picture at `reference`. When the list does not come, the run is refused before anything is paid. It used to send the first picture and pay for a result without the others.
- **A `lipsync` step with one of the models that also make plain clips, new lips, a 3D layout and a list of shots need the entry of the model.** Without `catalog` the run asks NanoGPT for its public list of video models, which is free. When the list does not come, the run is refused: the model would make a plain clip at full price.
- **A setting of a 3D model that only counts beside another one** goes out with it alone, such as the animations of a model without its rig. When it was set, the notice `setting-dropped` names it, and the estimate leaves it out.
- `wf.inputs` and `inspect` list the prompt of a `model3d` step as required until a picture or a 3D file is wired, and `wf.settings` has a time for each wired keyframe.
- **A cutout that is sure to be a JPEG is refused before anything is paid**, when a Mask step goes by its see-through parts.
- A custom endpoint takes any text at `image`, `audio` and `video`, because a server of your own can know a file by a name. It used to be refused. It gets a wire from `images` as a list also when there is one picture in it.
- A model with a place for each picture, such as `google/virtual-try-on`, takes the first picture of a list in each place. The run used to stop after the pictures were paid for.
- `composite` with fewer than two pictures says “Connect at least two pictures.”, and a `model3d` step without the 3D file that it needs “Connect a 3D file first.”
- The conversion of `ideogram/vector` counts as 0.625 of the listed price, no longer as $0.17.
- A picture for Bria Upscale Exact is made smaller when more than its 72 megapixels would come out. The factor of an upscaler counts by the size that goes out, no longer by the saved one.
- A `model3d` step whose model comes on a wire runs without the picture or the prompt that only the saved model needs.
- When a mode belongs to another step, the message names that step.
- The progress event `node-run-id` also comes for a job of an earlier run that a step goes on with.
- The estimate for `ideogram/v4.6` follows the size of the picture on `inpaint`, and on `edit` at size `auto`: more than 2048 × 2048 pixels cost twice as much.
- For `ideogram/v4.5/edit`, `ideogram/v4.6` and `bria/fibo-2`, `inpaint` sends no size and no shape, and warns when one is saved. The result has the size of the picture.

### Fixed
- **A sound is as long as its bytes say.** An MP3 with the silence that its encoder added, and an M4A or MP4 with a start or an end that is cut off, had a few hundredths of a second too much. So a recording of exactly 15 minutes went out in two parts, which can cost more, and a cut had silence at its end. A sound that begins later than its clip is cut at the right place.
- The length of a bare AAC file is right. It used to be a guess from its size.
- A sound file that is made to be slow to read no longer holds up a run.
- A web address with a host of thousands of letters or digits no longer holds up a run for minutes or ends it with a Python error. It counts as no address.
- A recording that is served without a real type, such as `application/octet-stream`, is sent under the type that its first bytes show, and the estimate counts its parts like the run.
- A part of a recording for which the model sends no text at all is empty, without the notice that the names of the speakers are missing.
- A step that draws in Chromium no longer fails when a network of the computer comes or goes at that moment, such as that of a container.
- The report and `result.nodes` have the working time, `ms`, of a step that failed, was skipped after a failure or closed its gate. It used to be `null`.
- **Inpaint works with `ideogram/v4.5/edit`, `ideogram/v4.6` and `bria/fibo-2`.** They read the mask under another name than the one that it was sent under. The two Ideogram models change what is black in the mask, and the step turns it round for them.
- A file of a 3D job whose link has no scheme, such as `//files.example/a.png`, is no longer left out.
- A link in the answer of a 3D job or a custom endpoint that is a number or an object counts as none, so the next place is read, or the step fails with `empty-result` and its price. The step used to be `done`, and then saving failed.
- `splitsong` fails with `empty-result` when the finished job has no sound that can be used. It used to end as `done` without an output or a notice.
- The chat answer of a custom endpoint is read when it is a list of plain texts. It used to be empty.
- **No old picture goes out beside a new character.** A picture that is wired to `image` of a `vedit` that puts it into the clip now replaces every picture saved in `modelOpts`, whichever of the five names it has.
- When a wire names another model for a `model3d` step, the settings of the saved one stay behind. They used to go out with a request that is paid for. When it names another video model, the step no longer asks it for a job that the step cannot do.
- **A picture, sound or clip that is wired into a setting is refused**, before the run when an input step holds it. Its base64 could name a shape such as `7x3` by chance. The same text wired twice into one setting is checked before anything is paid.
- The longest sound that a model takes for a portrait that talks counts in every video step that sends it one, not only in `lipsync`.
- A wire from `picture3` of a step that is sure to make two pictures is refused before anything is paid also when a known text sets the number and a failure of that step skips it.
- A graph is no longer refused because the `text` of a branching Decide at `runIf` was taken for empty.
- An Image input that is wired to `images` gets the first picture, not the whole list, and so does an input that reads text.
- A list of shots or elements with a long run of blanks in it, as a model sometimes writes, is read at once.
- The estimate of an animated GIF is a guess. It used to be shown as the price of one still picture. The estimate of a cut is certain when a known text sets its start or length.

## 0.13.0 (2026-12-26)

### New
- **"Run only if".** Almost every step has a new input port, `runIf`. A wire into it decides whether the step runs, and nothing else. The `yes` or `no` of a branching Decide or a Compare opens it for that answer. Any other wire opens it when something comes: a text that is not blank, or a file. Several wires are fine, and one open one is enough. A step that does not run costs nothing and is skipped with the reason `branch`. The progress event then has `by_run_if: True`.
- **New step `compare`**: yes or no without a model. It reads the one number in a text and says whether it is at least, at most or equal to yours, or looks for a word. The text goes on through `yes` or `no`, as from a branching Decide. It is free. One that is sure to fail is refused before anything is paid.
- **A text on a wire turns a switch**: the switches among the options of a model, `instrumental` of `music` and `showThinking` of `llm`. `yes`, `on`, `true` and `1` are on, `no`, `off`, `false` and `0` are off, a blank text leaves the saved value, and anything else stops the step. The `yes` or `no` of a step cannot turn one, because it brings the text that was judged. Such a graph is refused before anything is paid.
- **A model that needs an input which the step has no port for is refused before anything is paid**, when the catalog has it: a talking picture on Image→Video needs a sound, an upscaler on Generate image needs a picture. The message names the step to use.
- **A 3D model without GLB is asked for glTF** when Render 3D or Slice 3D opens its file. When a model makes only FBX, 3MF, SPLAT or PLY and the next step cannot open that, the step runs with the new notice `file-not-opened`.
- **An `https` link that a text brings to the `model` port of a 3D step is the 3D file**, and no longer the name of a model.
- Some `edit` models need no instruction, such as upscalers and `bria/remove-background-guided`. The models that take none are known without a catalog too.
- **Every picture of a set has an output of its own.** `image`, `edit` and `inpaint` have the outputs `picture1` to `picture99` beside `image` and `images`. A wire from a picture that the step is not set to make stops the run before anything is paid, and one from a picture that the model did not make fails the step that waits for it.
- **`edit` and `inpaint` make variations**, as `image` does. The new setting `variations` is held to what the model makes, takes a wire, and counts in the estimate.
- **Lettering has a see-through ground and other shapes.** `backing: transparent` gives a PNG of the words and their shadow alone. `shape: background` gives the picture the shape of the wired background, up to 2048 pixels.
- **A QR code can be made of anything.** `codeTexture`, `codeColor`, `backTexture` and `backColor` change the code and what is behind it, and a picture wired to `material` or `background` takes their place. Colors that a camera could not tell apart are moved apart, with the notice `qr-colors`. So is a light code on a dark ground.
- **A text on a wire can set options that the catalog leaves out**: `quality` and `background` of the GPT Image models, and the conversion of `ideogram/vector` into lines. The estimate knows the price of that conversion.
- **FLUX.3 Klein takes a LoRA on `edit` too.** The estimate is then a guess, because no list says what a LoRA adds.
- **Long recordings are transcribed.** `transcribe` cuts a recording that its model does not take whole where it is quiet, sends the parts one after another, and makes one text, one list of times, one file of subtitles or one list of speakers of them. An hour takes 5 requests with models that read Opus and 37 with others. It used to be refused.
- **Long texts are spoken.** `tts` cuts a text that is over the limit of its model at the end of a sentence, and joins the sounds. It used to be cut off with an entry in `prompt_trims`.
- **A paid part is never bought twice.** When a part of a recording or a text fails, or the run is stopped, the parts before it are kept. The command line keeps them in `unfinished-parts` in `--out`, with the new warning `parts-kept`, and a library in memory or in a `PartsFolder`, with the new option `parts`.
- **The Split song step runs.** `splitsong` takes a song by link apart into `vocals`, `drums`, `bass`, `guitar`, `piano` and `other`.
- **The Sound for video step runs.** `videosound` gives a clip by link the sound that you describe, as `video` and as `audio`.
- **`Elevenlabs-STT` gives times and subtitles**, although its entry in the catalog lists only JSON.
- The estimate knows how long a sound or a clip in the graph is and how long a cut will be, prices the new steps, and says in `requests`, `requests_at_most` and `note` how many requests a long text or recording takes.

### Changed
- **A wire into `temperature` of `llm` and into `width` and `height` of `resize` reads its text as a person would**, like the other settings: `about 1.5` is 1.5, and `800 px` is 800. A number outside the limits is moved into them. It used to fail the step. A chat model with a temperature of its own ignores the wire.
- **A wire into `instrumental` needs the list of sound models**, which a run without `catalog` asks for, as for the other settings of a song. Another word than yes or no used to count as no, and now stops the step.
- **The number in a text on a wire can start with its point or comma, and a minus can be the real one or a short dash**: `.5` is 0.5, and `−5` and `–5` are -5. They used to be 5.
- When a wire names a chat model with a temperature of its own, the saved temperature is left out.
- **A wired file that the model does not take stops the run before anything is paid.** It used to be left out with the notice `input-dropped`, and the rest was paid for. That goes for a reference, an end frame, a character, a background and a keyframe of a video step, for more of them or more pictures of an `edit` than the model takes, and for a 3D file for a model that builds from scratch. A portrait for an avatar model that needs none is now left out with that notice. It used to stop the run.
- **A saved mode of another step stops the run**, such as `extend` on Text→Video. The model would make a plain clip instead. A saved `task` of `edit` or `extend` is left out there.
- **A file for an input that takes only a public link is refused before the run**, also when a step such as Resize or Mix audio is sure to make one, or a Speech step that joins the parts of a long text. A saved link to your own network counts as a file here. `minimax/music-cover` takes only a link too.
- **A text that brings a link to your own network to a paid step is refused before the run.** The step used to fail, after others were paid for.
- A video model that puts a person into a clip is refused without a picture of that person, and Meshy N1 without a picture.
- An `extend-song` model is refused without lyrics, and so is any song model that needs them on a Speech step.
- A wired sound also turns on the switch that its description asks for: `reference_audios` of `vidu-q4` sets `generate_audio`.
- When an earlier step still writes an option of the model, the run is refused only when every choice of that option would fail.
- An optional `text` that is blank counts as no wire, as an optional input without a file does.
- A step that is wired to the video of a Sprite stack render without a turntable says how to get one.
- The estimate of a `lipsync` step with two voices takes the longer one, and both only when `order` lets them take turns. It stays a guess.
- A download that is refused because the file is gone says that its link may have expired.
- **An empty required input no longer stops the run when its step may not run**, for example a blank prompt on one side of a Decide. If that side is chosen, the step fails then, and sends nothing.
- **`trim` and `extractaudio` keep the full sound**, whatever they are wired to: the rate of the source, and up to two channels. A step that sends the cut makes a smaller copy for its request. A cut of more than 256 MiB is mono, with the new notice `sound-reduced`.
- **Several sounds in one request share the room.** `remix`, `tvideo`, `ivideo`, `vedit` and `endpoint` send the best copies that fit together, next to their pictures, with the notice `sound-reduced`. Such a run used to be refused.
- **`vframes` keeps the see-through parts of a clip.** Such a picture is a PNG, or a WebP when it is very large. It used to be a JPEG with the parts painted. That needs an ffmpeg with `libvpx` for VP8 and VP9. All other pictures are JPEG as before.
- **A cutout works as a mask for `inpaint`.** A picture with see-through parts and colors is painted over in its shape. Its dark parts used to be kept.
- A run with `variations` above 1, or with a wire from `picture2` or later, asks NanoGPT for its public list of image models first when `catalog` does not have the model. That is free.
- The estimate of a GPT Image model is a guess when its `quality` is above the default, and exact at every other one.
- A run with a `tts` text of more than 200 characters or a large recording asks NanoGPT for its public list of audio models when `catalog` does not have the model. That is free.
- **A sound that is longer than a video model takes is refused** when the catalog names the limit. It is not sent, and a file in the graph stops the run before anything is paid. `lipsync` used to send it, and cut it when the provider named a limit. It still does that for a model whose entry says nothing.

### Fixed
- A cut of an MP3 or an M4A begins with its sound. The first moments, up to a tenth of a second, were silent.
- The sound of a WebM clip that is cut from its start is complete. Its first 20 ms were missing.
- `combine` keeps the level of a clip whose sound has one channel. It was 3 dB quieter than the others.
- A wire from `images` into an Image input hands on the first picture. The step used to fail.
- `--input prompt=…` no longer picks one of several steps with a `prompt` because only that one also calls it "Prompt". It is refused as ambiguous, as in JavaScript.
- **A link is opened at the host that was checked.** Python reads `http://a.example\@192.168.1.2/` as an address on your own network, and a browser as one on `a.example`. The check read it like a browser, so an answer of a custom endpoint or a model could make the library open such an address.
- **The key of a custom endpoint is never in an error message.** With a proxy, a key with a line break was. A key that cannot be sent is refused before the request, with the code `network`.
- A half emoji in the id of a sound model no longer loses the finished sound that was paid for.
- The type of a sound that the graph holds cannot add headers or fields to the upload of `transcribe`.
- A result whose link is spelled `https:/host/file` is no longer lost after it was paid for.
- A workflow with more than 300 lists or objects inside each other is refused with `invalid-json`. Some of them ended in a Python traceback.

## 0.12.0 (2026-12-26)

### New
- **The Document input runs.** `dupload` takes a PDF, or a `.txt`, `.md` or `.csv` file, from the graph, from `--input Document=@report.pdf` or from `media_from_file("report.pdf")`. Its output `document` goes into the new port `document` of an LLM step: a PDF as a file, the words of a text file under the prompt. Its output `text` goes anywhere that takes text. A file that cannot be read or is too large, a PDF whose text is wired, a model that cannot read documents, and a request that would be over the limit are refused before anything is paid.
- **The Split text step runs.** `split` takes fields out of a JSON answer, or lines out of a list, and has one output for each name. It is free. A step that is sure to fail is refused before anything is paid, and so is a wire from a name that the step does not have.
- `media_from_file()` also gives the `name` of the file. `{"data": ..., "name": ...}` works for a document that is in memory.
- Saved files can end in `.pdf`, `.md` and `.csv`.
- **A text on a wire can set a length, a size, a shape, a voice or an option of the model**, as in the editor. An LLM that answers `about 8 seconds` makes a clip of 8 seconds, and `portrait` takes the upright size that the model lists. A picture or video step has a new port for each option of its model, `modelOpts.<key>`, such as `modelOpts.quality`. A text that fits nothing stops the step before its request, and the message lists the choices. When a Text, a Choice or a Document input holds the text, the whole run is refused before anything is paid.
- **`tts` can copy the voice of a recording**, wired to its new port `audio`. Models that open the recording themselves need a public link. For the others the file goes along, at most its first 30 seconds. A model that cannot copy a voice is refused before anything is paid, and so is F5 without a recording.
- The estimate prices the model, length, size or option that a wired Text, Choice or Document input sets. Such a price stays a guess.

### Changed
- **A wire into a setting such as `size`, `duration` or `voice` no longer passes its text on as it is.** It becomes a value that the model offers, or stops the step. A number outside the limits is moved into them. To know what the model offers, a run without `catalog` asks NanoGPT for its public list of models first, without the key. That is free. A graph without such a wire asks for nothing.
- **A video model that needs a price quote is refused before anything is paid.** The provider rejects it without the token. A token that is saved in `modelOpts` still goes out.
- `vframes` with a time range takes the pictures of a WebM as a browser shows them at `startSec` and each `gap` after it. Those of an MP4 are counted as before.
- When a wire names the model, an automatic shape stays automatic, also when another wire sets the shape.
- **A model that a wired Text, Choice or Document input names is checked before anything is paid**, like one that is saved in the step. A picture for a chat model that cannot see used to stop the run only after the steps before it were paid.
- **When a wire names another model for a video step, options that this model does not have are left out**, and the others get a value that it lists, as in the editor.

### Fixed
- A text that a branching Decide or a Split text step brings to the `model` of a 3D step picks the model. It used to be taken for a mesh, and the step failed after the Decide was paid for.
- A graph file with a very long damaged `data:` URL no longer keeps the check before the run busy for minutes.
- **A time limit that a Text brings to `split`, `dupload` or `vlettering` is checked before anything is paid.**
- A saved setting of these steps below a wire that brings nothing is read as it is without the wire, so `Empty` counts as `empty`.
- Odd values in a list of models, such as a default that is a number, no longer end a run with an error of the language.

## 0.11.0 (2026-12-26)

### New
- **The Lettering step runs.** `lettering` cuts words from cloth or from a wired picture and sews them onto cloth or another picture. It is free and local, and needs the extra `render3d` and Chromium like `render3d`. Its pictures are the editor's, because the editor's own module draws them.
- **The Video lettering step runs.** `vlettering` makes a film of your words, alone or over a wired clip or picture, with all 22 finishes and with the beat of a wired song. It is free and local, and needs the extra `render3d`, Chromium and ffmpeg. The pictures are the editor's, because its own modules draw them. Blank words, an unknown finish and words that start after the end are refused before anything is paid. It draws without a graphics chip, which takes time: 5 seconds of cloth letters 10 to 20 seconds, of glowing ones 40 seconds to 2 minutes.
- **The Mask step runs.** `mask` makes a black and white picture for `inpaint` out of a cutout or by brightness, can swap it, and grows or shrinks the white. It is free and needs no other program.
- **The QR code step runs.** `qr` makes a code out of a link or a text, alone or on a picture. The look `plain` needs no other program. The others are the editor's and need the extra `render3d` and Chromium. A text that is too long, or a picture that is known to be too small, is refused before anything is paid.
- **The Mix audio step runs.** `mixaudio` adds several sounds up, together or one after the other, each with its own volume and start. It needs ffmpeg.
- **The Trim video step runs.** `trimvideo` cuts a part out of a clip and makes it small enough for a request, or as large as you say. The same settings give the same bytes every time, so a paid step after it finds a job it already started. It needs ffmpeg with an H.264 encoder.
- **The Game step runs.** `game` asks a chat model for a whole browser game, plays it in a local Chromium, shows the model what went wrong and applies its repairs. It gives one HTML file, pictures of the start, the map and the characters, and a report. A wired or saved game is changed instead. When Chromium ends in the middle, no more repairs are paid for, and you get what is there so far. Pictures, sounds, videos and GLB models can be wired in. It needs the extra `render3d` and Chromium, and ffmpeg for videos.
- **The Draw 2D and Build 3D steps run.** `draw2d` gives a see-through picture, a sprite sheet and its layout, `build3d` a GLB with parts and animations. A chat model writes both as code, sees its own work and improves it.
- What a model wrote for these three steps runs in Chromium's sandbox, without network, in a fresh profile each time. Where that sandbox cannot start, the step ends before it asks its model. `NANOODLE_CHROME_NO_SANDBOX=1` allows it without, for a container of its own.
- `on_progress` gets a new event, `node-live`, from these three steps while the model writes: the stage, the round, what is written so far and a small picture. The command line shows it in a line.
- **An image input can hold a Texture maker recipe in place of a picture.** Such a graph used to end with `missing-input`, for example one from a share link, which carries only the recipe. Now the step draws the picture when it runs. That is free, needs Chromium, and happens once for equal recipes in one run. A saved picture, `inputs` and a wire win over the recipe. `wf.inputs` and `inspect` show the recipe as the input's default, which is then a dict.
- **An SVG works in `resize`, `composite`, `depthshift` and every step that sends a picture to a model.** It is drawn by Chromium, as in the editor, which needs the extra `render3d`. Scripts in it do not run, and nothing is fetched for it.
- **`composite` can lay pictures on the first one**, with the new `layout` `layer` and the settings `scale`, `x` and `y` in percent.
- **`soundtrack` can keep the video's own sound** and add the new one to it, with `keepSound`, `videoVolume` and `audioVolume`.
- **An Image, Audio or Video input can hold a public link** in its field `url`. It counts when there is no file, goes out as it is, and local steps download it. It has to start with `https://`. A link to your own computer or network is refused, however it is written.
- `mupload` takes a public `https` link in `url` when no file is uploaded.
- **`matchSource: true` on `edit` and `inpaint` keeps the shape of the source picture.** The model gets its automatic shape, or else the listed one that is nearest to the picture.
- **An LLM and a Decide step get every picture of a list wired from `images`.** They used to see only the first.
- **A video can be wired into an LLM step.** An `https` link goes out as it is, any other clip inline, up to about 4 MB. With `catalog`, a model that cannot watch video is refused before anything is paid.
- The estimate covers Topaz upscalers and restorers, MoGe 3D models and web searches. When the size of a picture is not known, it is the least that the run can cost, and a guess.
- **Transcribe takes a public `https` link to a recording**, wired or in its new field `url`. It goes to the model as a link, so it can be longer than an upload allows. If the provider refuses the link, the file is uploaded once instead.
- **Transcribe works with models that answer later**, also when you pay per run without an account. The job is followed until it is done and is never submitted twice.
- **Transcribe has a new setting, `output`**: the text, lines with times, subtitles (`srt`) or speakers.
- **Remix sends the track as a link to models that list `audio_url`**, together with `music_mode`, `strength` and the part to repaint. Where only a link works, a local file or the result of `trim` or `extractaudio` is refused before anything is paid.
- **A finished 3D job counts when it returns any 3D file, picture or report.** A new output of `model3d`, `text`, holds the report.
- **The views of a 3D model go out with their sides on models that name them**, and work together with a 3D file on models that allow it.
- `model3d` has a new input, `reference`, for a texture, style or mask picture.
- When a step follows that opens the 3D model, such as `render3d`, `slice-3d` or `game`, it is asked for as GLB if the model offers that.
- **Video steps take every extra input that the model lists**: end frames, reference pictures, clips and sounds, a sound for the lips, a second voice, presenter and guest, and lists of shots, elements or keyframes. Each goes out under the name that the model's catalog entry uses, up to the number the model takes. What is left out is listed as a warning. A wire wins over a value that is saved for the same thing in `modelOpts`.
- **More settings that only some models take reach the model, as in the editor.** Pictures send `negativePrompt`, `steps`, `guidance` and `promptExpansion` beside `aspect`. Video and Music send `num_samples`. A video model with one list of sizes, such as PixVerse v5 or Pika 2.2, gets a `size`. It used to get an `aspect_ratio` that it does not know, and made its default shape. Most need the model catalog. `wf.settings` and `inspect` list them, and `settings`, `--set` and wires can change them. On `edit` and `inpaint` that holds for `aspect` only, and the others go out as saved.
- **Every setting that the model does not get as chosen is reported** in `result.notices`, and in `warnings` of the report, with the code `setting-dropped`. In 0.10.1 only a language was. The message names the setting and the model.
- A setting that does something only while another one has a certain value says so in `when`, in `wf.settings` and in `inspect`.
- Settings have a new kind, `color`: six hexadecimal digits, with or without `#`.
- `catalog` takes a sixth list, `decision`. A Decide step reads its picture limits there first, then under `chat`, and the estimate finds its price there. A text-only model in that list is refused before anything is paid.

### Changed
- **An Image step asks for as many pictures as its model always makes**, such as the four of Midjourney. It used to ask for one, and four were made and billed. This needs the model catalog.
- When the provider refuses a request, the message gives its reason in full. It used to be the start of the JSON around it.
- A saved file without any content is refused before anything is paid. It used to go out to the model.
- A Choice whose options arrive by wire is listed as optional and without options, because they are not known yet. The options saved in it used to be listed, although they do not count.
- **A download that starts at a public address no longer follows a redirect to your own computer or network.** It follows at most 20 redirects, and ends with the code `download`.
- A file for an Audio or Video input that is too large for a request is refused before the run in every workflow with a paid step, unless it goes only to steps that do not send it as it is: Trim audio, Mix audio, Trim video, Extract audio, Video → frames, Video lettering and Game. Only a file that went straight to a paid step was refused before. The message names the step that helps.
- A local step that gets a web page, a message or nothing from the link of a picture, sound or video ends with `download` and the link. It used to say that the file could not be read.
- **Everything that a step returned is saved, not only its main output.** A run used to pay for four variations and keep one. The other pictures, the matte, cutout and maps that come with a video or 3D model, the layout and preview of `slice-3d`, the picture and scores of `decide` and the layer notes of `edit` are now in `extraOutputs`, and with `--save-step` in `stepFiles`. One that cannot be saved fails the run with `output-save-failed` and its link.
- **The type of a hosted file is known once it was read.** `MediaRef.mime` of a 3D result is `None` until `bytes()` or `save()`. It used to be `model/gltf-binary` whatever the file was. `suggested_extension()` goes by the ending of the link until then.
- An LLM step with a wired sound or clip is a guess in the estimate, because it is billed by its length. With `strict` it is `unpriced`.
- **With a catalog, a value that the model does not offer goes out as one that it does**, as in the editor. For a video that is the default, for a number of samples and for the length of Music and Remix the nearest one. It used to go out as it was, `fps` too. A blank `resolution` or `fps` of a video goes out as the default. The size and the `aspect` of a picture become the first one that the model offers, `aspect` also when it is blank, and a `reasoningEffort` becomes the model's own default, `medium` or the first one offered. It never becomes `none`: such a model decides for itself.
- **The step's own `fps` and picture `aspect` win over a copy in `modelOpts`**, as its length and resolution did before. In 0.10.1 the copy won. A warning names a copy that is not used.
- **With Show thinking, the model's thoughts are beside the answer**: in `result.nodes[id].out["thinking"]` in the library, and in `nodes.<id>.thinking` in the JSON report. The text is the answer alone, so the next step no longer gets the thoughts.
- **A branching Decide without text to pass on only says whether the next step runs.** A prompt that is typed there is no longer replaced by the word yes or no.
- An optional Text step that is left empty no longer blanks the field it is wired to.
- **When a wire names another model for an LLM, Image, Edit or Inpaint step, settings that this model does not have are left out.** Its size and aspect are held to the lists of the new model, and an effort that it does not list is left to it.
- **A link to your own computer or network is opened for a step at NanoGPT, which gets the file itself**, when you put it into an input step, or when it comes from a custom endpoint that is on your computer or network too. When the file cannot be read, the step stops before it is paid for. Such a link from any other custom endpoint is never opened: a graph from a stranger could otherwise read a camera or a server on your network.
- A graph in which two wires always compete for one input is refused before anything is paid, also when a branching Decide is one of them and no answer leaves a single wire.
- A list that is saved as the picked option of a Choice stops the run before anything is paid.
- Speech sends its `language` without a catalog too, to the model families that are known to take one. The `ar` that the editor used to fill in for HeyGen still stays out unless somebody picked it. `auto` goes out to a model that lists it and has another default.
- **With a catalog, a LoRA goes only to a video model that lists one**, and a `reasoningEffort` only to a model that reasons, as in the editor.
- **A song model that needs lyrics and has none stops the run before it starts**: Mureka Generate Song and Yue2, in Music and Remix. The provider used to refuse the request, after the steps before it were paid.
- **Wired references ask for the job that uses them**, and a job that the step cannot do is no longer sent.
- **More problems of a video step stop the run before anything is paid**: a missing sound or second voice, an end frame together with references, a file where the model needs a public link, a list that is not valid JSON, and clips and sounds in the graph that are too large together. Sounds saved in `modelOpts` count, so graphs that give them there keep working.
- **An `inpaint` or `model3d` whose only picture is an empty `optional` upload stops the run before it starts**, also when a picture is saved in the step. The check before a run used to count the saved one.
- **`trim` and `extractaudio` keep the sample rate and stereo of the clip.** They write 16 kHz mono only for speech steps, or when the result would not fit in a request.
- **A missing side, too many pictures or too few stop a 3D step before it is paid for.** So do several pictures beside a 3D file, unless the model takes both, and several pictures for a model that takes only a 3D file. Before, pictures were left out.
- A setting of a 3D model with broken JSON is refused before it is paid for.
- A clip that `trim` or `extractaudio` will make is refused for Clean voice before an earlier step is paid for.
- A step that wants the video of a `render3d` set to a still picture stops before it is paid for.
- A missing Chromium is reported in the same words for every step that needs it. One that is there but does not start is `missing-tool` too, and one that ends in the middle of a step is `media-failed`. A `render3d` that takes too long still ends with the code `timeout`. Its message is now "Render 3D exceeded the two-minute limit", and the download of the model counts too.
- **The time limit of a run now covers the checks before the first step**, as in JavaScript.
- A wired number of pictures outside 1 to 48 is refused by `vframes` with `invalid-setting`, like a saved one. It used to be moved into those limits.

### Fixed
- **A step with `onError: "skip"` that notices the end of the run before the run itself does is no longer skipped.** A run that was out of time could then look as if it had worked.
- **The answer of a branching Decide that has no text to pass on leaves a saved number and a saved `timeoutMs` alone**, as it leaves a saved text. The step used to fail, because `yes` is no number.
- A path that is wired into the URL of a custom endpoint keeps a `;` at its end. A URL without a host no longer changes the wired mode.
- A locked and empty input step whose `optional` comes on a wire that only the run can tell is no longer refused before the run.
- A file whose base64 text cannot be read is an error. An input step used to save it as an empty file.
- An error answer that states your balance and says something else is no longer reported as "out of balance".
- **A link to a file of your NanoGPT account that a custom endpoint returns is never opened with your key**, also when it goes through an Image, Audio, Video or 3D input. 0.10.1 opened it there.
- **A playlist (HLS, DASH or ffconcat) in place of a video, sound or picture is refused with `media-failed`** before ffmpeg sees it, in every local media step. ffmpeg opens the files and addresses that such a list names, also on the local network. A file that calls itself AviSynth is no longer handed to ffmpeg under that name, because it is a script.
- `trim` and `extractaudio` leave the samples of a 16-bit WAV as they are. Each pass used to make them a trace quieter.
- **A picture that is made much smaller keeps its thin lines, and a cut-out gets no dark line at its edge.** Every pixel now counts in `resize`, `composite` and `inpaint`, and colors count by their opacity there and in `decide`. The pixels of such a picture differ from those of 0.10.
- **`vframes`, `combine` and `soundtrack` read uneven clips, screen and browser recordings, and clips that do not state their length.** They used to fail, drop or repeat pictures, or take an earlier picture than the last. Counting back from the end takes the picture that is on screen at that time.
- `vframes` and `combine` show clips with wide or narrow pixels, such as DV, in their real shape.
- `combine`, `soundtrack` and `vframes` work with ffmpeg 4.4 to 5.0, as in Ubuntu 22.04, and with ffmpeg 9.
- `resize` keeps the see-through parts of a WebP, GIF, AVIF or SVG by writing a PNG, as in the editor. They used to show the colors stored under them.
- A WebP is no longer turned by the rotation that a camera stored in it, because browsers ignore it.
- `decide` reads an animated WebP, and no longer squeezes a photo that was taken with the camera turned.
- **A gray PNG that marks one shade as clear keeps it clear** when it has more or less than 8 bits a pixel, and a PNG of 16 bits a color too. `resize`, `composite` and the other picture steps used to make it opaque.
- A mask that is a 16-bit gray PNG keeps its grays in `inpaint`. They used to become white.
- An SVG that starts with a document type is recognised.
- FBX, OBJ, STL, USDZ, 3MF and PLY models, AVIF, BMP and icon pictures, MKV clips and more kinds of sound are saved with their own ending instead of `.bin`, or `.glb` for a 3D model. Without a usable type from the server, the first bytes count, then the ending of the link.
- An LLM step and a custom endpoint in chat mode are told the real format of a sound, also when its type is missing. The endpoint now gets a sound of any size.
- The answer of a custom endpoint in JSON mode may contain an empty value (`null`). The step used to fail on it.
- A lost file of NanoGPT that a wire brings to a step is named in the error, with its link in `url`.
- A custom endpoint needs no prompt when a picture, sound or clip is wired into it. A wired address or mode of only spaces counts as empty, so the saved one is used.
- A blank wired into the `image` of a 3D model means that there is no picture. With a prompt the step still sent the picture that was saved in it.
- A mesh wired to a 3D model that nobody knows is sent. `hyper3d/lowpoly` also builds from a prompt or a picture. Both were refused or lost the mesh.
- The retired Decide model `perplexity/pplx-decider-v1.1-27b` is replaced by its successor `perplexity/pplx-decider-v1.2`, as in the editor.
- More than 255 labels in a Decide step end with the code `invalid-setting`, as in JavaScript. The code was `invalid-input`.
- Very small numbers in a text made from JSON, such as the cost in `decision`, are written as `0.000004`. They were `4e-06`.
- A `render3d` video with a `transparent` background has soft edges on black. They were jagged.
- **Mirelo SFX makes the number of samples that is saved in the step.** Music and video steps used to make, and bill, two. The file type goes out under the name the model knows, and sound effect models no longer get lyrics or `instrumental`.
- **The estimate of a video step follows its `num_samples`**, and the `fps` that goes out for a blank one.
- Reference pictures of a video are made smaller when the request would be too large. The step was refused before.
- **3D files whose link does not say what they are, such as NanoGPT's own links, reach the right output.** Before, a depth map or a mesh could be left out without a word.
- **A 3D file from your computer works with the Meshy models.** They refused it, because the request named its type.
- A file of a 3D model that cannot be downloaded no longer costs you the others. A step that needs it stops before it is paid for.
- Signed links to finished files are used as they are, without your key, and without a download when it is known what they are.
- `render3d` and `slice-3d` say what kind of file they were given and which kinds they open, and say when the file behind a link cannot be read.
- A hosted file over the upload limit is refused by Transcribe without downloading all of it.
- When a request is too large, the message names what takes the room: the 3D file, video, sound, pictures or text.
- **SVG, GIF, AVIF and other pictures are turned into PNG for models, which read only PNG, JPEG and WebP.** When the PNG is too large to send, it goes out as a JPEG of the same size.
- **Pictures larger than a model takes are made smaller before they are sent**, with the warning `image-resized`.
- `edit` and `inpaint` run without a prompt on models that take none, such as background removers.
- Google and Bria virtual try-on and Bria product holding are refused before payment when one of their two pictures is missing.
- When a custom endpoint returns another kind of result than a step is wired to, the step no longer runs, and is not paid for, on its saved prompt.
- A data URL written by hand may hold a bare percent sign, such as `width="50%"` in an SVG, and its base64 may leave out the `=` at the end.
- `settings={"n3.duration": 5}` sends the same as `"5"`, for a setting with a list of choices such as `duration` or `size`. The number itself used to go out.
- White space around texts, names and keys is what nanoodle-js takes for it. An invisible byte-order mark counts, some rare control characters do not.
- A setting that holds only spaces, below a wire that brings nothing, is read as without that wire.
- A number that is saved as the model of a 3D step no longer breaks `wf.inputs`.
- **The estimate no longer gives a fixed price for an avatar or a video edit whose length nobody states.** It took the default length of the list, often 5 seconds or 1, also with `strict`. A video edit is a guess too when its size follows the source clip, the model does not list the length of the clip, the clip and the sound for its lips differ in length, or it is billed by the frame. So is a model that bills references by tokens.
- The estimate counts the characters of a text as nanoodle-js does. An emoji counts as two.
- Transcribe and Clean voice are priced by the length of the recording when the step before has a `duration`. Without one the price is a guess, and with `strict` it is `unpriced`. It was always one minute or 30 seconds.
- **With `strict` the estimate trusts the length of the step before only when that step surely makes it**: an upload, a `render3d`, or a step that sends the length to a model that takes one. It used to call a price certain that followed a length nobody sent, a wired one, or the one saved in an avatar.
- Clean voice with a sound and a clip wired is priced by the sound, which is what it sends.
- FLUX.3 is priced at the standard rate for an avatar, as in the editor. It was the rate for extending a clip.
- **The estimate uses the catalog's own rate for edits, longer clips, motion from a clip and references**, and adds the fees for reference pictures. An edit was often priced at about half. With a LoRA it uses the LoRA's rates and fees.
- **The estimate is a guess when the list bills a wired clip as well as the new video**, because the length of that clip is not known before the run. With `strict` it has no price.
- The estimate counts only the references that the model takes, and no longer charges reference clips and sounds as pictures. Videos above 30 frames a second get the dearer rate when the catalog has one. Two voices are priced by both lengths, as a guess.
- A picture, clip or voice that goes to a video model with only a minimum in the list, such as Grok Imagine Video 1.5 Lite, makes its price a guess, because it can cost extra.
- Meshy T3 Preview estimates use the catalog entry for the selected textures, rigging and animation.
- `yes`, `on`, `no` and `off`, and a choice in another case such as `END`, now work in every step when they are saved or arrive by wire. Only `settings` and `--set` read them. A blank one is the default.
- `modelOpts` and `loras` take a wire: the text is read as JSON. It used to be ignored. Text that does not fit ends the step before its request.
- `render3d` could wait for ever, past every time limit, when Chromium ended just while its page opened.
- `render3d` failed when `run()` was called on a thread with a running asyncio loop, as in a notebook.
- Ctrl-C while the check before a run looked for Chromium ended with a traceback from Playwright. The report says `cancelled` now.
- Ctrl-C at the end of one of the run's short waits could end, rarely, with a traceback in place of the report.
- `render3d` left a folder named `org.chromium.Chromium.*` in the temporary folder when full Chromium was stopped with Ctrl-C.
- `render3d` could leave folders named `playwright-artifacts-*` and `playwright_chromiumdev_profile-*` when a time limit came while Chromium started. The program now waits up to five seconds for a stopped Chromium before it exits.
- `depthshift` reads a coloured depth map exactly. Its brightness was rounded, so parts of a picture moved up to two pixels too far or not far enough.
- A link with port 0 is asked for at that port. It went to the usual port of its server.
- The command line tells a remark about a step once, and with `--json` only in the report. A warning of Python came on top of it.
- A Choice without options stops the run before anything is paid, also with `onError` set to `skip`.
- A Decide step that scores reads the probabilities of the levels also when they come as a list. They were all 0.
- A file step whose wire brings only blank text counts as empty. It fails with `missing-input`, or hands on nothing when it is optional. It used to end with `output-save-failed`.

## 0.10.1 (2026-12-25)

The same changes as in nanoodle for JavaScript 0.17.2.

### Fixed
- **Settings that were saved in a workflow but never sent now go out**, to the models that list them in the `--catalog`:
  - the language of Speech. Auto, an empty one and the model's own default are left out as before. So is the first language of a model that names no default (`ar` for HeyGen), because the editor used to fill that in by itself. A warning says so. It does go out when somebody picked it: the editor now marks that, and a wire counts too. `extraJson` always sends it.
  - the frame rate of all video steps, as `fps` or `frames_per_second`. The forecast prices the rate that is sent. Some models cost more at 60.
  - the shape of a picture for models that take a size like `2k` and an `aspect_ratio`, in Image, Edit and Inpaint. An `aspect_ratio` in `modelOpts` wins.
- **Avatar no longer cuts the sound to 15 seconds** when it does not fit into the request together with the portrait. The portrait is made smaller instead. If that is not enough, the step fails before anything is sent, and says how many seconds fit. A sound given for the run that no request can carry is still refused before any step is paid for.
- When the provider refuses a sound as too long and names the longest length, the sound is still cut to that and sent once more. `result.notices` and the report now have the warning `audio-trimmed`. A refusal that only says "too large" is not answered with another request.
- **A picture that is too large to send keeps its size if it can.** Without see-through pixels it becomes a JPEG at full resolution first, and loses pixels only when that is still too large. A see-through picture stays a PNG. When pixels are lost, there is the warning `image-resized` with both sizes.
- **Several pictures that do not fit into one request together share the room**, instead of being refused. So does a picture beside a clip, a sound or a long text. This holds for Edit, LLM, Vision, Image to video with an end frame, Video edit and the views of a 3D model.

## 0.10.0 (2026-12-22)

The Python, JavaScript and Rust executors now follow one contract for requests, results, error codes and the command line.

### Changes you may notice
Command line
- **Wrong usage exits with 2.** An unknown flag, a missing value, or `--input` without `NAME=` used to exit with 1 in some cases. Failed runs still exit with 1. Flags can no longer be shortened (`--max-con`).
- **A key in `--env-file` wins over `NANOGPT_API_KEY`.** The variable used to win. The CLI warns when the two differ, and refuses a file without a key. Other variables in the file still count only when they are not set.
- **A failed run prints and saves the outputs that finished**, also without `--json`. It used to print only the error.
- **`@file` is read by the kind of the input**, not by the file's name. `prompt.png` for a text input is text. `@@` starts a value with a literal `@`.
- `--json` always prints one report with the same keys, also for a run that never started: new are `contract`, `runError`, `warnings`, and `code` and `nodeId` in `errors`. `node_id` stays. A refused run names the step in `errors`.
- **File names keep up to 100 characters of an output's name.** Names that Windows reserves for devices, such as `con`, get a leading `_` on every system.
- A closed or full stdout or stderr no longer ends a run. When the report on stdout is lost, the files are still saved and the exit code is 1.
- An output that could not be saved is an error with the code `output-save-failed` and the result's URL, which can be a signed link. stderr does not show the link.
- `--submit-timeout-ms 0` means no limit.
- Ctrl-C, SIGTERM, SIGHUP and SIGQUIT save finished outputs and print the normal report. A SIGHUP that was ignored at the start, as with `nohup`, stays ignored. Hosted results get 5 more seconds; the link of one that did not arrive is in the report. A second Ctrl-C does not wait for them. The job ID of a video, 3D or music step is printed as soon as it is known, also with `--json`.

Errors
- **A missing model, prompt or media, or a bad `extraJson`, raises `NanoodleError` before the run starts.** It used to raise `RunError`. Code that reads `error.result` must catch `RunError` first: a plain `NanoodleError` has no `.result`.

Running
- **The IDs of steps are always text**, also when the graph file has them as numbers: use `result.nodes["3"]`, not `result.nodes[3]`.
- **An empty chat answer is a result.** It used to be an error.
- **At most 32 steps work at once.** Pass `max_concurrency` to `run()` to change it.
- **A run that is certain to fail stops before anything is billed**: a step with no model, a Choice without options, a list given as text, a missing ffmpeg or Chromium, an unusable `--out` folder, a saved custom endpoint address that is blank or not allowed, a saved clip that is too large to send or that Clean voice cannot use. Steps behind a gate or branch, or with `onError: "skip"`, are not checked in advance.
- **`cost_exact` is `False` only when a request that can bill was sent and no price came back.** A custom endpoint is not NanoGPT spending, so it never makes the total inexact.
- **A slow answer is waited for up to 30 minutes.** Set `timeouts={"submit": seconds}` to change it. A request that can bill is never sent twice. The one exception is an avatar track that is refused because of its length or size, and only when the refusal names no price and no job and came without a redirect.
- **An API key with a line break or a character outside ASCII is refused with the code `auth`, and a base URL that is not http(s) or holds a login with `invalid-setting`**, before the run and without printing them. Spaces around both are removed.
- A download that gets no data for five minutes fails. It may take as long as it needs otherwise.
- A step that was stopped or ran out of time never sends its paid request later, not even when it was still connecting, was redirected, or was waiting for an x402 deposit. The timeout `redeem` has no effect any more.
- A Decide answer without the value that its mode reads fails with the code `empty-result`. It used to become a verdict such as "no" or a score of 1.
- **The API key never follows a redirect to another host.** Such a request fails with the code `redirect`. Links from a custom endpoint are never fetched with the key.
- **A picture, portrait or sound wired to a model that the catalog says cannot take it is refused before paying.** Extra references that a video model has no place for are left out, with an entry in `result.notices`.
- Without a catalog, `resolution` is not sent for video. Pass the model list to send it.
- A job is given up after 60 status checks in a row that fail or name no known status, with the code `poll-timeout` and the job ID.
- Settings outside their limits are refused with the code `invalid-setting`. A saved number that is not a number counts as unset.
- Text outputs are always text, and numbers in them are written as in JavaScript (`5`, not `5.0`).

- Image variations are cut to the model's `max_output_images`, and pictures past its `max_input_images` are not sent, when the catalog is there.
- Clean voice no longer measures its source. Without a stated length its estimate is for 60 seconds.
- A wired number that cannot be read is an error with the code `invalid-setting`. It used to be left out.
- A wire that brings nothing leaves the setting stored under it, read as if there were no wire. An empty system message then has its usual default.
- Text that is neither a link nor a file is refused with the code `invalid-input` when it arrives at an input for media. So is text that only starts like a link, such as `http://`.
- A list of pictures can be wired to any picture input. Edit sends them all, other steps use the first.
- Only the main output decides whether a paid step worked. A companion file or one of several pictures that cannot be fetched is left out, with an entry in `result.notices` that has the code `download` and the link in `url`. When the chosen picture is lost, the first that arrived takes its place. The link of a lost main output is in `url` of its entry in `result.errors`. These links may be signed, so no message shows them.
- The time limit of a paid request covers its whole answer, not each part of it.

Your own `http=` transport
- **It must return redirect answers instead of following them.** nanoodle decides which redirects are safe for the key.
- `default_http` no longer takes `follow_redirects` and `max_bytes`. Some names with a leading underscore moved to other modules. The names without one can still be imported from where they were in 0.9.

x402
- **An error answer after a deposit was sent has the code `x402`, and the step never asks for a second deposit.** Without a price in the answer, `cost_exact` is `False`. An invoice that was not paid is free and leaves it `True`.
- Asking for the result of a paid deposit has the time limit of a submit, and is repeated after a passing error until the invoice expires.
- The failed step's entry in `result.errors` names the payment in `payment_id`. An invoice whose result nobody could collect is refused before the wallet is asked.

Loading
- A setting is addressed by its step and field, such as `n3.size`. The bare name of a step with one setting is no longer accepted.
- An input of a locked step is refused with the code `locked` instead of as an unknown input.
- Wires into `branch` of a Decide or into `onError` are refused with the code `unsupported-target-port`. A cycle is reported in `wf.warnings` when loading.
- `NaN` in a share link is refused.
- `media_from_file` looks at the content when the name does not say which media it is, so `photo.txt` can be a picture.

### Added
- `inspect --json`.
- `--catalog` with lists for chat, image, video, audio and 3D models. `--video-models` still works.
- `--timeout-ms`, `--max-concurrency`, `--poll-interval-ms`, `--submit-timeout-ms`, and `--key` as another name for `--api-key`.
- `cancel`, `max_concurrency` and `timeout_ms` for `run()`, `max_poll_failures` for `Workflow`, a `timeoutMs` per step, and `onError: "skip"`.
- `code` on errors, step records and load warnings, `node_id` and `node_name` on errors about one step, `run_id` and `skip_reason` on step records, `result.notices`.
- The local steps Composite images and Depth shift.
- Type annotations for the public API, with `py.typed`.
- The docs are installed with the package: the specs, `DESIGN.md`, `ESTIMATE.md`, the JSON schema of the report, the table of step types and `AGENTS.md` for coding agents. `python -m nanoodle --help` ends with where they are.
- `NANOGPT_BASE_URL` in the CLI.

### Fixed
- A run with several problems is refused for the same one as in the JavaScript and Rust versions: names first, then settings, wires, values, and the steps in the order of the file.
- Text that reaches a file step by wire is refused before the paid step behind it, and so is text on a media port of a custom endpoint.
- Inpaint no longer refuses a small wired picture because the one saved in the step is too large to send. Its mask is scaled like the preview in the editor, also where it is half transparent.
- A bad `extraJson`, LoRA link or CivitAI ID is found before the run also when another setting of the step is wired. So is a Decide step with nothing to judge.
- An optional file step that is empty counts as no input, so a step that needs it is refused before another one is paid.
- A blank picture or mask that reaches Inpaint by wire is a missing input. The saved one was used in its place.
- A Choice with wired options takes any of them as its input. Spaces for a required text keep the saved one.
- The error of a file that could not be downloaded has its link in `url`, also between local steps.
- Saved files keep `_` at the start and end of their name. `--save-step` writes no empty file for an optional file that was left out.
- A saved or given `background` of Composite is one of the listed ones.
- Chromium on `PATH` is found.
- An interim answer such as `103 Early Hints` was taken for the answer to a request.
- Ctrl-C keeps the outputs, cost and job IDs so far, also when it is pressed twice. A price that arrives while a run is being stopped is counted.
- A paid request that broke off while it was sent, or after a redirect, counts as perhaps billed. A price on a redirect answer is counted, and so is one in the headers of an answer whose body never ends. A request that was still connecting when the run stopped has cost nothing.
- Links, answers and text that cannot be read fail the step with a code instead of a raw Python exception.
- The CLI prints text that the terminal's encoding does not have, and its reports never hold `Infinity` or `NaN`.
- Soundtrack kept all but the last picture of some streamed clips with ffmpeg before version 7.
- A `Workflow` can be used by several threads from the start, and a run goes on when the system has no more threads to give.
- Idle connections are closed after a while, whichever host they lead to.
- Video steps work when the path of the temporary folder has a `%` in it.
- Ctrl-C could be ignored when it arrived at the end of one of the run's short waits, in about one run in a hundred under load.
- Share links that a chat app damaged, or that hold several gzip members or a byte-order mark, are read as the JavaScript version reads them.
- Resizing, WAV trims and joins of matching MP4 clips no longer need ffmpeg. Videos use the first H.264 encoder that works.
- Stopped local steps leave no ffmpeg process and no temporary folder behind.
- A finished result is fetched again after a passing error, up to three times.
- Runs, estimates and input lookups of large graphs take time proportional to their size.
