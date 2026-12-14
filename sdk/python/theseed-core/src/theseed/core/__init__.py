"""The Seed SDK core: what every other package shares, and nothing that touches the outside world.

Data types of a validated zone (`Phase`, `Npc`, `Quest`, `Persona`, `Zone`), the error types, the validation budgets
(`ValidationLimits`, `Diagnostics`, `Meter`), the text-safety helpers (`visible_form`, `display_text`, `safe_line`,
`dump_json`) and the identifier patterns (`NAME_RE`). No file, network or YAML access happens here.
"""

__all__: list[str] = []
