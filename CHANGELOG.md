# Changelog

## 0.10.0 (unreleased)

The Python, JavaScript and Rust executors now follow one contract for requests, results, error codes and the command line.

### Changes you may notice
Command line
- **Wrong usage exits with 2.** An unknown flag, a missing value, or `--input` without `NAME=` used to exit with 1 in some cases. Failed runs still exit with 1. Flags can no longer be shortened (`--max-con`).
- **A key in `--env-file` wins over `NANOGPT_API_KEY`.** The variable used to win. The CLI warns when the two differ, and refuses a file without a key. Other variables in the file still count only when they are not set.
- **A failed run prints and saves the outputs that finished**, also without `--json`. It used to print only the error.
- **`@file` is read by the kind of the input**, not by the file's name. `prompt.png` for a text input is text. `@@` starts a value with a literal `@`.
- `--json` always prints one report with the same keys, also for a run that never started: new are `contract`, `runError`, `warnings`, and `code` and `nodeId` in `errors`. `node_id` stays. A refused run names the step in `errors`.
- An output that could not be saved is an error with the code `output-save-failed` and the result's URL, which can be a signed link. stderr does not show the link.
- `--submit-timeout-ms 0` means no limit.
- Ctrl-C and SIGTERM save finished outputs and print the normal report. The job ID of a video, 3D or music step is printed as soon as it is known, also with `--json`.

Running
- **At most 32 steps work at once.** Pass `max_concurrency` to `run()` to change it.
- **A run that is certain to fail stops before anything is billed**: a step with no model, a Choice without options, a list given as text, a missing ffmpeg or Chromium, an unusable `--out` folder. Steps behind a gate or branch, or with `onError: "skip"`, are not checked in advance.
- **`cost_exact` is `False` only when a request that can bill was sent and no price came back.** A custom endpoint is not NanoGPT spending, so it never makes the total inexact.
- **A slow answer is waited for up to 30 minutes.** Set `timeouts={"submit": seconds}` to change it. A request that can bill is still never sent twice.
- **The API key never follows a redirect to another host.** Such a request fails with the code `redirect`. Links from a custom endpoint are never fetched with the key.
- **A picture, portrait or sound wired to a model that the catalog says cannot take it is refused before paying.** Extra references that a video model has no place for are left out, with an entry in `result.notices`.
- Without a catalog, `resolution` is not sent for video. Pass the model list to send it.
- A job is given up after 60 status checks in a row that fail or name no known status, with the code `poll-timeout` and the job ID.
- Settings outside their limits are refused with the code `invalid-setting`. A saved number that is not a number counts as unset.
- Text outputs are always text, and numbers in them are written as in JavaScript (`5`, not `5.0`).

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
- The specs are installed with the package. `python -m nanoodle --help` ends with where they are.
- `NANOGPT_BASE_URL` in the CLI.

### Fixed
- Ctrl-C could be ignored when it arrived at the end of one of the run's short waits, in about one run in a hundred under load.
- Share links that a chat app damaged, or that hold several gzip members or a byte-order mark, are read as the JavaScript version reads them.
- Resizing, WAV trims and joins of matching MP4 clips no longer need ffmpeg. Videos use the first H.264 encoder that works.
- Stopped local steps leave no ffmpeg process and no temporary folder behind.
- A finished result is fetched again after a passing error, up to three times.
- Runs, estimates and input lookups of large graphs take time proportional to their size.
