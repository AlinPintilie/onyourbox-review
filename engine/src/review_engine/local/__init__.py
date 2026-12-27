"""Built-in AI: models chosen for the computer, downloaded once, served by a bundled llama.cpp ``llama-server``.

- ``catalog``  the few models the app offers, pinned by Hugging Face revision and sha256
- ``hardware`` memory / chip of this computer and the model recommended for it
- ``store``    finding model files (our folder, LM Studio, Ollama) and downloading them
- ``runtime``  starting and stopping ``llama-server`` for the duration of a review
"""
