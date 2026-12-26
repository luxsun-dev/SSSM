"""SSSM desktop entry point (no localhost server)."""
import sys
from sssm.startup import main

if __name__ == '__main__':
    sys.exit(main())
