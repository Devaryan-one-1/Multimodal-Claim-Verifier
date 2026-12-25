"""Private LangGraph checkpoints for the active Supabase job attempt."""
from contextlib import contextmanager
from threading import RLock

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from backend.storage.cloud_db import CloudStorageError, connect, database_error
from backend.storage.store import uid


SCHEMA = "verifier_graph"
TABLES = {"checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes"}


def thread_id(workspace, job, atom):
    return f"{uid(workspace)}:{uid(job)}:{atom}"


class JobSaver(PostgresSaver):
    def __init__(self, connection, access, job, token, atom):
        super().__init__(connection, serde=JsonPlusSerializer(allowed_msgpack_modules=[]))
        self.lock = RLock()
        self.thread = thread_id(access.workspace, job, atom)
        self.owner = (uid(job), access.workspace, access.principal, uid(token))

    @contextmanager
    def _owned(self, config):
        with self.lock, self.conn.transaction():
            if config["configurable"]["thread_id"] != self.thread or not self.conn.execute(
                """SELECT 1 FROM verifier.jobs AS j
                   JOIN verifier.members AS m ON m.workspace=j.workspace AND m.principal=j.principal
                   WHERE j.id=%s AND j.workspace=%s AND j.principal=%s AND j.run_token=%s
                     AND j.kind='verify' AND j.status='running'
                   FOR UPDATE OF j FOR SHARE OF m""", self.owner
            ).fetchone():
                raise CloudStorageError("The review worker lost access to its checkpoint.",
                                        code="job_ownership_changed")
            yield

    def get_tuple(self, config):
        with self._owned(config):
            return super().get_tuple(config)

    def put(self, config, checkpoint, metadata, new_versions):
        with self._owned(config):
            return super().put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config, writes, task_id, task_path=""):
        with self._owned(config):
            super().put_writes(config, writes, task_id, task_path)


@contextmanager
def open_checkpoint(access, job, token, atom):
    with connect(autocommit=True) as connection:
        try:
            connection.execute("SET search_path TO verifier_graph, pg_catalog")
            yield JobSaver(connection, access, job, token, atom)
        except Exception as error:
            if error.__class__.__module__.startswith("psycopg"):
                raise database_error(error) from None
            raise


def delete_saved_checkpoint(connection, thread):
    # Called inside the same fenced transaction that publishes the subclaim.
    connection.execute("SET LOCAL search_path TO verifier_graph, pg_catalog")
    PostgresSaver(connection).delete_thread(thread)


def check_schema(connection):
    try:
        protected = {row[0] for row in connection.execute("""
            SELECT tablename FROM pg_tables WHERE schemaname=%s AND rowsecurity
              AND NOT has_schema_privilege('anon', schemaname, 'USAGE')
              AND NOT has_schema_privilege('authenticated', schemaname, 'USAGE')
            """, (SCHEMA,))}
        if TABLES <= protected:
            row = connection.execute("SELECT MAX(v) FROM verifier_graph.checkpoint_migrations").fetchone()
            if row and row[0] == len(PostgresSaver.MIGRATIONS) - 1:
                return
    except Exception as error:
        if error.__class__.__module__.startswith("psycopg"):
            raise database_error(error) from None
        raise
    raise CloudStorageError("Set up the private LangGraph checkpoint schema before enabling the worker.",
                            code="schema_missing")


def setup():
    """Install or upgrade the checkpoint schema as an explicit operator action."""
    with connect(autocommit=True) as connection:
        connection.execute("SELECT pg_advisory_lock(731905023)")
        connection.execute("CREATE SCHEMA IF NOT EXISTS verifier_graph")
        connection.execute("REVOKE ALL ON SCHEMA verifier_graph FROM PUBLIC, anon, authenticated")
        connection.execute("SET search_path TO verifier_graph, pg_catalog")
        PostgresSaver(connection).setup()
        with connection.transaction():
            connection.execute("REVOKE ALL ON ALL TABLES IN SCHEMA verifier_graph FROM PUBLIC, anon, authenticated")
            for table in sorted(TABLES):
                connection.execute(f"ALTER TABLE verifier_graph.{table} ENABLE ROW LEVEL SECURITY")
        check_schema(connection)
