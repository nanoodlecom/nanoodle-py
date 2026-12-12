# Find the inputs, settings and outputs of a workflow

Start with [greeting.json](https://nanoodle.com/guide/greeting.json). Save
it next to the script. You can also [copy the JSON](SPEC-format.md).
The example runs locally and does not require a key.

| What you want to change | Where to look | Greeting example |
| --- | --- | --- |
| Content for this run | `wf.inputs` | `n1.text` and `n2.text` supply the words |
| How a step works | `wf.settings` | `n3.sep` separates the words |
| The final value | `wf.outputs` | `Greeting` names the output of `n3` |

Save this as `greet.py`. Install `nanoodle` in your Python environment and
run `python greet.py` from the directory containing the JSON.

```python
from nanoodle import Workflow

wf = Workflow.load("greeting.json")
for entries in (wf.inputs, wf.settings, wf.outputs):
    print(", ".join(entry.key for entry in entries))
result = wf.run(
    {"n2.text": "reader!"},
    settings={"n3.sep": " — "},
)
print(result["Greeting"])
```

You should see four lines.

```text
Text, Text 2
n3.sep
Greeting
Hello — reader!
```

Run without overrides and the original `Hello, world!` returns. These
arguments only affect one run. They leave the saved file untouched.

## Choose a name

The first two inputs share the label `Text`. Their public keys are `Text`
and `Text 2`. `n2.text` addresses the second field directly. It still works
after renaming the card, as long as you keep its ID and field.

- **For a form**, display the keys and defaults from `wf.inputs`. A custom
  card name can become its input key. When labels or IDs collide, the
  runner makes unique keys. Read the returned list to see the final names.
- **For a script**, prefer `nodeId.field`. A bare node ID is useful when
  the node has just one input. A friendly name, label or bare field can
  be ambiguous. If lookup fails, use the exact public key or address.
- **For settings**, inspect `wf.settings`. Use the qualified key, especially
  when two steps have settings called `model`, `duration` or `size`.
  A setting can change the request, cost or supported inputs.

### How names are resolved

The runner trims surrounding whitespace and usually ignores case. Use the
original spelling of node IDs, especially if two differ only in case.
For an input, it tries these forms in order.

1. The public key shown by `inspect`, such as `Text 2`.
2. A node ID with its field, such as `n2.text`, or the node ID alone
   when the node exposes just one input.
3. The node's custom name when it identifies an input.
4. A unique label or field name.

Here `Text` matches the first public key, but the bare field name `text`
looks the same to the runner. Use `n2.text` for the second value. A custom
name usually labels a node's sole required input. Duplicate names get
suffixes. Settings use a separate lookup. A qualified ID comes first,
then a display name plus field, then a unique field or label. A wired
setting cannot be overridden.

See [`iodef.py`](../src/nanoodle/iodef.py) and the
[name resolution tests](../tests/test_io_interface.py).

## Why a field might be missing

A public input is a field the workflow exposes to its caller. A wire
already supplying that field usually removes it from the form. For
example, in the [poster starter](https://github.com/nanoodlecom/nanoodle-js/blob/main/templates/starter-graph.json),
change the first Text step to supply a different idea. The downstream
prompts receive values from wires.

| Step | Inputs you can expect when available |
| --- | --- |
| Text or Choice | `text` or `selected`. Choose a line from the saved `options`. |
| File input | `image`, `audio`, `video` or `model` for a 3D file |
| LLM | `prompt` and an optional `system` message |
| Image, Text→Video, Music, Remix audio or Speech | `prompt` |
| Inpaint | `prompt` and any unwired `image` and `mask`. White marks the area to repaint. |
| 3D model | `prompt` or `image`, depending on the selected model, catalog and wires |
| Custom endpoint | `prompt`, optional when the `text` port already receives a wire |

An author can mark a node's inputs optional with `fields.optional` or
remove its public inputs with `fields.locked`. Saved values can provide
defaults. A required field can already be filled. An optional field can
still be necessary for a particular model or combination of inputs.

## Find the result

A step with output ports and no outgoing links supplies a final result.
Use the keys in `wf.outputs`. A custom name such as `Greeting` takes
precedence over the operation's title. Duplicate names receive suffixes.
You can also retrieve this result by the node ID, `n3`.

Examine `result.nodes` to trace intermediate steps, secondary outputs and
skipped routes. For example, Video → frames can return `frame1` through
`frame48`. The first still alone does not tell you how many frames
actually decoded. A sprite animation may have both a preview image and
a video. A model can return fewer assets than its list of output ports.

See [the node and port reference](SPEC-format.md#node-types-and-ports) and
[the runner guide](SPEC-engine.md) before sending any inputs to a service.
Keep your NanoGPT key outside workflow files. For model calls the runner
can read `NANOGPT_API_KEY` from the environment. A custom endpoint has its
own URL and authentication.
