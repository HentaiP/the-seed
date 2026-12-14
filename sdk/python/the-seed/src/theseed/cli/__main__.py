"""`python -m theseed.cli`: the `seed` command, the same `main` as the installed script."""

import sys

from . import main

if __name__ == "__main__":
    sys.exit(main())
