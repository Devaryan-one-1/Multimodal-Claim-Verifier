"""Real Linux image checks with public fixture data and no network/provider calls."""
from importlib.metadata import version, distribution, PackageNotFoundError
from importlib.util import find_spec
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import ssl
import sqlite3
import subprocess
import sys
import tempfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"app"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def check_sqlite_backport():
    # Compare the library mapped by this Python process to the packaged ELF.
    receipt = Path("/usr/share/doc/libsqlite3-0/verifier-library.sha256")
    expected, filename = receipt.read_text().strip().split(maxsplit=1)
    library = Path(filename).resolve(strict=True)
    with sqlite3.connect(":memory:") as db:
        version, fts5, session = db.execute(
            "SELECT sqlite_version(), sqlite_compileoption_used('ENABLE_FTS5'), "
            "sqlite_compileoption_used('ENABLE_SESSION')"
        ).fetchone()
    assert (version, fts5, session) == ("3.46.1", 1, 1)
    mapped = {line.split(maxsplit=5)[5] for line in Path("/proc/self/maps").read_text().splitlines()
              if len(line.split(maxsplit=5)) == 6 and "/libsqlite3.so." in line}
    assert mapped == {str(library)}, f"Unexpected SQLite mappings: {mapped}"
    assert hashlib.sha256(library.read_bytes()).hexdigest() == expected
    print(f"Python loaded SQLite {version} with FTS5 and SESSION: {library} sha256={expected}")


def check_cloud_tls():
    """Verify TLS with an ephemeral trusted peer over a local socket pair."""
    with tempfile.TemporaryDirectory() as folder:
        key, cert = (str(Path(folder) / name) for name in ("key.pem", "cert.pem"))
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc",
                        "-days", "1", "-subj", "/CN=fixture.invalid",
                        "-addext", "subjectAltName=DNS:fixture.invalid",
                        "-keyout", key, "-out", cert], check=True, capture_output=True)
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(cert, key)
        client = ssl.create_default_context(cafile=cert)
        left, right = socket.socketpair()
        with left, right, ThreadPoolExecutor(max_workers=1) as executor:
            left.settimeout(5)
            right.settimeout(5)

            def serve():
                with server.wrap_socket(left, server_side=True) as connection:
                    connection.sendall(b"V")

            serving = executor.submit(serve)
            with client.wrap_socket(right, server_hostname="fixture.invalid") as connection:
                assert connection.recv(1) == b"V"
            serving.result()
        print("Verified local TLS handshake with", ssl.OPENSSL_VERSION)


def check_cloud_vectors():
    """Exercise real adapter/SQL construction with the DB boundary mocked."""
    from backend.retrieval.cloud_vectors import Collection
    from backend.retrieval.embeddings import collection
    from backend.storage import cloud_db

    cursor, connection = MagicMock(), MagicMock()
    connection.__enter__.return_value = cursor
    cursor.execute.return_value = cursor
    cursor.fetchone.return_value = {"model": "gemini-embedding-001", "dimensions": 768}
    cursor.fetchall.side_effect = [[], [{"id": "fixture", "document": "public fixture",
                                      "metadata": json.dumps({"page": 1}), "distance": 0.0}]]
    workspace, document = "a"*32, "f"*32
    vector = [1.0]+[0.0]*767
    with patch.dict(os.environ, {"CUSTOMER_STORAGE": "supabase", "CUSTOMER_WORKSPACE_ID": workspace}), \
            patch.object(cloud_db, "db", return_value=connection):
        adapter = collection()
        assert isinstance(adapter, Collection)
        result = adapter.query(query_embeddings=[vector], where={"document_id": document},
                               n_results=1, include=["metadatas", "documents", "distances"])
        assert result["ids"] == [["fixture"]] and result["metadatas"] == [[{"page": 1}]]
        query, args = cursor.execute.call_args.args
        assert "embedding <=> ?::extensions.vector" in query
        assert "workspace=? AND collection=? AND document_id=?" in query
        assert args[1:4] == [workspace, adapter.name, document]
        try:
            adapter.query(query_embeddings=[vector], where={}, n_results=1)
        except ValueError:
            pass
        else:
            raise AssertionError("Cloud query accepted a missing document scope")


