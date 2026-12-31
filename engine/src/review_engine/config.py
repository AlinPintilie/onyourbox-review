"""Run configuration and review profiles.

Defaults live in code and in ``profiles/*.yaml``; users override them with their own YAML files.
The hash of the effective configuration goes into the run manifest (determinism contract).
"""

from __future__ import annotations

import hashlib
import json
import os
from importlib import resources
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from .review.findings import Severity


def default_home() -> Path:
    override = os.environ.get("ONYOURBOX_REVIEW_HOME") or os.environ.get("TANDEM_REVIEW_HOME")
    if override:
        return Path(override)
    home = Path.home() / ".onyourbox-review"
    previous = Path.home() / ".tandem-review"
    return previous if not home.exists() and previous.is_dir() else home


class SimilarityConfig(BaseModel):
    k: int = 5  # words per k-gram
    window: int = 4  # winnowing window; guarantees detection of matches >= k + window - 1 words
    min_words: int = 8  # shorter matches are ignored
    identical: float = 0.95
    near_identical: float = 0.80
    max_gap: int = 3  # words skipped on either side when re-synchronising an alignment
    # a short passage that matches many different sources is a common phrase, not copying
    common_phrase_sources: int = 3
    common_phrase_max_words: int = 25
    # matches below this length are highlighted and scored, but produce no finding when the source is cited
    finding_min_words: int = 12


class SectionRule(BaseModel):
    name: str
    pattern: str  # case-insensitive regex matched against heading text
    severity: Severity = Severity.minor
    message: str


class MentionRule(BaseModel):
    name: str
    pattern: str  # case-insensitive regex searched in body text
    severity: Severity = Severity.minor
    message: str


class Profile(BaseModel):
    id: str
    title: str
    description: str = ""
    citation_order: Literal["sequential", "any"] = "any"
    required_sections: list[SectionRule] = Field(default_factory=list)
    required_mentions: list[MentionRule] = Field(default_factory=list)
    severity_overrides: dict[str, Severity] = Field(default_factory=dict)
    # what a reviewer of this kind of paper looks at; given to the AI section review and report
    reviewer_focus: str = ""
    editorial_preferences: dict[str, str] = Field(default_factory=dict)
    excluded_sections: list[str] = Field(
        default_factory=lambda: [
            r"author(s')? contributions?", r"contributions", r"disclosures?", r"conflicts? of interest",
            r"competing interests?", r"acknowledg(e)?ments?", r"funding", r"additional information",
            r"ethic(s|al)", r"data availability", r"declarations?", r"consent", r"abbreviations",
            r"publisher['’]?s note", r"supplementary (material|information|data)", r"informed consent",
            r"institutional review board", r"generative ai", r"orcid",
            r"date despre autor(?:i)?", r"biografii(?:le)? autorilor", r"author biographies",
        ]
    )  # regexes on heading text: boilerplate sections excluded from similarity
    reference_sections: list[str] = Field(
        default_factory=lambda: [
            "references", "reference list", "bibliography", "literature cited", "works cited",
            "references and notes", "notes and references", "references cited", "cited literature", "literature",
            "bibliografie", "referințe", "referinte", "referințe bibliografice",
            "referencias", "referencias bibliográficas", "bibliografía", "referências", "referências bibliográficas",
            "bibliografia", "riferimenti bibliografici", "bibliographie", "références", "références bibliographiques",
            "literaturverzeichnis", "literatur", "literatuur", "referenties", "piśmiennictwo", "literatura",
            "irodalom", "irodalomjegyzék", "литература", "список литературы",
        ]
    )


class LLMConfig(BaseModel):
    """Which AI the reviews use.

    ``source: builtin`` (the default for new installs): models from the app's catalog, run by the bundled
    llama-server (review_engine.local); ``model`` is a catalog id ("" = no chat model). ``source: server``: the
    user's own OpenAI-compatible server (LM Studio, Ollama, llama.cpp, vLLM...) at ``base_url``.
    """

    source: Literal["builtin", "server"] = "server"  # files written before built-in models existed: their server
    base_url: str = "http://localhost:1234/v1"
    api_key: str = "local"
    model: str = ""  # chat model id as the server names it
    embed_model: str = ""  # embedding model id (multilingual, e.g. bge-m3); empty = no semantic layers
    embed_base_url: str = ""  # optional separate server for embeddings (default: base_url)
    tier: Literal["small", "medium", "large"] = "medium"
    temperature: float = 0.0
    seed: int = 7
    parallel: int = 4
    timeout: float = 300.0
    context_tokens: int = 8192  # budget per request; prompts are sized to fit
    use_cache: bool = True  # reuse earlier answers for identical requests (same model fingerprint)


def llm_settings_path() -> Path:
    return default_home() / "llm.yaml"


def load_llm_config() -> LLMConfig | None:
    path = llm_settings_path()
    if not path.exists():
        return None
    return LLMConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def save_llm_config(cfg: LLMConfig) -> Path:
    path = llm_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(cfg.model_dump(exclude={"api_key", "use_cache"} if cfg.api_key == "local" else {"use_cache"}),
                                   sort_keys=False), encoding="utf-8")
    return path


class RunConfig(BaseModel):
    privacy_level: Literal[0, 1, 2] = 1
    fetch_missing_sources: bool = False
    library_ids: list[str] = Field(default_factory=list)
    search_terms: str = ""
    language: str = "en"
    profile: str = "generic"
    similarity: SimilarityConfig = Field(default_factory=SimilarityConfig)
    library_dir: Path = Field(default_factory=lambda: default_home() / "library")
    contact_email: str | None = None  # only sent to APIs that require it (Unpaywall), never by default
    llm: LLMConfig | None = None  # None = deterministic layers only

    def hash(self, profile: Profile) -> str:
        payload = json.dumps(
            {"config": self.model_dump(mode="json", exclude={"library_dir", "llm"}),
             "llm": self.llm.model_dump(mode="json", exclude={"api_key", "base_url", "embed_base_url", "parallel", "timeout", "use_cache"}) if self.llm else None, "profile": profile.model_dump(mode="json")},
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]


def load_profile(name_or_path: str) -> Profile:
    path = Path(name_or_path)
    if path.suffix in (".yaml", ".yml") and path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    else:
        user = default_home() / "profiles" / f"{name_or_path}.yaml"
        if user.exists():
            data = yaml.safe_load(user.read_text(encoding="utf-8"))
        else:
            res = resources.files("review_engine.profiles").joinpath(f"{name_or_path}.yaml")
            if not res.is_file():
                raise FileNotFoundError(f"Unknown profile: {name_or_path}")
            data = yaml.safe_load(res.read_text(encoding="utf-8"))
    return Profile.model_validate(data)
