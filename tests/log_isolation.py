"""Point the application log and data at temporary paths for the test run.

Import this module before anything that starts the API lifespan, which
configures file logging and syncs the knowledge base. Real logs/agent.log
and the knowledge stores under data/ are never touched.
"""

import os
import tempfile

LOG_DIR = tempfile.mkdtemp(prefix="agent_manager_test_logs_")
os.environ.setdefault("AGENT_LOG_FILE", os.path.join(LOG_DIR, "agent.log"))
os.environ.setdefault(
    "AGENT_DATA_DIR", tempfile.mkdtemp(prefix="agent_manager_test_data_")
)
# The startup knowledge sync is off in tests; tests of it enable it.
os.environ.setdefault("AGENT_RAG_SYNC_ON_STARTUP", "0")
