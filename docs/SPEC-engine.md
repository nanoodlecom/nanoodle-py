# How the workflow runner executes a graph

Start with the [local greeting](SPEC-format.md#a-complete-local-example).
It exercises loading, two inputs, one Join and a named output. If you
only want to change its text, use [the small script](SPEC-io.md).
For a model workflow, inspect the selected models and the inputs you
will send before you run it.

## Execution order

1. **Load.** The runner reads the nodes and links, applies legacy aliases
   and reports unknown operations or invalid wiring. Check the warnings.
   A file can open even when it cannot run.
2. **Plan.** The runner follows link dependencies. A cycle prevents a run.
   A ready step can start without waiting for unrelated steps. In the
   greeting, Join waits for both Text steps.
3. **Resolve inputs.** A link supplies a named port or overrides a field
   such as `prompt`. Two unconditional sources for the same input are an
   error. If a route or optional output determines which source is active,
   the runner checks the values that actually arrive.
4. **Run.** An unavailable upstream result can block a dependent step.
   Independent steps may still finish. A model call that completes before
   a later error may already have cost credit. Check the recorded results
   before retrying the entire graph.
5. **Collect.** Final outputs come from steps with no outgoing links.
   Look at `result.nodes` for intermediate values and skipped routes.
   A closed Decide gate is a valid outcome. A failed final step can raise
   `RunError` with partial results.

### Local text and file inputs

- Text emits its saved or supplied `text`. Choice takes a selected line
  from `options`, falling back to the first non-empty option. An empty
  option list is an error.
- Join takes `a` before `b`, skips empty inputs and uses `sep` between
  the values. Omitting `sep` adds a space. An empty string joins the
  values directly. A newline in the separator produces multiple lines.
- Image, audio, video and 3D inputs pass a file to another step. A missing
  required file needs a value. Mark a genuinely optional input with
  `fields.optional`. Comments have no runtime output.

## Local media

Try [Join two shots](https://nanoodle.com/#library=join-two-shots) or
[inspect four frames](https://nanoodle.com/#library=inspect-four-frames)
before adding a model step. Most of these steps need `ffmpeg` and `ffprobe`. Install both on
your `PATH`. Check both commands with `-version`. For a recipe with
downloadable inputs, see the [local editing examples](https://nanoodle.com/examples/library/#topic-local-video-editing).

Resize, Composite images, trims of WAV sound and joins of matching MP4 clips
with `dedup` off need no other program ([pictures](../src/nanoodle/pictures.py),
[WAV](../src/nanoodle/wav.py), [MP4](../src/nanoodle/mp4cat.py)). The other edits
use FFmpeg and ffprobe, which are separate system tools
([local media code](../src/nanoodle/local_media.py)). Steps that make a video
encode H.264 with the first encoder that works on the computer, `libx264` where
there is one. A step that is sure to miss a program is refused before anything is
paid for.

| Operation | How to check the result |
| --- | --- |
| `resize` | Try `fit` to keep the whole image, `fill` to cover a rectangle or `exact` to stretch it. Fit avoids enlarging a small source. PNG stays PNG; everything else becomes JPEG. A side can have at most 8192 pixels. |
| `composite` | Wire at least two pictures to `image`, `image2` and so on. `over` puts each one below the one before, `row` puts them side by side and `grid` in rows and columns. `gap` is in pixels. `background` is `transparent`, `dark`, `light` or `#rrggbb`. |
| `depthshift` | Supply `image` and `depth`, a picture that is white where the image is near. The result is a silent loop of `frames` pictures (2–240) in which near parts sway by `shiftX` and `shiftY` pixels. |
| `vframes` | Ask for 1–48 JPEGs. Look for `frame1`, `frame2` and so on. A wire to a higher numbered frame raises the requested count within that limit. A short range can return fewer images. |
| `combine` | Wire at least two clips to `clip1`, `clip2` and so on. The legacy `vid1` family also works. Clips play in numeric order. Reusing a clip repeats it. Listen for audio in the last shot. |
| `soundtrack` | Supply `video` and `audio`. Enable `loop` to repeat a short track over the picture. |
| `trim` | Set `start` and `length` in seconds. A blank length defaults to 30 seconds. Check the first word and the end of the WAV. |
| `extractaudio` | Supply a video. A blank length keeps the remaining audio after `start`. |

For **Video → frames**, use `startSec` and `endSec` to restrict the
inclusive time range, measured from the first video frame. Set `dir` to
`start` or `end` to choose the direction. A positive integer `stride`
selects every Nth displayed frame. Leave it blank to use `gap`, the
minimum spacing in seconds. This distinction matters for variable frame
rates.

For **Combine videos**, the default `dedup: true` trims the first frame
of each later multi-frame shot at the join. Set it to `false` to keep
every frame. With mixed inputs, the first shot determines the frame shape.
A silent shot keeps its place on the timeline.

### Local 3D and sprites

- In the [walking fox](https://nanoodle.com/guide/examples/slice-3d),
  Slice 3D produces a sheet, layout and preview. Pass the sheet to Sprite
  stack render. Use the `Walk` and `Run` clips to compare the twelve
  poses in each loop. The sprite encoder can make the video without a
  separate FFmpeg installation.
- Render 3D takes a 3D file directly. Try a still before a long turntable.
  The headless renderer needs the `render3d` extra and Chromium. Set
  `NANOODLE_CHROME` if detection fails. A video also needs FFmpeg with an
  H.264 encoder.
  [Check the setup for your runner](https://nanoodle.com/guide/run-headless#what-runs-where).
  A `model3d` step that generates a new model is a separate billed operation.

## Model requests

The table lists paths relative to the configured NanoGPT base URL
(`https://nano-gpt.com` by default). Keep credentials in the runner's
environment or client configuration. A step can use an upstream selection
instead of its saved model ID. Check the effective request, including any
catalog-dependent input roles, before running a graph from someone else.

| Steps | Method and path |
| --- | --- |
| `llm`, `vision` | POST `/api/v1/chat/completions` |
| `decide` | POST `/api/v1/decisions` |
| `image`, `edit`, `inpaint` | POST `/v1/images/generations` |
| `tvideo`, `ivideo`, `vedit`, `lipsync`, `model3d` | POST `/api/generate-video`, then GET `/api/video/status` using the request ID |
| `music`, `tts`, `remix`, `cleanvoice` | POST `/api/v1/audio/speech`, then GET `/api/tts/status` for queued jobs |
| `transcribe` | POST `/api/v1/audio/transcriptions` with multipart form data |

The client supplies `Authorization: Bearer …` and `x-api-key` for normal
key-authenticated NanoGPT requests. JSON payloads use `application/json`.
Multipart uploads need the boundary generated by the HTTP library.
An inline `data:` URL includes base64 overhead. The 4.4 MiB inline guard
counts the encoded value. It is not a limit on a local-only video edit.

### Text, vision and decisions

Chat sends a model, a list of messages and a temperature (default `0.8`).
The system message is optional. The user message contains the prompt.
For multimodal input it can contain text, `image_url` items ordered by
image number and an `input_audio` item. That item's `data` is the base64
payload without the data URL prefix, paired with its format. A wire to
`llm.video` needs the browser player or editor.

| Workflow setting | Chat request |
| --- | --- |
| `maxTokens` | `max_tokens` when set; a cap that is blank, zero, or not text or a number sends none |
| `format` of `JSON` | `response_format.type` is `json_object` |
| `reasoningEffort` | `reasoning_effort` when explicitly selected. Check model support first. |

Read `choices[0].message.content`. Text parts of an array are joined.
Missing content and null fail the step; an empty string is an answer. See the
[chat tests](../tests/test_chat_nodes.py). Vision sends an image and a question.
When `q` is omitted, the default is “Describe this image.”

With a catalog, a picture or sound wired to a chat model whose
`capabilities` lack `vision` or `audio_input` is refused before anything
is sent. Without a catalog, or without `capabilities`, everything is sent.

Decide can choose an image or label, score a candidate or answer Yes/No.
A No on a gate marks the step `gated` and skips its downstream path.
Branching uses `decide-branch` in the file. A valid answer activates
exactly one route. An invalid answer cannot select either route.

### Images, edits and masks

The image request contains `model`, `size`, `n` and `response_format`
(`b64_json`). A `size` that is blank, zero, or not text or a number sends `1024x1024`. The Image step's `variations` controls `n`, up to the catalog's
`max_output_images` (1 when a listed model does not say). The runner
can supply `prompt`, a numeric `seed` and model-specific options.
Some upscalers accept a source image without an instruction. For a
complete conversion that needs only a source image, see
[trace a drawing into an SVG](vector-and-video-workflows.md).

- Edit reads `image`, `image2` and later references in order. A single
  input uses a string for `imageDataUrl`. Multiple inputs use an array.
  Sources past the catalog's `max_input_images` (1 when a listed model
  does not say) are left out with a notice. Respect the model's role order. For a person and garment pair, the
  person comes first.
- Inpaint needs a source and a mask. White marks the area to repaint.
  The runner prepares the mask against black at the source dimensions
  before sending `maskDataUrl`.
- Inspect the entries in `data`. They may include `b64_json` data or
  URLs. The main image appears on `image`. Use `images` for the set and
  check `layers` when the model returns separate layers. Verify the
  actual file format when a provider rejects an input image.

### Video and 3D models

Supply a current video catalog when the graph relies on model-specific
roles or parameter names. For example, a model can name its aspect
setting `orientation` or its duration setting `seconds`. A catalog can
also distinguish an audio-driven preset avatar from a model that needs
a portrait. [See the catalog example](../README.md).

A duration, aspect or resolution that is blank, `False` or zero (`0`,
`"0"`), or that is not text or a number (a list such as `[0]`, a dict,
`True`), is not set. The runner sends the catalog default for a duration or
aspect, or leaves it out. A catalog parameter whose entry is `null`, `false`,
`0` or `""` counts as not listed.

| Workflow input | Request behavior |
| --- | --- |
| Text→Video references | `ref1` and later images are ordered. The model can specify the array name and limit. |
| Initial and final images | `imageDataUrl` carries the source. An accepted `endframe` supplies `last_image`. |
| A clip to edit | A hosted file uses `videoUrl`. An inline clip uses `videoDataUrl`. |
| A timed still | `keyframe` supplies a keyframe image with `keyframeTime` in seconds. Check that time against the source clip. |
| A replacement background | Use the model's background input. A character reference or a keyframe has a different purpose. |
| Avatar voice | A hosted file uses `audioUrl`. An inline file uses `audioDataUrl`. Check the model's portrait requirement. |
| A mesh to process | A compatible `model3d` step sends the input model as `model_url`. A generator may instead accept a photo, prompt or both. |

Follow a submitted job using the ID from the response. On completion,
check that the desired asset is present. An image preview of a 3D job
cannot replace the mesh. Additional files may appear on `assets` or
individual ports such as `depth`, `normals` and `points`. Video jobs
can also supply a matte or a cutout.

- `resolution` is sent only to a model whose catalog row lists it, also
  when no catalog was given. Text→Video and Image→Video always send their
  aspect and duration; Video edit and Avatar send them only when listed. A
  3D step sends none of the three.
- A picture over the send limit of about 4 MB is made smaller first.
- A wired picture that the catalog says the model cannot take (an avatar's
  portrait, a character image, a picture for a text-only 3D model) stops the
  run before anything is paid, with code `unsupported-model-input`. Extras
  the model has no place for (reference images, a keyframe, more views, a
  mesh for a generator) are left out, and `result.notices` says so.
- A job is submitted once. The only second submit is an Avatar's: when the
  provider refuses the first one because the sound is too long or too large,
  the track is cut to the length it names (15 seconds when it names none).

### Songs, speech and transcripts

Start with [Give a song a different arrangement](https://nanoodle.com/#field=remix-song).
Keep the original source while you change the style. For
[Change a song's style](https://nanoodle.com/#library=cover-version),
trace the wire from the generated song to the cover. That workflow
also transcribes both takes and compares the words.

- Music and Speech take the text in `prompt`. The request usually
  carries it as `input`. Some song models, including `minimax/music-3`,
  expect `prompt`. Music can include lyrics, a duration, a seed,
  `instrumental` or a negative prompt. A duration of zero, or one that is not text or a number, is not sent. Speech can include a voice,
  speed and instructions.
- Remix needs an audio input and a direction. For `minimax/music-cover`,
  a hosted source uses `audio_url`. A saved `audio_url` in `extraJson`
  takes precedence. Clear it if you want to follow the wire. A local
  clip uses `audio` when there is no saved override. Check a model's
  source requirements before using a local file.
- Advanced audio settings in `extraJson` must parse as JSON. Music and
  Remix remove song-count overrides because each step keeps one track.
  Every other key goes out as written and replaces the step's own
  setting of the same name, `model` and `duration` included, with
  two exceptions. Remix sends the wired source as `audio` in place
  of an `extraJson` one, and on `minimax/music-cover` with an
  `audio_url` (see above) no `audio` goes out. A model that expects
  `prompt` gets no `input`, and an `extraJson` `prompt` wins over the
  step's text. Yue2 takes its text as `style` and gets neither.
- Clean voice needs a **hosted** audio or video file that the provider
  can fetch. An inline upload cannot serve as that public link. The
  request always quotes 60 seconds; the provider measures the file.
- A response can contain audio bytes, a URL or a queued job ID. For
  a queued track, follow the status request until the service supplies
  the audio or reports an error.
- Transcribe sends a multipart `file` and `model`, plus an optional
  `language`. Keep audio below the runner's 3.5 MiB file limit.
  Trim long clips locally or extract the relevant part of a video first.

### Custom endpoints

A Custom endpoint sends a POST to the graph's URL. Review the URL and
any field or wire that can change the target. The NanoGPT key is not used
for this request. The endpoint has its own optional `auth` field.
A redirect is followed only within the endpoint's own host (307, 308).
Relative links in the answer belong to the endpoint, and no link in it is
ever asked for with the NanoGPT key.
The selected mode controls the request and result. See
[the local endpoint guide](https://nanoodle.com/guide/custom-endpoint) before
connecting a workflow to your own service.

## Costs and errors

Check `result.cost_usd` with `result.cost_exact`. An explicit zero is a
known cost. A missing price can make the total incomplete. Even a response
with unusable content can carry a charge.

When reading a model response, the runner checks these sources in order.

1. A positive numeric `cost`. Decide can provide this through `usage.cost`.
2. The first available `costUsd`, `cost` or `amount` in `x_nanogpt_pricing`.
3. `metadata.cost`.
4. A numeric `cost`, including zero.
5. The `x-cost`, `x-nano-cost` or `x-nanogpt-pricing` (JSON) response header.

Only a finite figure of zero or more counts as a cost. A negative, NaN,
infinite or blank figure, or text that is not a plain decimal number
(`0x10`, `12abc`), is treated as missing, so the next source is read. That
includes the headers: a bad `x-cost` falls through to `x-nano-cost`. If none
is usable, the step's price is unknown and `cost_exact` is `False`. A
negative figure is never subtracted from the total.

The up-front estimate (`estimate_graph_cost`, `wf.estimate`) prices the
request the run sends where it can read it; where it cannot, the item
is a guess. `modelOpts` and `extraJson` keys go out as written, and the
estimate reads only some of them, under the names its price rules read.
Without `strict`, a key it does not read leaves the catalog's price
standing. With `strict=True`, a step of any node type whose `modelOpts`
or `extraJson` is not empty is a guess and is left unpriced, whatever
the keys. A field is empty when it is absent, `None`, `False`, `""`, a
dict with no key or a list with no item; `extraJson` text is also empty
when it is blank or `{}`. A Video Edit or Avatar step that sends no
length is priced at the catalog's default length, although the provider
may bill the input's length. The [README](../README.md) lists what the
estimate reads.

An error answer without a price in its headers leaves the total inexact,
except 401, 402, 403 and 404, which refuse a request before any work.

For the remaining balance, `x-remaining-balance` takes precedence over
`remainingBalance` in the JSON. A balance and the cost of a single step
answer different questions.

On an authentication or balance error, inspect the response before
retrying. When a job reaches a deadline, it may still be running at the
provider. Check the job ID and any recorded charges before submitting
another request.

## Connections, redirects and links

- The default transport keeps connections open and reuses them. A POST is
  never sent twice: when a reused connection turns out to be dead, only a
  GET is tried again. See the [transport tests](../tests/test_http_transport.py).
- A request with the key follows redirects on the same host only, and at
  most four of them. Any other fails with code `redirect`.
- A result link on one of the provider's content paths
  (`/api/generate-video/content`, `/api/images/content`, `/v1/audio/content`,
  `/v1/media/content`) is fetched with the key. Statuses 408, 409, 425, 429
  and 5xx and network errors are tried three times in all. Other addresses
  under `/api` and `/v1` are refused. All other links are passed on.
- A status check that fails in one of those ways is made again. After 60 in
  a row (`Workflow(max_poll_failures=…)`) the step ends with `poll-timeout`.
  Any other 4xx answer is final. A status word the runner does not know is
  waited for, and 60 of those in a row end the step too. Messages name the job.

## Deadlines

Python uses seconds. A request that can bill waits up to 1800 seconds for
its answer (`timeouts["submit"]`), status checks and downloads 120
(`timeouts["http"]`, which also sets the first when that is not given). The default video polling limit is open-ended.
Audio polling defaults to five minutes. A 3D job has a limit of
its own, 25 minutes (`timeouts["model3d"]`). A workflow deadline
can also end the wait sooner. A step can carry its own limit in the field
`timeoutMs`, in milliseconds.

## Implementation and tests

- [Checks before a run](../src/nanoodle/preflight.py), [scheduling](../src/nanoodle/scheduler.py), [their tests](../tests/test_run_contract.py) and [branch tests](../tests/test_decider_branches.py)
- Request assembly: [chat](../src/nanoodle/chat_nodes.py), [images](../src/nanoodle/image_nodes.py), [audio](../src/nanoodle/audio_nodes.py) and [their shared rules](../tests/test_provider_rules.py). What is known about single models is in [models.py](../src/nanoodle/models.py)
- [Sending and polling](../src/nanoodle/engine.py), [video and 3D requests](../src/nanoodle/video_nodes.py), [their](../tests/test_video_nodes.py) [tests](../tests/test_video_jobs.py) and [audio tests](../tests/test_audio_nodes.py)
- [Video and 3D assets](../tests/test_assets_surfacing.py) and [local media tests](../tests/test_local_media.py)

## Run deadline (`run(timeout=…)`)
A run-level timeout sets an absolute deadline on the engine. The deadline outranks every per-node timeout:
- The video and audio status-poll loops check the deadline before and after each sleep, and stop at once when it passes. `timeout_video` (600 s) and `timeout_audio` (300 s) only apply while the deadline is in the future.
- The sleep between poll attempts is interruptible. It waits on a cancel event and never sleeps past the deadline.
- Per-request socket timeouts are capped at the time left, so one read cannot outlive the deadline by up to `http_timeout` (120 s).
- The x402 settle poll stops at the deadline too, and starts no NEW deposit once the run is cancelled.
- A late successful response or closed gate reports a timeout even if the scheduler sees its completed future. Charges observed before the report closes still count toward the run total.
This matters because a live worker can block interpreter exit, not just `run()`. `ThreadPoolExecutor` workers are non-daemon, and both the `concurrent.futures` atexit hook and `threading._shutdown()` join every non-daemon thread, so a thread still polling an abandoned run holds the whole process. The run pool is therefore `scheduler._DaemonPool`, whose workers are daemon threads: deadline-aware loops shorten that window, and daemon workers close it. With no `timeout=`, no deadline exists and every loop behaves exactly as it did before.

A daemon thread is frozen at interpreter finalization, which is right for a poll loop and wrong in the middle of a wallet callback. Those spans mark themselves money-critical (`engine._money_critical`) and an atexit hook waits up to `EXIT_MONEY_GRACE` (5 s) for them, then exits anyway.

A frozen daemon also never reaches the `finally` that kills its ffmpeg child. Local media nodes shell out to ffmpeg/ffprobe, so every child `local_media._run` starts is registered and a second atexit hook kills whatever is still alive (`local_media._kill_children_at_exit`, hard-bounded by `EXIT_CHILD_GRACE`, 2 s). The same hook removes the steps' temporary folders. Before it comes to that, a run that is stopped waits up to 2 s (`scheduler._LOCAL_STOP_S`) for its local steps, which is normally enough for them to stop ffmpeg and tidy up themselves. The command line treats SIGTERM like Ctrl-C.

**That hook is the only thing that bounds an orphaned child. Do not remove it. SIGPIPE is not a backstop, because it is a race that the orphan usually wins.**

- A quiet child — `ffprobe -v error`, the flag every `local_media` probe passes — writes nothing until it is done. It never touches the closed pipe, so nothing tells it to stop, ever.
- A chatty `ffmpeg` writes to stderr about twice a second, so it does touch the closed pipe. Whether that kills it depends on WHEN the parent died: `ffmpeg` sets SIGPIPE to `SIG_IGN` itself (the SIGPIPE bit of `SigIgn` in `/proc/PID/status`, mask `…1000`) a fraction of a second after it starts. Measured with `--when`: 0.08 to 0.11 s on an idle machine, 0.39 to 0.61 s on a busy one, 19 runs in total. Before that point the next write kills the child. After it, the writes fail with `EPIPE`, `av_log` discards the error, and the child runs on to the end of its work.

`scripts/measure-orphan-sigpipe.py` reads the REAL fate of the orphan: it makes itself a child subreaper, so `waitpid()` reports the exit status of a process whose parent is gone. On Linux 6.14, ffmpeg 7.1.1, Python 3.11.10. **Every count below moves with the machine and its load** — the start-up of ffmpeg is what varies, and this box was shared with other work:

| the parent dies … | the orphaned chatty ffmpeg | runs |
|---|---|---|
| 0.05 s after the child starts | killed by SIGPIPE, 11 of 11 | 11 |
| 0.4 s after | killed by SIGPIPE 11 times, alive at the end of the 12 s wait 13 times | 24 |
| 1.0 s after | alive at the end of the wait 7 times, killed once | 8 |
| 3.0 s after | alive at the end of the wait, 6 of 6 | 6 |

The 0.4 s row is the one that matters, because that is where an abandoned worker of this library lands, and there the answer is a coin flip. Through the library harness itself (`scripts/measure-timeout-hang.py --chatty --no-reaper`), a chatty ffmpeg was still running 45 s after its parent in 14 of 16 runs, and died 0.33 s and 1.74 s after it in the other 2. Only children that had NOT yet reached their `SIG_IGN` call died; every child that had reached it survived (6 runs, each correlated against `/proc/PID/status`). With the hook, the same chatty child was dead at the first check after the parent exited (0.00 s, 8 runs out of 8).

Two earlier revisions of this document each wrote down one side of that race as a fact — first "a chatty ffmpeg dies on its own about 1.5 to 2.0 s later", then "still running 45 s after its parent, 8 runs out of 8". Both are retracted. The orphan usually survives, sometimes dies, and nothing in this library decides which.

`ffprobe` is the one predictable case: it does not ignore SIGPIPE at all. A chatty probe (`ffprobe -show_frames -of csv` on the same source) died 0.02 to 0.04 s after its parent in 8 runs of `measure-orphan-sigpipe.py --bin ffprobe`, and 0.00 to 0.02 s after it in 5 runs of `measure-timeout-hang.py --chatty-probe --no-reaper`. No `local_media` ffprobe call is chatty, though — they all pass `-v error`. Do not depend on SIGPIPE anywhere.

### What the deadline must NOT bound
The deadline governs work the run is still doing. Two things have a different lifetime and stay outside it:
- **Media of a value the run already returned.** Every `MediaRef` carries `engine.fetch_media` as its lazy fetcher, and the caller may call it any time after `run()` returns — the CLI does exactly that in `_save_outputs`. That download uses the full `http_timeout` and never checks the cancel flag, so a successful run keeps its output and a lane that finished keeps its media after a sibling lane timed out. Fetches the run itself makes (`local_fetcher`, inlining hosted audio, transcribe input) pass `run_bound=True` and do stop with the run.
- **The request a settled x402 deposit paid for.** Once `_settle_402` returns, real XNO has left the wallet. The retry carrying `x-x402-payment-id` is not cancelled by the deadline: a settled payment with no request ever sent is a money bug. Its budget is bounded, though, because it runs on a worker the run may already have abandoned. `_redeem_timeout()` gives it whatever the run has left, never less than `redeem_grace` (15 s) and never more than `submit_timeout` (1800 s). Exactly:

| run state | socket budget for the paid retry |
|---|---|
| no `timeout=` (no deadline) | `submit_timeout` — 1800 s |
| live, 60 s of deadline left | 60 s |
| live, less than 15 s left | 15 s (`redeem_grace`) |
| cancelled or past the deadline | 15 s (`redeem_grace`) |

So a run WITH a deadline can give the paid retry less than `submit_timeout`. That is intentional and it is not a loss: the run dies at its deadline whatever this call does, and `redeem_grace` is the floor that keeps the request itself alive. A full request limit on an abandoned worker re-created the process hang.

### Traceability of a sent deposit
The engine keeps a ledger of every deposit it asked the callback to send: `node_id`, `payment_id`, `amount`, `pay_to`, `explorer_url`, `trace`, `status`, `send_error`, `redeemed`. `redeemed` turns True only when the request the deposit paid for answered 2xx; a settled deposit whose paid retry answered 500 stays unredeemed, so the payment id reaches the node's error message next to the API's own message.

The record is written BEFORE the callback fires, because the worker thread can be abandoned at any point after that and an abandoned future's exception surfaces nowhere. It therefore opens at `status="sending"`, which claims nothing. It becomes `"sent"` only when the callback RETURNS, and `"failed"` with a `send_error` when the callback raises. A ledger that said "sent" for a wallet callback that failed would send a person hunting an explorer for money that never moved.

`_record_payment` re-checks the cancel flag under the same lock `cancel()` latches it with. So once `cancel()` returns the ledger cannot grow, and every deposit that will ever exist is already visible to the caller that cancelled.

`Workflow` copies the ledger to `result.payments` and names every unredeemed deposit in the error message of the node that sent it, with one sentence per state: "a Nano deposit was already sent …", "a Nano deposit may have been sent …" (callback still in flight), or "no Nano deposit was sent (payment …): the wallet callback failed — …". So a user who sent XNO gets the payment id and explorer URL even when the run timed out and the worker's `NodeCancelled` went nowhere, and a user whose wallet failed is never told money moved.
