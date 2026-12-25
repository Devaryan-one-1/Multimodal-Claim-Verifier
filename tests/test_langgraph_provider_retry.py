"""Exercise the experimental graph through the worker with simulated HTTP replies."""
from collections import Counter
from contextvars import ContextVar
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

import test_langgraph_prototype as fixtures
import pilot_task
from backend.accounts import model_connections
from backend.storage import store
from backend.services import model_gateway as gateway


@unittest.skipUnless(importlib.util.find_spec("langgraph"), "install requirements-langgraph.txt")
class LangGraphProviderRetryTests(unittest.TestCase):
    def setUp(self):
        from backend.verification import langgraph_review
        from backend.verification import pipeline as verification_pipeline

        self.prototype = langgraph_review
        self.verifier = verification_pipeline
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "CUSTOMER_DATA_ROOT": str(self.folder), "CUSTOMER_STORAGE": "local",
            "CUSTOMER_REVIEW_RUNNER": "langgraph",
            "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
        }))
        self.enterContext(patch.object(gateway, "_settings", ContextVar("fixture_model_config", default=None)))
        self.enterContext(patch.object(gateway, "_cooldowns", {}))
        self.clock = self.enterContext(patch.object(time, "time", return_value=1_790_000_000.0))
        self.enterContext(patch.object(gateway, "time", SimpleNamespace(
            time=self.clock, monotonic=lambda: 1 + self.clock() - 1_790_000_000,
            perf_counter=time.perf_counter,
        )))
        self.access = store.Access("fixture-reviewer", "a" * 32, self.clock() + 3600)
        self.doc, self.job, self.token = "b" * 32, "c" * 32, "d" * 32
        document = dict(fixtures.DOCUMENT, document_id=self.doc)
        self.enterContext(patch.multiple(fixtures, DOC=self.doc, DOCUMENT=document))
        self.claim, self.evidence, _ = fixtures.fixture(fixtures.CASES[0])
        # Give the chart branch an indexed record with a different metric.
        self.evidence.append(dict(id="customers", type="chart", document_id=self.doc, page=2,
                                  title="Customer count", facts=[]))
        model = "baidu/ernie-5.5-flash-preview:free"
        settings = gateway.ModelConfig(provider="openrouter", text_model=model, vision_model="",
                                       draft_model=model, max_output_tokens=16384)
        binding = {"connection_version": "fixture-connection"}
        self.enterContext(patch.object(pilot_task, "credentials_for_job", return_value=("fixture-key", settings)))
        self.enterContext(patch.object(pilot_task, "code_version", return_value="fixture-version"))
        self.enterContext(patch.object(model_connections, "snapshot", return_value=binding))
        self.configure_storage()
        store.initialize()
        workspace = store.workspace_dir(self.access.workspace)
        path = workspace / "data" / "documents" / self.doc / "original.pdf"
        path.parent.mkdir(parents=True)
        source = (fixtures.FIXTURES / "fern-quay.pdf").read_bytes()
        path.write_bytes(source)
        sha = hashlib.sha256(source).hexdigest()
        payload = {"claim": self.claim["claim_text"], "documents": [self.doc],
                   "versions": {self.doc: sha}, "openrouter": binding}
        with store.db() as connection:
            connection.execute("INSERT INTO workspaces VALUES(?,?)", (self.access.workspace, "Fixture"))
            connection.execute("INSERT INTO members VALUES(?,?)", (self.access.principal, self.access.workspace))
            connection.execute(
                "INSERT INTO documents(id,workspace,name,sha,status,created) VALUES(?,?,?,?,?,?)",
                (self.doc, self.access.workspace, "fern-quay.pdf", sha, "ready", self.clock()),
            )
            connection.execute(
                """INSERT INTO jobs(id,workspace,principal,kind,payload,status,stage,attempts,created,updated,run_token)
                   VALUES(?,?,?,'verify',?,'running','Fixture',1,?,?,?)""",
                (self.job, self.access.workspace, self.access.principal, json.dumps(payload),
                 self.clock(), self.clock(), self.token),
            )
        self.enterContext(patch("os.getcwd", return_value=str(workspace)))

    def configure_storage(self):
        pass

    def check_checkpoints(self, *, paused):
        pass

    def check_previous_attempt(self, token):
        pass

    def exercise(self, first_reply, expected):
        valid_reply = httpx.Response(200, json={
            "id": "gen-retry-success", "upstream_provider": "fixture",
            "choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps({"applicable": False, "reason": "Only note text was found.", "operands": []}),
            }}],
        })
        real_openrouter = gateway._openrouter
        self.enterContext(fixtures.simulate(self.evidence))
        self.enterContext(patch.object(gateway, "_openrouter", real_openrouter))
        post = self.enterContext(patch.object(gateway.httpx, "post", side_effect=[first_reply, valid_reply]))
        from backend.verification.agents import text
        followup = text.structured.side_effect

        def choose_model(schema, prompt, *, purpose, **kwargs):
            if purpose == "footnote_followup":
                return followup(schema, prompt, purpose=purpose, **kwargs)
            return gateway.structured(schema, prompt, purpose=purpose, **kwargs)

        self.enterContext(patch.object(text, "structured", side_effect=choose_model))
        observed = Counter()
        original_check = self.prototype.check_evidence

        def count_check(state, *, kind):
            observed[kind] += 1
            return original_check(state, kind=kind)

        self.enterContext(patch.object(self.prototype, "check_evidence", count_check))
        retrieve = self.enterContext(patch.object(self.prototype, "retrieve", wraps=self.prototype.retrieve))
        self.enterContext(patch.object(self.verifier, "prepare_verification",
                                       return_value=([self.claim], fixtures.HYBRID)))
        pilot_task.run(self.job, self.token)
        paused = store.get_job(self.access, self.job)
        result = json.loads(paused["result"])
        self.assertEqual(paused["status"], "paused", result)
        self.assertEqual(result["results"], [])
        self.assertEqual(post.call_count, 1, result)
        self.assertEqual(json.loads(paused["checkpoint"])["runner"], "langgraph")
        self.check_checkpoints(paused=True)
        with self.subTest(phase="saved diagnostic"):
            self.assertEqual({key: result["failure"].get(key) for key in expected}, expected)
            self.assertEqual(len(result["model_calls"]), 1)
        if "retry_after_seconds" in expected:
            with self.subTest(phase="cooldown enforcement"):
                self.assertEqual(store.retry_wait(paused), expected["retry_after_seconds"])
                with self.assertRaisesRegex(ValueError, "retry delay"):
                    store.resume(self.access, self.job)
            self.clock.return_value += expected["retry_after_seconds"]

        store.resume(self.access, self.job)
        self.enterContext(patch.dict(os.environ, {"CUSTOMER_REVIEW_RUNNER": "custom"}))
        previous_token = self.token
        self.token = "e" * 32
        with store.db() as connection:
            connection.execute(
                "UPDATE jobs SET status='running', attempts=attempts+1, run_token=? WHERE id=? AND status='queued'",
                (self.token, self.job),
            )
        self.check_previous_attempt(previous_token)
        pilot_task.run(self.job, self.token)
        pilot_task.run(self.job, self.token)  # A finished job cannot publish again.
        finished = store.get_job(self.access, self.job)
        saved = json.loads(finished["result"])["results"]
        self.assertEqual(finished["status"], "complete")
        self.assertEqual(finished["attempts"], 2)
        self.assertEqual([result["verdict"] for result in saved], ["UNKNOWN"])
        self.assertEqual(saved[0]["runner"], "langgraph")
        self.assertEqual(len(saved[0]["model_calls"]), 2)
        self.assertEqual({(item["source_evidence_id"], item["page"]) for item in saved[0]["evidence"]},
                         {("table", 1), ("note", 2)})
        self.assertEqual(observed, {"text": 2, "table": 1, "chart": 1})
        retrieve.assert_called_once()
        self.assertEqual(post.call_count, 2)
        self.check_checkpoints(paused=False)

    def test_http_429_blocks_retry_until_provider_delay(self):
        reply = httpx.Response(429, headers={"Retry-After": "60"}, json={
            "id": "gen-fixture-rate-limit", "error": {"code": 429, "message": "Rate limit reached."},
        })
        self.exercise(reply, dict(code="rate_limit", stage="text_verification", http_status=429,
                                  retry_after_seconds=60, provider_request_id="gen-fixture-rate-limit"))

    def test_truncated_response_pauses_then_retries_without_saving_partial_verdict(self):
        reply = httpx.Response(200, json={
            "id": "gen-fixture-truncated", "usage": {"completion_tokens": 16384},
            "choices": [{"finish_reason": "length", "message": {"content": '{"applicable":'}}],
        })
        self.exercise(reply, dict(code="output_truncated", stage="text_verification", http_status=200,
                                  finish_reason="length", output_token_limit=16384,
                                  provider_request_id="gen-fixture-truncated"))


