"""Process entry for the crash fixture. Run only from the LangGraph tests."""
import os
from pathlib import Path
import unittest

from test_langgraph_prototype import first_worker


class WorkerFixture(unittest.TestCase):
    def test_first_worker(self):
        first_worker(Path(os.environ["LANGGRAPH_TEST_WORKER_DIR"]))
