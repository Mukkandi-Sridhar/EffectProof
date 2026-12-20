"""EffectProof: auto-generated write-effect verifiers for AI agents.

Draft read-back checks for every write tool from its spec, keep only the ones
that hold on clean runs, and use them live to stop false "done" reports and
duplicate writes.
"""

from .checks import Check
from .contracts import ContractSet
from .middleware import AmbiguousToolError, Claim, GuardConfig, GuardedToolbox, reconcile
from .mining import Observation, Recorder, mine, unmined
from .spec import ToolSpec, load_specs
from .synth.heuristic import Draft, draft_checks
from .verifier import Verdict, Verifier

__version__ = "0.1.0"

__all__ = [
    "AmbiguousToolError", "Check", "Claim", "ContractSet", "Draft", "GuardConfig", "GuardedToolbox",
    "Observation", "Recorder", "ToolSpec", "Verdict", "Verifier", "draft_checks", "load_specs", "mine",
    "reconcile", "unmined", "__version__",
]
