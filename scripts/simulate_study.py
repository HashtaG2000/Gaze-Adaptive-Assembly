"""Simulated participants use the real app (all windows, no hardware) in both study groups. (help: see src/gaze_app/evals/simulation.py)"""
import sys

from gaze_app.evals.simulation import main

if __name__ == "__main__":
    sys.exit(main())
