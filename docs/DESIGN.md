# How the Python runner works

Use this page to follow one example from the saved file to a result,
or to find the code behind a step. For installation, start with the
[README](../README.md).

## Follow the greeting

Save [greeting.json](https://nanoodle.com/guide/greeting.json) in the
directory where you will run these commands. You can also
[copy the entire file](SPEC-format.md#a-complete-local-example). The
example needs no key, model, browser or media tools.

```bash
python -m nanoodle inspect greeting.json
python -m nanoodle run greeting.json --input "n2.text=reader!"
```

The first command shows two inputs, one output and the separator setting.
The second produces `Hello, reader!`. Run it again without `--input` to
get the saved greeting.

| Stage | What happens in this example | Implementation |
| --- | --- | --- |
| Load | Read two Text nodes, one Join and two links. Normalize IDs and check the ports. | [`graph.py`](../src/nanoodle/graph.py) |
| Inspect | Expose `n1.text`, `n2.text` and `n3.sep`. Both Text nodes feed Join, so only Join is a final output. | [`iodef.py`](../src/nanoodle/iodef.py) |
| Run | Apply the override to a copy. The two Text steps can run independently. Join waits for both. | [`workflow.py`](../src/nanoodle/workflow.py) |
| Join | Read `a` and `b` in port order. Insert the saved comma and space. | [`engine.py`](../src/nanoodle/engine.py) |
| Read | Use the output name `Greeting` or the node ID `n3`. | [Working example](SPEC-io.md) |

## Integrate the runner

Use Python 3.11 or later. The [package](../pyproject.toml) installs Pillow.
Render 3D also needs the `render3d` extra and Chromium. For video editing
and other tool requirements, see [local media](SPEC-engine.md#local-media).

- **Load.** Use `Workflow.load("greeting.json")` for a file or
  `Workflow.from_dict(data)` for a parsed object.
- **Inspect.** Read `wf.warnings` before running. Each public input has
  a `key`, `node_id`, `field`, `label`, `kind`, `optional` and a default
  (`default`). Choices also have `options`. Use `wf.settings` for configuration
  and `wf.outputs` to find the final steps and their ports.
- **Run.** `wf.run(inputs, settings=overrides)` returns synchronously.
  Set `timeout` in seconds and use `on_progress` for events. Keep the
  node ID with each event because independent steps can finish in any order.
- **Read.** `result["Greeting"]` returns a string. A media value is a
  [MediaRef](../src/nanoodle/media.py). Read `url` and `mime`, call
  `ref.bytes()` for the content or `ref.save(path)` to save it.
  Use `media_from_file(path)` to supply your own input.
- **Check cost.** Read `result.cost_usd` with `result.cost_exact`. If the
  latter is false, the sum covers only the charges the service reported.
  `remaining_balance` is the last reported balance. Check `prompt_trims`
  to see where a prompt was shortened.

## What happened to a missing result?

Read `result.nodes` by node ID. Each record has a status and, when
available, the step's output ports in `out`.

| Status | What to check |
| --- | --- |
| `done` | Read the actual port values. A step may have returned several files. |
| `gated` | A Decide gate answered no. It ran and may have incurred a charge. Read `result.gated` for the reason. |
| `skipped` | A comment, closed gate or inactive branch can leave a step unexecuted. A closed gate records its ID in `gated_by`. |
| `error` | Read `result.errors` and start with the first failing dependency. A later step may only be reporting an upstream failure. |

A closed gate alone lets the run finish normally. Looking up an output the
gate suppressed raises `GatedOutputError`.
If a final step fails, catch `RunError` and inspect its `result` for partial
outputs and charges.

A video, 3D or music step records the provider's job ID in `run_id` as soon as
the paid submit returns it (the progress callback also gets a `node-run-id`
event, and the CLI's `--json` shows it as `runId`). A step that timed out keeps
it: the job may still finish, and bill, on NanoGPT's side. Invalid inputs or wiring can fail before a run even
starts. See [execution order](SPEC-engine.md#execution-order).

## Services and tests

The greeting stays local. NanoGPT model calls need authorization, usually
via `NANOGPT_API_KEY` in the runner environment. The optional payment
callback can authorize a real payment. Custom endpoints use their own
URL and credentials. Review the destination before sending private inputs.

The [request tests](../tests/test_smoke.py) use a local server
to inspect the actual request bodies without spending credit. To supply
a test client, pass `base_url` and `http` as load options.
Inspect [`transport.py`](../src/nanoodle/transport.py) for the transport and
[the execution guide](SPEC-engine.md#model-requests) for the request paths.

Run the documentation tests from a source checkout.

```bash
python -m unittest tests.test_workflow_reference
```
