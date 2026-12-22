# Give a coding agent a workflow

A skill pairs a saved workflow with a file called `SKILL.md`. That file
tells the agent when to use the workflow, what input to supply and what
result to return. Start with a free greeting so you can check the whole
process before adding paid models.

Use Python 3.11 or newer. Install the package with `python -m pip install nanoodle`. See the
[installation guide](https://github.com/nanoodlecom/nanoodle-py#install) for source builds.

## 1. Save a small workflow

Create a `greet-reader` folder and download
[greeting.json](https://nanoodle.com/guide/greeting.json) into it.
You can also [copy the JSON](SPEC-format.md#a-complete-local-example).
When using your own workflow, open it in the editor and choose **Save**.
Review the saved file for personal data, uploaded media and credentials
before sharing it with an agent.

## 2. Inspect the public names

From `greet-reader`, run the first command. The second command checks the
answer without a model, key or payment.

```sh
python -m nanoodle inspect greeting.json
python -m nanoodle run greeting.json --input "n2.text=reader!"
```

Look for `Text` (`n1.text`), `Text 2` (`n2.text`) and the output `Greeting`
(`n3`). You should see `Hello, reader!`. The direct address `n2.text`
keeps working if you give the card a different display name.

## 3. Write the instructions

Save this entire block as `SKILL.md` alongside `greeting.json`. The name
and description help the agent decide when it applies.

````markdown
---
name: greet-reader
description: Run the local nanoodle greeting when someone asks to test a name in the saved example.
---

# Greet a reader

Work in the folder containing this skill. Use the person's name in place
of reader. Keep the trailing exclamation mark and pass the input as one
argument. No API key or payment is needed.

```sh
python -m nanoodle run greeting.json --input "n2.text=reader!"
```

Return the text named Greeting. For reader, expect Hello, reader!
If the command fails, report the error and check the input with
`python -m nanoodle inspect greeting.json`.
````

## 4. Try a second value

Place the folder where your agent looks for project skills. Keep both
files together. Ask it to greet Rosa with the saved example and look for
`Hello, Rosa!`. If you use a different graph, update the input keys and
expected outputs from [the inspection results](SPEC-io.md).

## 5. Adapt the poster example

[Read the poster skill](https://github.com/nanoodlecom/nanoodle-py/blob/main/examples/agent-skill/poster-generator/SKILL.md) and
[its workflow](https://github.com/nanoodlecom/nanoodle-py/blob/main/examples/agent-skill/poster-generator/workflows/poster.noodle-graph.json). The graph uses a text model to turn
an idea into a prompt, then an image model to paint it. To install the
example with the [skills CLI](https://github.com/vercel-labs/skills), use
a terminal with Node.js and npm. The first command lists the skills and
the second lets you choose where to install the example.

```sh
npx skills add nanoodlecom/nanoodle-py --list
npx skills add nanoodlecom/nanoodle-py --skill poster-generator
```

The JavaScript and Python versions use the same skill name and graph.
Pick one per installation folder. The skills CLI installs the instructions
and JSON. The Python runner still needs to be available where the agent
uses it.

From the installed `poster-generator` folder, check the names before paying.

```sh
python -m nanoodle inspect workflows/poster.noodle-graph.json
```

| What to check | Expected name |
| --- | --- |
| Poster idea | `Idea` or `n1.text` |
| Optional instructions for the text model | `System prompt` or `n2.system` |
| Model IDs and image size | `n2.model`, `n3.model` and `n3.size` |
| Result | `Poster` |

**Paid run.** This command sends the idea to NanoGPT. Check the prices of
both models, use a fresh output folder and supply `NANOGPT_API_KEY` through
the environment. Keep it outside the workflow and the skill file.

```sh
python -m nanoodle run workflows/poster.noodle-graph.json \
  --input "Idea=a paper dragon above a rainy market" \
  --out ./poster-out --json
```

Read the JSON result on standard output. Check `errors` and look for
`outputs.Poster.file`. Open that file and compare it with the requested idea.
Use the path the CLI returned because the image format can vary.
Report `costUsd` with `costExact` so the user knows whether any charges
were missing.
