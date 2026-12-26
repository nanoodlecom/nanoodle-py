"""nanoodle — re-execute nanoodle (https://nanoodle.com) workflow saves against NanoGPT.

Python 3.11 or later. Sprite nodes run in-process using the standard library and Pillow image codecs.

    from nanoodle import Workflow
    wf = Workflow.load("noodle-graph.json", api_key="...")
    result = wf.run({"Text": "a cozy ramen shop"})
    result["Image"].save("out.png")

wf.inputs, wf.outputs and wf.settings describe a workflow. Failures are NanoodleError with a
stable code. The specs are in the docs folder of this package: SPEC-io.md (inputs, outputs,
settings), SPEC-engine.md (running, errors, cost) and SPEC-format.md (the saved file).
"""

# edit models whose image ports are ORDERED roles — a caller building graphs needs the slot order
from .engine import IMG_INPUT_ROLES
from .errors import GatedOutputError, NanoodleError, RunError, UnsupportedNodeError
from .estimate import Estimate, estimate_graph_cost
from .iodef import InputSpec, OutputSpec, SettingSpec
from .media import MediaRef, media_from_file
from .paid_parts import PaidParts
from .parts_folder import PartsFolder
# prompt length caps — a caller doing its own orchestration needs the same trim-and-say-so
from .prompt_caps import (PROMPT_CAPS, fit_prompt_text, is_prompt_too_long,
                          prompt_cap, prompt_cap_from_error)
from .share import decode_share_fragment, decode_share_url, is_share_ref, share_fragment_of
from .workflow import NodeRun, RunResult, Workflow
from .x402 import parse_nano_invoice

__version__ = "0.13.0"

__all__ = [
    "Workflow", "RunResult", "NodeRun",
    "MediaRef", "media_from_file", "PaidParts", "PartsFolder",
    "NanoodleError", "UnsupportedNodeError", "RunError", "GatedOutputError",
    "InputSpec", "OutputSpec", "SettingSpec",
    "IMG_INPUT_ROLES",
    "PROMPT_CAPS", "prompt_cap", "fit_prompt_text", "is_prompt_too_long",
    "prompt_cap_from_error",
    "decode_share_url", "decode_share_fragment", "is_share_ref", "share_fragment_of",
    "parse_nano_invoice",
    "Estimate", "estimate_graph_cost",
    "__version__",
]
