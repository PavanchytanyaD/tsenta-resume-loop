"""A fake Tsenta for `run.py --mock ...`: no login, no network, no credits.

Jobs come from examples/mock_jobs.json. Applying "succeeds" and the status check says COMPLETED, so a whole
loop can be tried end to end. Mock runs use data-mock/ (never data/), and Claude is faked too (see tailor.py
mock_answer), so a mock run costs nothing. Use it to check your setup; it proves nothing about real jobs.
"""
import json
import os

import common

JOBS = os.path.join(common.ROOT, "examples", "mock_jobs.json")


class MockTsenta:
    def __init__(self):
        with open(JOBS) as f:
            self.jobs = json.load(f)
        self.apps = {}

    def call(self, tool, args=None):
        args = args or {}
        if tool == "get-job-recommendations":
            if args.get("page", 1) > 1:
                return {"jobs": [], "hasMore": False}
            words = (args.get("search") or "").lower().split()
            hits = [{k: v for k, v in j.items() if k != "description"} for j in self.jobs
                    if any(w in j["title"].lower() for w in words)]
            return {"jobs": hits, "hasMore": False}
        if tool == "get-job-details":
            return next(j for j in self.jobs if j["id"] == args["jobId"])
        if tool == "get-application-balance":
            return {"total": 99}
        if tool == "get-profile-status":
            return {"missingForApplication": [], "applyPreferences": {"mock": True}}
        if tool == "list-resume-profiles":
            return [{"id": "mock-profile", "isDefault": True}]
        if tool == "get-resume-profile":
            return {"data": {"personalInformation": {"firstName": "Alex", "lastName": "Example",
                                                     "email": "alex@example.com"},
                             "workExperience": [], "workAuthorization": {}}}
        if tool == "apply-with-custom-resume":
            app = f"mock-app-{len(self.apps) + 1}"
            self.apps[app] = args["jobId"]
            return {"results": [{"success": True, "applicationId": app}], "summary": "mock: queued",
                    "remainingBalance": 98}
        if tool == "get-application-status":
            return {"status": "COMPLETED", "statusLabel": "Applied (mock)"}
        raise ValueError(f"mock Tsenta has no tool {tool!r}")

    def upload_pdf(self, pdf_path):
        if not os.path.exists(pdf_path):
            raise FileNotFoundError(pdf_path)
        return "mock-upload"
