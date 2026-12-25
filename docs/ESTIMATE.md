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

## The answer

| Key | Meaning |
| --- | --- |
| `usd` | Sum of the steps that could be priced. |
| `priced`, `unpriced` | How many steps are in that sum, and how many could not be priced. With `unpriced` above 0, `usd` is only a part. |
| `guessed` | How many prices are guesses. |
| `exact` | `True` only when every priced step has a fixed price. |
| `items` | One entry per paid step: `node_id`, `type`, `kind`, `model`, `usd`, `exact`, `basis`, `guesses`. |

- `basis` is `"catalog"` when the list gives a price for exactly what the run sends, `"guess"` when it does not, and `None` when there is no price. `guesses` has the reasons in words.
- A guess takes the dearest price that the list allows, where the list sets a bound. Otherwise the run can cost more.
- A price with the basis `"catalog"` can rest on an assumed length, as the table shows. Then `exact` is `False`.
- An `exact` price can still differ from the bill. What was really charged is `cost_usd` in the result.
- Local steps and custom endpoints have no entry.

`wf.estimate(catalogs, strict=True)` leaves guesses out of `usd` and counts them as `unpriced`. It also treats every step with something in `modelOpts` or `extraJson` as a guess. Use it when you charge other people.

## What is priced

The estimate prices what the run sends, with the [same defaults](SPEC-engine.md#empty-lengths-and-sizes). Empty means not set, `0` included.

| Topic | What is priced | A guess when |
| --- | --- | --- |
| Text steps | 1000 tokens in, 500 or `maxTokens` out | a sound or clip is wired in: it is billed by its length. Never exact. `maxTokens` below 1 has no price |
| Decide | the tokens in, twice for `pick`. The price comes from the list `decision`, else from `chat` | never exact |
| Image size | the size on the step, else `1024x1024` | the list has no price for that size |
| Number of pictures | `variations` on Image, up to `max_output_images` in the list (1 when it is not there). One on Edit and Inpaint. Or the fixed number of the model | — |
| Reference pictures | the extra charge in the list | the model bills actual use |
| Video length | the length on the step, else the default in the list, at least the minimum the model bills. Models that bill whole seconds are rounded up. | see below |
| Video resolution | the one on the step, else the default in the list | the list has no price for it |
| Sound in a video | the default in the list, or the model's own switch in `modelOpts` | another switch is set that may change the price |
| End frame | the start-to-end price, when the list has one | — |
| Avatar | the length of the voice: `duration` of the step before, or its words at about 2.8 a second | the length is not known |
| Video as source | `duration` of the step before | not known. Models that bill by the second of source video are then `unpriced` |
| Music, Remix | a length that the model takes, else the default in the list, else 30 seconds | the price depends on a length that nobody states |
| Speech | the text, else 600 characters | — |
| Transcribe | one minute, whatever the real length | — |
| Clean voice | one minute, whatever the real length | — |
| Price per minute | every started minute | — |
| Per song or per sample | the number that is sent, else the default in the list, else the most it allows | the list has no default |
| 3D model | the input that is sent (text, picture, several pictures or a mesh) and the chosen variant | what is wired differs from what the model takes |
| Minimum charge | always applied | it is the only price in the list |

### Lengths of video

| Case | Priced as |
| --- | --- |
| A length that the model lists | that length |
| A length between two listed ones | the next one up, as a guess |
| Longer than all listed ones | the length asked for, as a guess |
| A fraction where the model takes whole seconds | the next whole second, as a guess |
| No length, and no default in the list | the longest listed one, as a guess |
| Text that is no number, such as `"auto"` | a guess, unless the model lists that text |
| A model without a length setting | Text→Video and Image→Video still send one, so it is a guess where the length changes the price |

### Free settings

`modelOpts` and `extraJson` go out with the request and can change the price.

- Known keys are priced: length, resolution, sound, frame rate, tier, number of samples.
- Keys that look like they change the price make it a guess: another model, a number of outputs, media, a LoRA, a length or size under another name.
- Other keys are not looked at, except with `strict`.
- When a length is in both places, the dearer one counts.

### Always a guess

- A wire sets the model, length, size, number or free settings. The saved value is priced.
- The list has the same model id twice with different prices. The dearest counts.
- The list bills in a way that the estimate does not know.