def check_local_vectors():
    import chromadb
    # Synthetic vectors are supplied explicitly. No embedding/model download.
    with tempfile.TemporaryDirectory(prefix="chroma-image-check-") as folder:
        client = chromadb.PersistentClient(path=folder)
        collection = client.get_or_create_collection("docker-smoke", embedding_function=None)
        vector = [1.0]+[0.0]*767
        collection.add(ids=["public-fixture"], embeddings=[vector], documents=["public fixture"],metadatas=[{"document_id":"f"*32}])
        assert collection.query(query_embeddings=[vector], n_results=1)["ids"] == [["public-fixture"]]
        client._system.stop()
        before={p.relative_to(folder).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(folder).rglob("*") if p.is_file()}
        from scripts.migrate_supabase import exported_vectors
        copied=list(exported_vectors(Path(folder),"docker-smoke",["f"*32]))
        assert len(copied)==1 and copied[0][1]["embeddings"]==[vector]
        after={p.relative_to(folder).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(folder).rglob("*") if p.is_file()}
        assert before==after


def main():
    # Only the Linux image probe needs the platform-specific curses module.
    import curses

    mode = sys.argv[1] if len(sys.argv) == 2 else "local"
    if mode not in {"cloud", "local"}:
        raise SystemExit("Choose cloud or local smoke checks.")
    assert Path(__file__).with_name("cloud-only").is_file() == (mode == "cloud")
    from cryptography.fernet import Fernet
    from PIL import Image
    from pypdf import PdfReader
    import pymupdf
    import psycopg
    assert psycopg.pq.version() > 0
    import frontend.customer.ui
    import frontend.customer.auth
    from backend.documents.pdf_limits import check_pdf
    from backend.retrieval.reranker import _get_model

    assert not Path("/app/app/main.py").exists()
    assert not Path("/app/app/pages").exists()
    cipher = Fernet(Fernet.generate_key())
    assert cipher.decrypt(cipher.encrypt(b"public-fixture")) == b"public-fixture"

    with pymupdf.open() as pdf:
        page = pdf.new_page(width=612, height=792)
        page.insert_text((72, 72), "Docker source fixture: 14.9 billion")
        data = pdf.tobytes()
    check_pdf(data)
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) == 1
    assert "14.9 billion" in reader.pages[0].extract_text()
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        pix = pdf[0].get_pixmap(alpha=False)
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        output = io.BytesIO()
        image.save(output, format="PNG")
        assert output.getvalue().startswith(b"\x89PNG\r\n\x1a\n")

    assert not os.path.lexists("/usr/bin/infocmp") and shutil.which("infocmp") is None
    curses.setupterm(term="xterm-256color", fd=sys.stdout.fileno())
    assert curses.tigetnum("colors") >= 256 and curses.tigetstr("cup")
    print(f"{mode} image: infocmp absent; xterm-256color and cursor addressing available")
    check_sqlite_backport()
    if mode == "cloud":
        assert find_spec("chromadb") is None
        try:
            distribution("chromadb")
        except PackageNotFoundError:
            pass
        else:
            raise AssertionError("Chroma distribution is installed in the cloud image")
        check_cloud_vectors()
        print("Cloud pgvector dispatch and document/workspace SQL scope passed (DB boundary mocked); Chroma absent.")
    else:
        check_local_vectors()
        print("Local native Chroma roundtrip and copied-index export passed.")

    # The build warms this cache as root. Prove non-root/offline runtime can use it.
    score = _get_model().predict([("public fixture", "public fixture")])
    assert len(score) == 1
    print("Customer-only imports, native Postgres driver/encryption, PDF/PNG and offline reranker passed.")
    snapshot = Path(__file__).with_name("installed-requirements.txt").read_text().splitlines()
    if mode == "cloud":
        from deploy.runtime_hardening import check_runtime
        assert os.geteuid() == 10001
        for tool in ("mount", "umount", "nsenter"):
            assert shutil.which(tool) is None, f"Cloud runtime still exposes {tool}"
        check_cloud_tls()
        print("Customer runtime hardening:", json.dumps(check_runtime()))
    else:
        # The separate local/migration environment intentionally keeps its installer.
        assert f"pip=={version('pip')}" in snapshot, "Local runtime audit snapshot omitted pip"
    print(f"Python {platform.python_version()}; SQLite {sqlite3.sqlite_version}; zlib {zlib.ZLIB_RUNTIME_VERSION}")
    packages = ("streamlit", "pillow", "pypdf", "setuptools", "psycopg") + (("pip", "chromadb") if mode == "local" else ())
    for package in packages:
        print(f"{package}=={version(package)}")


if __name__ == "__main__":
    main()
