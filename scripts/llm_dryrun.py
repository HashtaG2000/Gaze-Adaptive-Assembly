"""Dry run of the decision LLM on a recorded session - no participant, no UI. (help: see src/gaze_app/evals/llm_dryrun.py)"""
import sys

from gaze_app.evals.llm_dryrun import main

if __name__ == "__main__":
    sys.exit(main())
