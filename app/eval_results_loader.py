# -*- coding: utf-8 -*-
"""
Helper to load evaluation results and summary metrics for /eval-dashboard.
"""

import os
import json

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RESULTS_PATH = os.path.join(BASE_DIR, "eval_results.json")


def load_evaluation_summary():
    if not os.path.exists(RESULTS_PATH):
        # Default placeholder metrics before first eval run
        return {
            "run_timestamp": "Not yet executed",
            "model_configuration": "Claude Code / Tool-Calling Agent Runner",
            "total_scenarios": 14,
            "passed": 0,
            "failed": 0,
            "not_run": 14,
            "scenarios": []
        }

    try:
        with open(RESULTS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        return {
            "run_timestamp": "Error loading results",
            "model_configuration": str(e),
            "total_scenarios": 0,
            "passed": 0,
            "failed": 0,
            "not_run": 0,
            "scenarios": []
        }
