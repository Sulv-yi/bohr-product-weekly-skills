#!/usr/bin/env python3
"""Alternative official-layout shim; delegates to the package-root entry."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from export_artwork import main

if __name__ == "__main__":
    sys.exit(main())
