---
name: poster-generator
description: Generate a poster image from a short idea — an LLM expands the idea into a detailed image prompt, then an image model renders it. Use when the user asks for a poster, illustration, or promo image from a one-line concept.
---

# Poster generator

Use this skill when someone wants a poster from a short idea. A Text step
named `Idea` supplies the brief. A language model writes an image prompt,
then an image model returns `Poster`. Both model steps can spend NanoGPT
credit. Check the requested subject, style and exact lettering before running.

Use Python 3.11 or later. Install the `nanoodle` package with
`python -m pip install nanoodle`. This also installs Pillow.

## Inspect first

From the folder containing this file, inspect the saved workflow for free.

```sh
python -m nanoodle inspect workflows/poster.noodle-graph.json
```

Check for `Idea` (`n1.text`), optional `System prompt` (`n2.system`) and the
output `Poster`. Inspect `n2.model`, `n3.model` and `n3.size`. Confirm the
current price and that the user intends to run a paid generation.

## Run the paid example

Use `NANOGPT_API_KEY` from the environment. Keep the key out of prompts,
commands and output. If using an approved environment file, add
`--env-file .env` when the key is unset. Existing environment variables take precedence.

Replace the example idea with the user's brief. Pass the entire input as
one argument. When invoking the CLI from code, use an argument list so
a quote or dollar sign in the brief stays part of the text. Pick an empty
output folder to avoid replacing a previous run.

```sh
python -m nanoodle run workflows/poster.noodle-graph.json \
  --input "Idea=a paper dragon above a rainy market" \
  --out ./poster-out --json
```

For a custom writing instruction, append a second input such as
`--input "System prompt=Describe a woodcut in two sentences."`

## Review the result

1. Check the exit status and the JSON `errors` list. On failure, report
   any recorded cost and completed work before considering another run.
2. Read `outputs.Poster.file` for the saved file. Its extension depends on the
   image format. Open it and compare the subject and lettering with the brief.
3. Return the file path and the reported `costUsd`. If `costExact` is false,
   explain that part of the cost was unavailable.

NanoGPT listed `nano-banana-2-fast` at $0.045 for one 2K image on 12 December
2026. The prompt writer adds a variable text charge. Check the current price
before running and report the actual cost from the result.
