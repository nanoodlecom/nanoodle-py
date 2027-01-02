# Estimate what a run will cost

`wf.estimate(catalogs)` adds up a price forecast from saved model lists. It sends nothing. JavaScript has the same as `estimateGraphCost`. Rust has no estimate.

```python
from nanoodle import Workflow

catalogs = {
    "chat": [{"id": "z-ai/glm-5.3-flash", "pricing": {"prompt": 0.28, "completion": 0.42, "unit": "per_million_tokens"}}],
    "image": [{"id": "nano-banana-2-fast", "pricing": {"per_image": {"2k": 0.05}}}],
}
estimate = Workflow.load("noodle-graph.json").estimate(catalogs)
print(f"{estimate.usd:.4f}", estimate.priced, estimate.unpriced)
```

For the [starter workflow](https://raw.githubusercontent.com/nanoodlecom/nanoodle-js/main/templates/starter-graph.json), and with these example prices, it prints `0.0503 2 0`.

Get the lists from the provider's public model pages, such as `https://nano-gpt.com/api/v1/video-models`, and pass the `data` list of each. Without an argument, `estimate` uses the `catalog` that the workflow was loaded with. `estimate_graph_cost(graph, catalogs)` does the same for a parsed graph.

Motion director defaults to `animate2d` only when `target` is absent. Estimates
check this choice even without a catalog. A blank, null or unknown target raises
`NanoodleError` with code `invalid-setting`. The accepted names are `animate2d`,
`particlemorph` and `inktransition`, in any case with optional outer whitespace.
Art Director follows the same rule. Its targets are `spellforge` (the default)
and `livingworlds`. Both generators are local and free. Build 3D uses a paid chat
model and has its own estimate.

## The answer

| Key | Meaning |
| --- | --- |
| `usd` | Sum of the steps that could be priced. |
| `priced`, `unpriced` | How many steps are in that sum, and how many could not be priced. With `unpriced` above 0, `usd` is only a part. |
| `guessed` | How many prices are guesses. |
| `exact` | `True` only when every priced step has a fixed price. |
| `items` | One entry per paid step: `node_id`, `type`, `kind`, `model`, `usd`, `exact`, `basis`, `guesses`, and for [a step in parts](#steps-in-parts) `requests`, `requests_at_most` and `note`. |

- `basis` is `"catalog"` when the list gives a price for exactly what the run sends, `"guess"` when it does not, and `None` when there is no price. `guesses` has the reasons in words.
- A guess takes the dearest price that the list allows, where the list sets a bound. Otherwise, as with a source picture of unknown size, the run can cost more.
- A price with the basis `"catalog"` can rest on an assumed length, as the table shows. Then `exact` is `False`.
- An `exact` price can still differ from the bill. What was really charged is `cost_usd` in the result.
- Local steps and custom endpoints have no entry.
- Every other step counts, also one that a Decide, a Compare or a wire into `runIf` may keep from running. So the run can cost less.

`wf.estimate(catalogs, strict=True)` leaves guesses out of `usd` and counts them as `unpriced`. It also treats every step with something in `modelOpts` or `extraJson` as a guess. Use it when you charge other people.

## What is priced

The estimate prices what the run sends, with the [same defaults](SPEC-engine.md#empty-lengths-and-sizes). Empty means not set, `0` included.
Give the run the same lists with `catalog` or `--catalog`. A run can [look up missing model entries](SPEC-engine.md#when-a-run-asks-for-a-list). The estimate works offline, so using different lists can change the forecast.

An upload step that is still empty counts as filled, also when it is optional: the run can fill it. References over the limit of a video model are not sent and cost nothing.

For chat models, the full estimated input selects the context tier. A catalog value of `pricing.max_billable_prompt_tokens` limits only the input tokens charged at that tier. The prompt sent to the model, output tokens and per-request fees are unchanged.

| Topic | What is priced | A guess when |
| --- | --- | --- |
| Text steps | 200 tokens plus the combined length of the system text and prompt in UTF-16 units divided by four, rounded to the nearest token. Output uses `maxTokens`, or 500 tokens if it is blank or zero | a sound, a clip or a document is wired in. Its length determines its price. Never exact. A nonzero output limit below one token has no price |
| Game | what a finished game took in our tests: 2000 tokens in and 35,000 out for the build, and 25,000 in and 10,000 out for repairs. Only one of the two when a game is given, or when `rounds` is 0 | always |
| Draw 2D, Build 3D, Train Network | 1500 tokens in and 7000 out for the build, and 12,000 in and 2500 out for a look at it. Six times the tokens out at another effort than `low`. The training of Train Network is free | always |
| Motion director, Art Director | 950 tokens for the instructions and plan, plus a token per four UTF-16 units of the prompt and starting plan rounded to the nearest token, and 500 tokens out. Texts that only the run can supply count as `<wired prompt>` or `<wired plan>` | never exact |
| Decide | the tokens in, twice for `pick`. The price comes from the list `decision`, else from `chat` | never exact |
| Image size | the size that the run sends: the one on the step when the model offers it, else its first size. With `matchSource` the size that goes with the picture | the list has no price for that size, or the sizes that `matchSource` can choose have different prices and the picture is not known |
| Image settings | the prices of the chosen `rendering_speed`, and a web search on top | the list does not have that speed |
| Image quality | the listed price, at every quality that the model takes | the id has `gpt-image` in it and the `quality` is above the default of the model, or above `high` when it states none: a higher one costs more, and no list says how much. Or the model does not take that quality |
| A picture setting that [the catalog leaves out](SPEC-engine.md#settings-that-the-catalog-leaves-out) | the listed price for one picture, first multiplied by what its settings say, then with what they add, rounded to a millionth of a dollar. So `ideogram/vector` with `vector_operation` `convert` costs 0.625 of the listed price. Settings without a `$` change nothing | a value costs more than the listed price, and no list says how much, or can cost more still. Or the setting has a price and does not take that value |
| An animation, `output_format` `gif` in `modelOpts` in any case | the listed price | always: the model bills one sheet of all its pictures, and no list says what that costs |
| A version with a price list of its own (Riverflow) | the `per_image` under the name in `modelOpts.version` | always for a newer version, by the table |
| Price by the size of the result (Bria Upscale Exact) | the first entry of `bands` with room for the pixels of the picture, after it is made smaller for the model, times the factor twice | the size of the picture is not known. `starting_at` is the least |
| LoRA on an id with `flux-3/klein` in it | the listed price | always: it costs more, and no list says how much |
| Number of pictures | [as many as the run asks for](SPEC-engine.md#picture-sets) | — |
| Reference pictures | the extra charge in the list. A wire from `images` counts [every picture that its step makes](SPEC-engine.md#picture-sets) | the model bills actual use, or large references by tokens. Or only the run can tell how many pictures `images` brings, and the price depends on it |
| Video with references, an edit, a longer clip, motion from a clip | the rate that the list has for that job, and fees for pictures or for the request | it bills the length of a clip that goes in without specifying how to count source seconds. Each clip then counts as long as the new video, up to the limit in the list. [All rules](SPEC-engine.md#what-the-inputs-of-a-video-step-cost) |
| Video length | the length on the step, or the sum of the [shots](SPEC-engine.md#a-list-of-shots) that go out in place of the prompt, else the default in the list, at least the minimum the model bills. Models that bill whole seconds are rounded up. | see below |
| Video resolution | the one on the step, also inside its `size`, else the default in the list | the list has no price for it, or `auto` follows the size of a source |
| Frame rate | the one on the step, else the default in the list. The dearer rate counts above the limit in the list, or above 30, and when no frame rate is known | — |
| Sound in a video | the default in the list, or the model's own switch in `modelOpts` | another switch is set that may change the price |
| End frame | the start-to-end price, when the list has one | — |
| Avatar | the length of the voice: `duration` of the step before, or its words at about 2.8 a second. Of two voices, the longer one, or both together when `order` in `modelOpts` lets them take turns. Not below the length that is sent beside the voice. New lips for a clip: the shorter of the clip and the voice. [All rules](SPEC-engine.md#what-the-inputs-of-a-video-step-cost) | there are two voices, the length is [not certain](#the-length-of-the-step-before), or the length that is sent costs more |
| Seedance edits, extensions and motion control | [Billed seconds](SPEC-engine.md#what-the-inputs-of-a-video-step-cost) from the source clip. Edits also bill output seconds on 2.0 (Turbo and Mini) and 2.5 (Standard and Turbo). Extensions bill the added segment too. Seedance 2.5 Flash requires whole source seconds. | the source length is [uncertain](#the-length-of-the-step-before) or includes a fraction of a second on 2.5 Standard or Turbo. A missing length or rate leaves the step unpriced |
| Seedance 2.6 and Flash in reference mode | On Video Edit, the new segment plus the measured reference rounded up to at least two seconds and at least two thirds of the new segment rounded up | the source length is uncertain. An unknown length, a clip over 30 seconds or multiple reference videos leave the step unpriced |
| Measured input or driving video, MAGI 2.5 | Source seconds rounded up within the model’s billing limits. MAGI extensions bill only the new segment and require at least two seconds of source. | the source length is uncertain. A missing length or a clip the model refuses leaves the step unpriced |
| Other video as source | the length that is sent, else `duration` of the step before, or the longer one of the clip and the sound for its lips. The rate is the one for an edit, else the one for a reference video | the length is not sent and [not certain](#the-length-of-the-step-before), it is none that the model lists, the clip and the sound differ in length, the list has a price by the frame, or a price of its own for a clip and does not say that only the new seconds are billed, or it lists no clip among the inputs of the model. Models that bill by the second of source video are `unpriced` when the step before has no `duration`. A price that follows the size of the clip is the one for 1080p, as a guess |
| Music, Remix | the length on the step, held to the range in the list as the run does, else the default in the list, else 30 seconds | the price depends on a length that nobody states |
| Music for a video | the same with the default for a video, but not longer than the video and not below the least length for one. [The rule](SPEC-engine.md#a-picture-or-a-video-for-music) | the length of the video is [not certain](#the-length-of-the-step-before) and matters |
| Speech | the text sent in each [part](#steps-in-parts), or 600 billing units when the text is unknown | the price depends on text that a wire will supply at run time |
| Transcribe | the length of the recording, else 30 seconds. Each of its [parts](#steps-in-parts) on its own | the price depends on it and it is [not certain](#the-length-of-the-step-before) |
| Split song, Sound for video | the seconds that [the run tells](SPEC-engine.md#split-song-and-sound-for-video) for a song or a clip of that length, else for 180 and for 5 seconds | the length is [not certain](#the-length-of-the-step-before) |
| Clean voice | the length of the recording, else 30 seconds. With a sound and a clip wired, Clean voice sends the sound | the price depends on it and it is [not certain](#the-length-of-the-step-before) |
| Price per minute | every started minute unless the transcription terms specify a different rule | — |
| Per song or per sample | the number that is sent, else the default in the list, else the most it allows | the list has no default |
| Price per block of megapixels (Topaz) | the rate of the algorithm for every started block, by the size of the picture and the factor, or by the target size | no algorithm is named and their prices differ, or the size of the picture is not known |
| Price per megapixel of the source (MoGe) | every started megapixel, after the picture is made smaller for the model | the size of the picture is not known |
| A size that follows the picture (Ideogram 4.6) | on `inpaint`, and on `edit` at size `auto`: the price of `4096x4096` for a picture of more than 2048 × 2048 pixels, else that of `auto` | the size of the picture is not known |
| 3D model | the input that is sent (text, picture, several pictures or a mesh) and the chosen variant | what is wired differs from what the model takes |
| Minimum charge | always applied | it is the only price in the list |

The size of a source picture is known when the graph holds the picture itself, in the step or in the Image input before it. Nothing is fetched. Without it the price is that of the smallest picture, so the run can cost more.

For a few video models the list gives only a minimum, and this package has the measured price per second. A picture, clip or voice that goes out to one of them can cost extra, so the price is a guess then.

### Steps in parts

A long text for `tts` and a long recording for `transcribe` go out [in parts](SPEC-engine.md#paid-parts), each a request with a price of its own. Minimum charges and started minutes count for each.

- `requests` is their number when it is above 1, and `note` says it in words, or why the run refuses the step.
- On models that accept links, `requests_at_most` gives the number of requests if NanoGPT cannot open the link. `usd` is then for one request.
- For models that accept Opus, the estimate assumes ffmpeg can write it. A computer where it cannot may need more parts.

For `transcribe`, a reservation of `ceil(verified_input_audio_seconds)` or a `rounding` of `ceil` with a one-second billing increment counts each started second. A 1.2-second recording reserves two seconds, including silence. Multiple uploads use their average length and carry a guess because the cuts can move. A `proportional` rate uses fractional seconds within the minimum and maximum billable limits. For instance, Scribe v3 has a ten-second minimum. These rules apply per request. The final charge comes from the provider's response.

For Speech, a known text wire replaces the saved prompt in the estimate. For models that accept `input` and can speak in parts, `extraJson.input` replaces that text before splitting. A short override goes out verbatim, once.

The same units determine the request limit and the price. A row can specify that each Han character counts twice and each other Unicode code point counts once. A row with both `max_input_bytes` and `per_thousand_utf8_bytes` and no character limit or Han weighting counts UTF-8 bytes. For example, `A日😀` takes eight bytes. Each character stays intact when the executor splits the text.

Qwen Audio 4 ASR accepts only uploaded PCM WAV files. The executor downloads a link itself and converts or splits the recording as needed. Each upload must last 1 to 300 seconds and the whole request must fit in 4 MiB. The estimate never downloads a link.

### The length of the step before

A sound or a clip that the graph holds is as long as its bytes say, when they are WAV, MP3, MP4, FLAC or OGG. A cut by `trim` or `extractaudio` is as long as it is set to, but not longer than what is left of its source. A text that is [known before the run](SPEC-engine.md#checks-before-a-run) can set it. Both are certain.

Otherwise the `duration` of the step is taken as the length of the sound or clip that it hands on, in the form in which it is sent. That is certain only for these:

- an `aupload`, a `vupload` or a `render3d`
- a step that sends the length to a model whose entry in the list takes one

It is a guess when a wire sets the `duration`, `model`, `modelOpts`, one of its options, or `extraJson` of that step, or when its `modelOpts` or `extraJson` can change the length. It is always a guess behind an avatar, which can last as long as its voice instead, and behind music for a wired video, which can end sooner with the video.

### Lengths of video

| Case | Priced as |
| --- | --- |
| A length that the model lists | that length |
| Any other length on the step | what the run sends in its place: the model's default, or the nearest step when the model takes a range in fine steps |
| A length in `modelOpts` between two listed ones | the next one up, as a guess |
| A length in `modelOpts` longer than all listed ones | the length asked for, as a guess |
| A fraction in `modelOpts` where the model takes whole seconds | the next whole second, as a guess |
| No length, and no default in the list | the longest listed one, as a guess |
| Text that is no number, such as `"auto"` | a guess, unless the model lists that text |
| A model without a length setting | Text→Video and Image→Video still send one, so it is a guess where the length changes the price |

MAGIXX bills an edit at the listed edit rate for the source length rounded up and limited to 4–30 seconds. An extension bills the added seconds plus three seconds to read the source. Text and image jobs bill the requested length. The first and last frames and the soundtrack add nothing.

In MAGIXX reference mode the first frame counts as a reference picture. Each reference picture incurs the listed fee and reference audio is free. Each reference video counts for at least two seconds. The estimate adds those lengths, rounds up once and caps the total at 30 seconds. A missing clip length leaves the step unpriced unless that cap is already certain.

Runway Aleph 2 charges for the source video down to fractions of a second. At $0.37 per second, a 5.25-second clip costs $1.9425. An unknown length or a clip outside the listed 2–30 second range leaves the step unpriced.

### Free settings

`modelOpts` and `extraJson` go out with the request and can change the price.

For video steps, a [MAGIXX name](SPEC-engine.md#magixx) in the model setting or in `modelOpts.model` makes the selected model take precedence. An ignored copy of the model name adds no uncertainty to the forecast. Strict mode still leaves a step with nonempty free-form options unpriced.

- Known keys are priced: length, resolution, sound, frame rate, tier, number of samples.
- Keys that look like they change the price make it a guess: another model, a number of outputs, media, a LoRA, a length or size under another name.
- Other keys are not looked at, except with `strict`.
- When a length is in both places, the dearer one counts.

When audio has no explicit length, the estimate can use `supported_parameters.duration.default` if the model leaves the length fixed and lists no other default. For a Speech request that sends `extraJson.duration`, the estimate keeps the higher of the model's default price and the price for the requested duration. With a five-second default at $0.0025 per second, a wire asking for two seconds sends two seconds and estimates $0.0125. A wire asking for eight seconds sends eight seconds and estimates $0.02. Both estimates are guesses, so strict mode leaves them unpriced.

### Always a guess

- A wire sets the model, length, size, shape, frame rate, number, free settings or an option of the model. A model or a text that is [known before the run](SPEC-engine.md#checks-before-a-run) counts as in the run, and that is priced. It is still a guess, because a run can be given another text. Otherwise the saved value is priced.
- The list has the same model id twice with different prices. The dearest counts.
- The list bills in a way that the estimate does not know.
