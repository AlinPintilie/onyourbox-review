"""Models offered by the app.

Chosen with the small-model evaluation (eval/run_llama.sh, eval/compare_models.py; DESIGN.md §17c): the
smallest model per memory class that keeps the claim checks useful. Files are pinned to a Hugging Face
revision and verified by sha256 after download. All are open-weight models under permissive licences.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelFile:
    id: str  # stable id, also the model name the local server uses
    kind: str  # "chat" | "embed"
    label: str
    repo: str
    revision: str
    file: str
    size: int
    sha256: str
    licence: str
    min_ram_gb: int = 0  # recommended for computers with at least this much memory
    ram_gb: float = 0.0  # memory used while running (measured, incl. context)
    tier: str = "medium"
    parallel: int = 4
    ollama: tuple[str, ...] = ()  # names under which Ollama may have the same model
    note: str = ""

    @property
    def url(self) -> str:
        return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{self.file}"


EMBED = ModelFile(
    id="bge-m3", kind="embed", label="BGE-M3 (meaning comparison)", repo="gpustack/bge-m3-GGUF",
    revision="2d48f1737679ad900d5c26c5aad5410e9c70fdca", file="bge-m3-Q8_0.gguf", size=634553760,
    sha256="950f4a8e5e19477a6d3c26d2f162233c20002c601f75e4b002e3239997821167", licence="MIT", ram_gb=0.8,
    ollama=("bge-m3", "bge-m3:latest", "bge-m3:567m"),
)

CHAT = [
    ModelFile(
        id="qwen3.5-4b", kind="chat", label="Qwen 3.5 4B", repo="lmstudio-community/Qwen3.5-4B-GGUF",
        revision="f9f88ac3e234be915e23811a6d28ea287bdb927e", file="Qwen3.5-4B-Q4_K_M.gguf", size=2707513696,
        sha256="25082a7dd3776cc3c741c6347d3bd04523f05796607b3fbc32fa3a25dfa1418c", licence="Apache-2.0",
        min_ram_gb=8, ram_gb=4.5, parallel=2, ollama=("qwen3.5:4b",),
        note="Finds most citation and copying problems; misses some subtler ones.",
    ),
    ModelFile(
        id="qwen3.5-9b", kind="chat", label="Qwen 3.5 9B", repo="lmstudio-community/Qwen3.5-9B-GGUF",
        revision="1379f25c6b505a3fc737bd7818cb09389cf807c1", file="Qwen3.5-9B-Q4_K_M.gguf", size=5627044256,
        sha256="cd76ec205963b3b33350093e6904d9de16c4e666fd104e1f632d25c7f15f2a13", licence="Apache-2.0",
        min_ram_gb=16, ram_gb=7.0, parallel=4, ollama=("qwen3.5:9b", "qwen3.5:latest"),
        note="Close to the large model on citation checks.",
    ),
    ModelFile(
        id="gemma-4-26b-a4b", kind="chat", label="Gemma 4 26B", repo="lmstudio-community/gemma-4-26B-A4B-it-GGUF",
        revision="f6e6747823b2912661935db7e0009287c4838073", file="gemma-4-26B-A4B-it-Q4_K_M.gguf", size=16796017248,
        sha256="e19514d9541344001cb7c8eaf88704b8bf2e5d8f4e9aac12402eed360cffdfc4", licence="Apache-2.0",
        min_ram_gb=32, ram_gb=18.0, parallel=4, ollama=("gemma4:26b",),
        note="The reference model: the most complete results.",
    ),
]

BY_ID = {m.id: m for m in [EMBED, *CHAT]}
