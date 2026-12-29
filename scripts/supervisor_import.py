"""Convert the supervisor's instruction files into app files (base set + level ladder). (help: see src/gaze_app/authoring/supervisor_import.py)"""
import sys

from gaze_app.authoring.supervisor_import import main

if __name__ == "__main__":
    sys.exit(main(sys.argv))
