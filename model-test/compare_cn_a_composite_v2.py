#!/usr/bin/env python3
"""Compatibility CLI for the paired comparison.

All three CN_A entry points execute the same paired study to prevent split,
universe and cost drift. Historical evidence is available read-only.
See docs/yince-audit.md for the versioned output contract.
"""

from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from yince.legacy import main

    main()
