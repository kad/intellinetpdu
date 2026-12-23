"""Entry point for `python -m intellinetpdu` and for the zipapp."""

import sys

# Absolute import: the zipapp build copies this file to the archive root, outside the package.
from intellinetpdu.cli import main

if __name__ == "__main__":
    sys.exit(main())
