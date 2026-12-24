"""Intake: requests of people, their triage and its settings (CL-856).

    GET  /api/intake                                       S  where the caller has something to do
    GET  /api/intake/{project_id}/requests                 S  the caller's own requests
    POST /api/intake/{project_id}/requests                 S  a new request
    POST /api/intake/{project_id}/requests/{id}/reply      S  a reply or a follow-up
    POST /api/intake/{project_id}/requests/{id}/withdraw   S  the caller takes it back
    POST /api/intake/{project_id}/files                    S  a file for a message being written
    GET  /api/intake/{project_id}/requests/{id}/files/{id} S  a file of a message they are shown
    POST /api/intake/{project_id}/lead/next                A  the lead fetches one brief
    POST /api/intake/{project_id}/lead/runs/{run_id}       A  and leaves one answer: advice only
    POST /api/intake/{project_id}/requests/{id}/erase      S  its words, for good (project admin)
    POST /api/intake/{project_id}/requests/{id}/files/{id}/remove  S  one file, for good (the same)
    the rest of /api/intake/{project_id}                   S  triage and settings

Always mounted. While Intake is off (the default) the first answers an empty list and every other
one `unavailable`. Who may do what is decided in `domain/intake_access.py`, inside the write.
"""

from crewhub_loops.api.intake_application import application_routes
from crewhub_loops.plugins.intake_package import current_desk, current_host

MOUNT_ORDER = 720  # after the last router (710)
ACCESS = {
    # A restricted person (a requester) reaches their own requests, and nothing of the triage
    "restricted": [
        ("GET", "/api/intake"),
        ("GET", "/api/intake/{project_id}/requests"),
        ("POST", "/api/intake/{project_id}/requests"),
        ("POST", "/api/intake/{project_id}/requests/{request_id}/reply"),
        ("POST", "/api/intake/{project_id}/requests/{request_id}/withdraw"),
        ("POST", "/api/intake/{project_id}/files"),
        ("GET", "/api/intake/{project_id}/requests/{request_id}/files/{attachment_id}"),
    ],
}
router = application_routes(current_host, desk=current_desk)