@unittest.skipUnless(os.getenv("LANGGRAPH_TEST_POSTGRES_URL"), "requires a disposable local PostgreSQL server")
class SupabaseLangGraphProviderRetryTests(LangGraphProviderRetryTests):
    def configure_storage(self):
        import psycopg
        from psycopg import sql
        from backend.storage import cloud_db, cloud_files, cloud_graph

        fixture_url = os.environ["LANGGRAPH_TEST_POSTGRES_URL"]
        self.assertIn(urlsplit(fixture_url).hostname, {"localhost", "127.0.0.1", "::1"})
        self.assertEqual(urlsplit(fixture_url).path, "/postgres")
        name = "verifier_test_" + uuid4().hex
        database = sql.Identifier(name)
        with psycopg.connect(fixture_url, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        self.addCleanup(self.drop_fixture, fixture_url, database)

        def connect(*, autocommit=False):
            connection = psycopg.connect(fixture_url, dbname=name, autocommit=True)
            connection.execute("SET search_path TO verifier, pg_catalog")
            connection.autocommit = autocommit
            return connection

        self.enterContext(patch.dict(os.environ, {
            "CUSTOMER_STORAGE": "supabase", "CUSTOMER_CACHE_ROOT": str(self.folder),
            "CUSTOMER_WORKSPACE_ID": self.access.workspace,
        }))
        self.enterContext(patch.object(cloud_db, "connect", connect))
        self.enterContext(patch.object(cloud_graph, "connect", connect))
        self.enterContext(patch.object(cloud_files, "hydrate", return_value=None))
        with connect(autocommit=True) as connection:
            # Use the project's real job tables. pgvector and private objects
            # are outside this retry test's database and model fixtures.
            ddl = (fixtures.ROOT / "supabase/storage_schema.sql").read_text(encoding="utf-8")
            for line in ddl.splitlines():
                if line.startswith(("CREATE SCHEMA IF NOT EXISTS verifier;",
                                    "CREATE TABLE IF NOT EXISTS verifier.schema_version(",
                                    "INSERT INTO verifier.schema_version ",
                                    "CREATE TABLE IF NOT EXISTS verifier.workspaces(",
                                    "CREATE TABLE IF NOT EXISTS verifier.members(",
                                    "CREATE TABLE IF NOT EXISTS verifier.documents(",
                                    "CREATE TABLE IF NOT EXISTS verifier.jobs(")):
                    connection.execute(line)
        cloud_graph.setup()
        cloud_graph.setup()

    @staticmethod
    def drop_fixture(url, database):
        import psycopg
        from psycopg import sql

        with psycopg.connect(url, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE {}").format(database))

    def check_checkpoints(self, *, paused):
        from backend.storage import cloud_graph
        with store.db() as connection:
            counts = [connection.execute(f"SELECT COUNT(*) FROM verifier_graph.{table}").fetchone()[0]
                      for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes")]
        if paused:
            self.assertTrue(all(count > 0 for count in counts), counts)
        else:
            self.assertEqual(counts, [0, 0, 0])

    def check_previous_attempt(self, token):
        from backend.storage import cloud_graph
        with cloud_graph.open_checkpoint(self.access, self.job, token, 0) as saver:
            config = {"configurable": {"thread_id": saver.thread}}
            with self.assertRaisesRegex(cloud_graph.CloudStorageError, "lost access"):
                saver.put_writes(config, [("checks", {})], "stale-attempt")
        with cloud_graph.open_checkpoint(self.access, self.job, self.token, 0) as saver:
            other = cloud_graph.thread_id("9" * 32, self.job, 0)
            with self.assertRaisesRegex(cloud_graph.CloudStorageError, "lost access"):
                saver.get_tuple({"configurable": {"thread_id": other}})
