"""What the control plane and the job worker agree on about evals."""

import uuid
from typing import Literal

# `judge` asks a model, and the others compare text.
Scorer = Literal["exact", "contains", "json_field", "judge"]

# Sends the requests of all runs and pays for them. Fixed, so that it survives a change of its name.
EVAL_TEAM_ID = uuid.UUID(int=3)
