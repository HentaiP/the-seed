"""The Seed SDK model contracts.

`TextGeneration` is what the engine asks a text model for (one JSON object under a schema); `OpenAICompatible` serves
it over any `/chat/completions` endpoint, and `UnconfiguredText` stands in when no model is configured. The engine
never branches on a model's name.
"""

__all__: list[str] = []
