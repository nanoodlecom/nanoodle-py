# Vector conversion and chained video workflows

Use the [current runner](https://github.com/nanoodlecom/nanoodle-py#install) and the same saved files
as the editor. **Inspect** reads these files without making a model call.
**Run** can spend credit and send your inputs to the selected services.

## Convert a raster image into SVG

[See the saved dragon sticker](https://nanoodle.com/guide/examples/sketch-to-svg)
or [open the workflow](https://nanoodle.com/#field=dragon-svg).
The full example uses two model calls. Text describes the sticker, Image
draws a raster picture, and Edit traces the picture into vector paths.
To change the drawing, edit `concept.text`. To check the result, open the
SVG in a vector editor. Try recoloring one shape and zoom into the edges.

### Start with your own image

If you already have a drawing, skip the image generation step. Save this
workflow as `trace.json`. It has one file input named `Source` and one
output named `Vector`.

```json
{
  "v": 1,
  "nodes": [
    {"id": "source", "type": "upload", "name": "Source", "x": 40, "y": 40, "fields": {"image": ""}},
    {
      "id": "vector", "type": "edit", "name": "Vector", "x": 400, "y": 40,
      "fields": {
        "model": "ideogram/vector",
        "prompt": "",
        "modelOpts": {"vector_operation": "convert", "mode": "default"}
      }
    }
  ],
  "links": [
    {"id": "l1", "from": {"node": "source", "port": "image"}, "to": {"node": "vector", "port": "image"}}
  ]
}
```

Check your file before running.

```bash
python -m nanoodle inspect trace.json
```

**Paid conversion.** Put your drawing in `sticker.png` next to the JSON.
Set `NANOGPT_API_KEY` in the environment. Use an empty folder for the result.

```bash
python -m nanoodle run trace.json --input Source=@sticker.png --out ./traced
```

Open the file reported for `Vector`. An SVG response has media type
`image/svg+xml` and should save as `Vector.svg`. Keep those bytes intact.
A local step such as Resize can use it too. That needs Chromium.

For `ideogram/vector`, the `convert` operation accepts a blank instruction
when you supply the image. To generate a drawing from words, use an Image
step with a prompt and the generation operation. Put model-specific options
in `fields.modelOpts`. Set `seed` and the number of variations on the node.
The runner controls routing, credentials, source files and response format.

## Extend one generated clip twice

[Open the paper boat example](https://nanoodle.com/#field=extend-a-shot)
or [download the JSON](https://nanoodle.com/examples/field-notes/extend-a-shot.json).
Save it as `extend-a-shot.json` and inspect it locally.

```bash
python -m nanoodle inspect extend-a-shot.json
```

| Stage | Input to edit | How it works |
| --- | --- | --- |
| Opening | `shot.text` | Grok Imagine 1.5 Lite creates five seconds of the boat moving along the gutter. |
| First extension | `beat1.text` | H3 Max Turbo extends the opening with a small drop. |
| Second extension | `beat2.text` | A second H3 step continues the previous result into a puddle. |
| Music | `score.prompt` | Mureka creates the instrumental bed. |
| Soundtrack | The last video and the score | A local step combines the files. Read the output of `final`. |

The full example has **four model steps**. Check their current rates before
running. The local Soundtrack step needs [media tools](SPEC-engine.md#local-media).
Watch the joins near five and ten seconds. Check that the boat keeps moving
in the same direction and that you can hear the score through the ending.

When building this chain, wire each `video` output to the next `video`
input. Both `minimax/h3-max-turbo/extend-video` steps use
`fields.modelOpts.output` set to `"extended"`. The second extension needs
the whole first result. Changing the mode can change what the next step sees.

A provider can return a relative content path for an earlier clip. The
runner resolves that path before sending the clip to the next step. It
can follow a redirect to a file URL or inline a small direct response.
If the file exceeds the inline limit, check whether the service offers a
hosted file URL. Keep authenticated content paths out of shared graphs.

The [SVG tests](https://github.com/nanoodlecom/nanoodle-py/blob/main/tests/test_vector_image.py) and
[video handoff tests](https://github.com/nanoodlecom/nanoodle-py/blob/main/tests/test_content_url.py) use local responses. To compare
saved results with the graph, see the
[dragon](https://nanoodle.com/guide/field-notes/#dragon-svg) and
[paper boat](https://nanoodle.com/guide/field-notes/#extend-a-shot) field notes.
