# Third-party packages

What the SDK and the server install beside their own code. Nothing of it but the table named at the end is copied into this
repository; the server image holds the wheels `server/requirements.txt` pins, each with its licence text in its `*.dist-info`.

| Package | Used for | Licence | Named in |
| --- | --- | --- | --- |
| [PyYAML](https://pyyaml.org/) | the YAML of a world pack | MIT | `sdk/python/theseed-pack/pyproject.toml` |
| [markdown-it-py](https://github.com/executablebooks/markdown-it-py) | the Markdown of a zone's README (its opening, its places) | MIT | `sdk/python/theseed-pack/pyproject.toml` |
| [cryptography](https://github.com/pyca/cryptography) | Seed Nexus signatures; only with the extra `theseed-nexus[sign]`, and not in the image | Apache-2.0 or BSD-3-Clause | `sdk/python/theseed-nexus/pyproject.toml` |
| [mdurl](https://github.com/executablebooks/mdurl) | needed by markdown-it-py | MIT | `server/requirements.txt` |

`theseed.session.hanzi` holds a table of about 2,000 pairs of characters on which two lists agree: the
[Unihan database](https://www.unicode.org/reports/tr38/) (Unicode License v3, © Unicode, Inc.) and
[OpenCC](https://github.com/BYVoid/OpenCC) (Apache-2.0, © Carbo Kuo and contributors).

All of them run on Python 3.11 and newer. markdown-it-py is 4.3 or newer: earlier ones read some texts in a time that
grows with their square. setuptools (MIT, `server/requirements-build.txt`) builds the packages and is not
in the image.
