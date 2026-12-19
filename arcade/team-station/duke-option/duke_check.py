"""Compatibility entry point for the personal Duke connectivity check."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from duke_client import main

if __name__ == '__main__':
    main()
