# -*- coding: utf-8 -*-
"""
Helper to load evaluation results and summary metrics for /eval-dashboard.
"""

import os
import json

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RESULTS_PATH = os.path.join(BASE_DIR, "eval_results.json")


def load_evaluation_summary():
    browser_results = None
    browser_test_path = os.path.join(os.path.dirname(BASE_DIR), "browser_results.json")
    if os.path.exists(browser_test_path):
        try:
            with open(browser_test_path, "r", encoding="utf-8") as bf:
                browser_results = json.load(bf)
        except Exception:
            pass

    if not os.path.exists(RESULTS_PATH):
        # Default placeholder metrics before first eval run
        return {
            "run_timestamp": "Not yet executed",
            "execution_type": "Direct MCP Client Integration Test (FastMCP Streamable HTTP)",
            "model_backed_status": "Not Run (Requires external LLM API credentials)",
            "total_scenarios": 14,
            "passed_scenarios": 0,
            "failed_scenarios": 0,
            "not_run_scenarios": 14,
            "total_assertions": 0,
            "passed_assertions": 0,
            "failed_assertions": 0,
            "scenarios": [],
            "browser_test": browser_results
        }

    try:
        with open(RESULTS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)

        scenarios = data.get("scenarios", [])
        total_scenarios = len(scenarios)
        passed_scenarios = sum(1 for s in scenarios if s.get("status") == "PASS")
        failed_scenarios = sum(1 for s in scenarios if s.get("status") == "FAIL")

        total_assertions = 0
        passed_assertions = 0
        failed_assertions = 0
        for s in scenarios:
            # Explicitly label each run type: Direct MCP protocol integration vs model-backed
            s["run_type"] = "Direct MCP Integration Test (Streamable HTTP)"
            assertions = s.get("assertions", [])
            total_assertions += len(assertions)
            passed_assertions += sum(1 for a in assertions if a.get("passed"))
            failed_assertions += sum(1 for a in assertions if not a.get("passed"))

        data["execution_type"] = "Direct MCP Client Integration Suite (FastMCP Official Streamable HTTP)"
        data["model_backed_status"] = "Not Run (Direct programmatic FastMCP client session used; real LLM model-backed loop not run)"
        data["total_scenarios"] = total_scenarios
        data["passed_scenarios"] = passed_scenarios
        data["failed_scenarios"] = failed_scenarios
        data["total_assertions"] = total_assertions
        data["passed_assertions"] = passed_assertions
        data["failed_assertions"] = failed_assertions
        data["browser_test"] = browser_results
        return data
    except Exception as e:
        return {
            "run_timestamp": "Error loading results",
            "model_configuration": str(e),
            "execution_type": "Error",
            "model_backed_status": "Error",
            "total_scenarios": 0,
            "passed_scenarios": 0,
            "failed_scenarios": 0,
            "total_assertions": 0,
            "passed_assertions": 0,
            "failed_assertions": 0,
            "scenarios": [],
            "browser_test": browser_results
        }

