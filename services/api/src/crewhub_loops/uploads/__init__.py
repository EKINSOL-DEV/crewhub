"""Attachments and uploads (PLAN §2a).

Integration (a builder, `api/main.py`):

    from crewhub_loops.uploads import install_upload_gate, setup as setup_uploads
    # create_app, before the routers are included:      install_upload_gate(app, settings)
    # lifespan, after setup_auth(state):                setup_uploads(state)
    # lifespan `finally`, before state.db.close():      state.services["uploads"].close()

Ticket and comment services call `bind(tx, ticket_id, comment_id, ids, principal)` inside their
write transaction, and pass `attachment_hook(db, principal.id, ticket_id)` to the sanitiser.
"""

from crewhub_loops.uploads.bind import bind, bind_dm, bind_report
from crewhub_loops.uploads.gate import install_upload_gate
from crewhub_loops.uploads.hook import (
    RemovedFiles,
    attachment_hook,
    dm_attachment_hook,
    report_attachment_hook,
)
from crewhub_loops.uploads.service import UploadService, setup

__all__ = [
    "RemovedFiles",
    "UploadService",
    "attachment_hook",
    "bind",
    "bind_dm",
    "bind_report",
    "dm_attachment_hook",
    "install_upload_gate",
    "report_attachment_hook",
    "setup",
]
