"""Point the application log at a temporary file for the whole test run.

Import this module before anything that starts the API lifespan, which
configures file logging. Real logs/agent.log is never touched.
"""

import os
import tempfile

LOG_DIR = tempfile.mkdtemp(prefix="agent_manager_test_logs_")
os.environ.setdefault("AGENT_LOG_FILE", os.path.join(LOG_DIR, "agent.log"))
