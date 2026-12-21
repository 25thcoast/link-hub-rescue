"""PyInstaller entry point (and `python run_hubrescue.py` for development)."""
import sys

from hubrescue.main import main

if __name__ == "__main__":
    sys.exit(main())
