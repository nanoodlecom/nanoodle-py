# Pay for a model request in Nano with Python

[NanoGPT's x402 option](https://nano-gpt.com/x402) allows an individual
request to return an invoice. The CLI can show the address and invoice URI.
You decide whether to authorize the payment from your wallet.

## A free first run

Use Python 3.11 or later and install the package with `python -m pip install -e .` from the repository root.
Run these examples from the repository root. Download
[greeting.json](https://nanoodle.com/guide/greeting.json) into that folder.
This file has only local steps. Use it to check the setup without paying,
connecting a wallet or supplying an API key.

```bash
python -m nanoodle inspect greeting.json
python -m nanoodle run greeting.json --input "n2.text=reader!" --pay
python examples/x402/pay_with_print.py greeting.json Welcome
python examples/x402/pay_with_wallet.py greeting.json Welcome
```

The CLI run prints `Hello, reader!`. Both scripts change the first Text
input to `Welcome` and print `Welcome, world!`. None of these commands
should request an invoice. The [payment tests](../../tests/test_x402.py)
exercise the invoice and completion responses locally.

## How the flow works

1. With `--pay` the CLI ignores the configured NanoGPT key. For a model
   call, the client requests an invoice using `x-x402: true`.
2. If the server returns HTTP 402 with a Nano option, the library passes
   the invoice to your `payment` callback. The display examples show the URI.
3. Review the payment ID, destination, amount and expiry. Only authorize
   a payment you intend to make. The supplied scripts never sign a transfer.
4. The client waits for confirmation. The service can return the saved
   result or ask the client to repeat the request with the payment ID.
   An error or timeout alone cannot tell you whether a transfer went through.

For library use, keep the callback separate from your credentials.
In Python, set `api_key=""`. An omitted value or `None`
can pick up `NANOGPT_API_KEY` from the environment and charge that account.
The [setup in the README](../../README.md#no-account-at-all-pay-per-run-in-nano-x402)
shows how to load the graph with the key disabled.

## Try the poster workflow

**This example can spend XNO.** Save the [poster starter](https://raw.githubusercontent.com/nanoodlecom/nanoodle-js/main/templates/starter-graph.json) as `noodle-graph.json`.
The starter's `Text` input supplies the idea for a text model. Its prompt
then goes to an image model. Check both model IDs and the current rates.
Each paid request can have its own invoice.

```bash
python -m nanoodle inspect noodle-graph.json
python -m nanoodle run noodle-graph.json --input Text="a cozy ramen shop on a rainy night" --pay --out ./noodle-out
```

Open the image at the path printed by the CLI. To adapt this example, use
`inspect` to check the input name of your own graph. The two scripts below
expect a public input named `Text` when you give them a second argument.

- [Display the invoice](./pay_with_print.py) prints the address and invoice URI
  and waits for the payment. It saves returned media under `noodle-out`.
- [Inspect the callback](./pay_with_wallet.py) shows the invoice fields and
  leaves signing to you. Without a payment it will wait until the request
  times out or the invoice expires. It reports media types without saving files.

## Invoice shape

The callback receives a dictionary with these fields.

| Field | Meaning |
|---|---|
| `scheme` | always `"nano"` |
| `paymentId` | e.g. `pay_…` |
| `payTo` | `nano_…` destination address |
| `amountRaw` | integer raw units as a **string** (1 XNO = 10³⁰ raw) |
| `amount` | human string, e.g. `"0.00018406 XNO"` |
| `amountUsd` | USD estimate (float) or `None` |
| `uri` | ready-to-scan/click `nano:ADDRESS?amount=RAW` |
| `expiresAt` | epoch **ms** (or `None`) |
| `statusUrl` | poll deposit status |
| `completeUrl` | settle / fetch the stored result |
| `explorerUrl` | block explorer link when present |
| `description` | optional |
| `requestHash` | optional request binding |

Use `parse_nano_invoice(body, base_url)` from `nanoodle`.

## Before retrying

Inspect `result.payments`, or the CLI's `--json` output, for the original
payment ID and callback status. Check the payment status and your wallet
before authorizing another transfer. A callback can display an invoice
without paying it, or raise an error after the wallet submitted payment.
Keep seeds and private keys outside the workflow, callback arguments and
logs.

## Sibling package

Same examples for JavaScript (with terminal QR): [nanoodle-js/examples/x402](https://github.com/nanoodlecom/nanoodle-js/tree/main/examples/x402).
