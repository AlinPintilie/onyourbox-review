"""Prompt templates: ``prompts/<lang>/<task>.yaml`` (Jinja2), user overrides in ~/.onyourbox-review/prompts.

Each file has ``version``, ``system`` and ``user``. Lookup order: user dir/<lang>, packaged/<lang>,
user dir/en, packaged/en. The version and the rendered text both enter the LLM cache key.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

import yaml
from jinja2 import Environment, StrictUndefined

from ..config import default_home

LANGUAGE_NAMES = {"en": "English", "ro": "Romanian", "fr": "French", "de": "German", "es": "Spanish",
                  "it": "Italian", "pt": "Portuguese", "nl": "Dutch", "hu": "Hungarian"}

_env = Environment(undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=False)


@dataclass(frozen=True)
class Prompt:
    task: str
    lang: str
    version: str
    system: str
    user: str
    origin: str

    def render(self, **ctx) -> tuple[str, str]:
        ctx.setdefault("language", LANGUAGE_NAMES.get(ctx.get("lang", self.lang), "English"))
        ctx.setdefault("focus", "")  # optional profile focus; user prompt overrides may predate it
        return _env.from_string(self.system).render(**ctx).strip(), _env.from_string(self.user).render(**ctx).strip()


@lru_cache(maxsize=None)
def load(task: str, lang: str = "en") -> Prompt:
    for lg in dict.fromkeys([lang, "en"]):
        user = default_home() / "prompts" / lg / f"{task}.yaml"
        if user.exists():
            text, origin = user.read_text(encoding="utf-8"), str(user)
        else:
            res = resources.files("review_engine.prompts").joinpath(lg, f"{task}.yaml")
            if not res.is_file():
                continue
            text, origin = res.read_text(encoding="utf-8"), f"builtin:{lg}/{task}"
        d = yaml.safe_load(text)
        return Prompt(task, lg, str(d.get("version", "1")), d["system"], d["user"], origin)
    raise FileNotFoundError(f"no prompt for task {task!r}")
