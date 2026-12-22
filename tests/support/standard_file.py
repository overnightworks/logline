"""The shipped `standard.json` as data, free of any adapter import."""

import json
from importlib.resources import files

RULES = json.loads(files("logline").joinpath("standard.json").read_text(encoding="utf-8"))
