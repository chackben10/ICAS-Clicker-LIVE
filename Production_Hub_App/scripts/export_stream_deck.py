#!/usr/bin/env python3
"""Export the local Production Hub plugin and its Stream Deck + XL profile."""
from pathlib import Path
import argparse
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from production_hub.integrations.stream_deck_package import export_setup

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--port', type=int, default=1337)
    args = parser.parse_args()
    for output in export_setup(args.destination, port=args.port):
        print(output)
