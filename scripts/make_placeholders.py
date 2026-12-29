"""Generate placeholder media for every media path referenced by an instruction set. (help: see src/gaze_app/authoring/placeholders.py)"""
import sys

from gaze_app.authoring.placeholders import main

if __name__ == "__main__":
    sys.exit(main(sys.argv))
