"""Operation-local immutable tree snapshots and bounded, spooled blob reads."""
from __future__ import annotations

import io
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, BinaryIO, Callable, Iterator, Protocol, TypeVar


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    kind: str
    oid: str


Fact = TypeVar("Fact")
BATCH_SIZE = 128
CHUNK_SIZE = 64 * 1024


class ByteReader(Protocol):
    def read(self, size: int = -1, /) -> bytes: ...


def selected_path_commands(args: list[str], paths: list[str]) -> list[list[str]]:
    """Batch literal selected-path queries within the existing 64 KiB argv bound."""
    fixed_size = sum(len(arg.encode("utf-8")) + 1 for arg in args)
    commands = []
    batch: list[str] = []
    size = fixed_size
    for path in paths:
        path_size = len(path.encode("utf-8")) + 1
        if fixed_size + path_size > 64 * 1024:
            raise ValueError("Git path exceeds argument batch limit")
        if size + path_size > 64 * 1024:
            commands.append(args + batch)
            batch = []
            size = fixed_size
        batch.append(path)
        size += path_size
    if batch:
        commands.append(args + batch)
    return commands


def resolve_subtrees(root: Path, revisions: list[str], prefix: str, *,
                     env: dict[str, str] | None = None) -> dict[str, tuple[str, str]]:
    """Map each revision containing a tree at prefix to (tree OID, peeled commit)."""
    unique = list(dict.fromkeys(revisions))
    result: dict[str, tuple[str, str]] = {}
    git = ["git", "-C", str(root)]
    # Use NUL input for multiline project paths, keeping the older Git command
    # for ordinary names. With -z a missing response still echoes the raw path.
    separator = "\0" if "\n" in prefix else "\n"
    command = git + ["cat-file", "--batch-check"]
    if separator == "\0":
        command.append("-z")
    for offset in range(0, len(unique), BATCH_SIZE // 2):
        batch = unique[offset:offset + BATCH_SIZE // 2]
        with io.BytesIO() as requests:
            for revision in batch:
                if "\n" in revision:
                    raise ValueError("newline in Git batch query")
                requests.write(f"{revision}^{{commit}}{separator}{revision}:{prefix}{separator}".encode(
                    "utf-8", errors="surrogateescape"))
            result_rows = subprocess.run(command, input=requests.getvalue(), capture_output=True,
                                         check=True, timeout=20, env=env)
            output = io.BytesIO(result_rows.stdout)
            missing: list[bytes] = []
            for revision in batch:
                commit = output.readline().split()
                if len(commit) != 3 or commit[1] != b"commit" or not commit[2].isdigit():
                    raise ValueError(f"unreadable Git commit: {revision}")
                row = output.readline()
                absent = f"{revision}:{prefix} missing\n".encode("utf-8", errors="surrogateescape")
                if separator == "\0" and absent.startswith(row):
                    row += output.read(len(absent) - len(row))
                if row == absent:
                    missing.append(commit[0])
                    continue
                header = row.split()
                # A gitlink outside this object database has no size field.
                if len(header) == 2 and header[1] == b"submodule":
                    continue
                if len(header) != 3 or not header[2].isdigit():
                    raise ValueError(f"unreadable Git path: {revision}:{prefix}")
                if header[1] == b"tree":
                    result[revision] = (header[0].decode("ascii"), commit[0].decode("ascii"))
            if missing:
                # cat-file also reports "missing" for a lost ancestor/tree object.
                # Traverse just these tips, including unchanged paths (--sparse),
                # so a broken object fails while a genuinely absent path passes.
                subprocess.run(git + ["--literal-pathspecs", "rev-list", "--objects", "--no-walk",
                                      "--sparse", "--full-history", "--stdin", "--", prefix],
                               input=b"\n".join(missing) + b"\n", stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE, check=True, timeout=20, env=env)
    return result


def read_tree(root: Path, revision: str, scope: str | None = None,
              *, paths: list[str] | None = None,
              env: dict[str, str] | None = None) -> dict[str, TreeEntry]:
    """Keep literal paths and tree entries (directories must not become deletions).

    Existing scope/default calls retain their command. Selected paths use literal
    pathspecs in finite 64 KiB argument batches, including fixed arguments.
    """
    args = ["git", "-C", str(root), "ls-tree", "-r", "-t", "-z", revision]
    selected_paths = set(paths) if paths is not None else None
    if paths is None:
        if scope is not None:
            args.extend(["--", scope])
        commands = [args]
    else:
        if scope is not None:
            raise ValueError("Git tree scope and selected paths are mutually exclusive")
        # -t preserves a selected directory even when its descendant is also
        # selected. Filter ancestor rows below; do not recurse into descendants.
        args = ["git", "--literal-pathspecs", "-C", str(root), "ls-tree", "-t", "-z", revision, "--"]
        commands = selected_path_commands(args, paths)
    entries = {}
    for command in commands:
        output = subprocess.run(command, capture_output=True, check=True, timeout=20, env=env).stdout
        for row in output.split(b"\0"):
            if not row:
                continue
            header, name = row.split(b"\t", 1)
            mode, kind, oid = header.decode("ascii").split(" ")
            locator = name.decode("utf-8", errors="surrogateescape")
            if selected_paths is None or locator in selected_paths:
                entries[locator] = TreeEntry(mode, kind, oid)
    return entries


@contextmanager
def _blob_pipes(command: list[str], env: dict[str, str] | None) -> Iterator[tuple[IO[bytes], IO[bytes]]]:
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env) as process:
        assert process.stdin is not None and process.stdout is not None
        assert process.stderr is not None
        # Git may fill stderr before answering a request on stdout.
        with ThreadPoolExecutor(max_workers=1) as reader:
            errors = reader.submit(process.stderr.read)
            try:
                yield process.stdin, process.stdout
            finally:
                try:
                    with suppress(BrokenPipeError):
                        process.stdin.close()
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired as exc:
                    process.kill()
                    process.wait()
                    exc.stderr = errors.result()
                    raise
                if process.returncode:
                    raise subprocess.CalledProcessError(process.returncode, command, stderr=errors.result())


def _stream_blobs(root: Path, batch: list[str], observe: Callable[[BinaryIO, int], Fact],
                  env: dict[str, str] | None) -> dict[str, Fact]:
    """Stream one small metadata blob at a time without temporary files."""
    facts = {}
    command = ["git", "-C", str(root), "cat-file", "--batch"]
    with _blob_pipes(command, env) as (requests, output):
        for oid in batch:
            requests.write((oid + "\n").encode("ascii"))
            requests.flush()
            header = output.readline(256).split()
            if len(header) != 3 or header[:2] != [oid.encode("ascii"), b"blob"] or not header[2].isdigit():
                raise ValueError(f"unreadable Git blob: {oid}")
            size = int(header[2])
            body = output.read(size)
            if len(body) != size or output.read(1) != b"\n":
                raise ValueError(f"invalid Git blob body: {oid}")
            with io.BytesIO(body) as stream:
                facts[oid] = observe(stream, size)
                if stream.tell() != size:
                    raise ValueError(f"incomplete Git blob read: {oid}")
    return facts


def read_blob_facts(root: Path, oids: list[str], observe: Callable[[BinaryIO, int], Fact],
                    *, batch_size: int = BATCH_SIZE, exact_commit: str | None = None,
                    env: dict[str, str] | None = None, stream_only: bool = False) -> dict[str, Fact]:
    """Read each unique blob once; observers retain reduced facts, not bodies.

    stream_only=True is for small metadata blobs, one body at a time without disk writes.
    Regular temporary request/output files avoid duplex-pipe deadlocks. Each
    observer consumes exactly one body using bounded reads; batches and files
    close even when Git or an observer fails. Optional exact_commit validates
    the first returned full OID/type using metadata only; this control request
    counts toward batch_size and produces no content fact or body transport.
    """
    if stream_only and exact_commit is not None:
        raise ValueError("stream_only accepts blob queries only")
    unique = list(dict.fromkeys(oids))
    if exact_commit is not None:
        unique.insert(0, exact_commit)
    facts = {}
    for offset in range(0, len(unique), batch_size):
        batch = unique[offset:offset + batch_size]
        if stream_only:
            facts.update(_stream_blobs(root, batch, observe, env))
            continue
        with tempfile.TemporaryFile() as requests, tempfile.TemporaryFile() as output:
            commit_control_batch = exact_commit is not None and offset == 0
            lines = (["info " + batch[0]] + ["contents " + oid for oid in batch[1:]]
                     if commit_control_batch else batch)
            requests.write(("\n".join(lines) + "\n").encode("ascii"))
            requests.seek(0)
            try:
                subprocess.run(["git", "-C", str(root), "cat-file",
                                "--batch-command" if commit_control_batch else "--batch"],
                               stdin=requests, stdout=output, stderr=subprocess.PIPE,
                               check=True, timeout=20, env=env)
            except subprocess.CalledProcessError as exc:
                # Git before 2.36 lacks batch-command. Only that explicit option
                # rejection permits compatibility fallback, never object errors.
                if (not commit_control_batch or not isinstance(exc.stderr, bytes)
                        or b"unknown option" not in exc.stderr or b"batch-command" not in exc.stderr):
                    raise
                verify_blob_objects(root, [], exact_commit=exact_commit, env=env)
                return read_blob_facts(root, oids, observe, batch_size=batch_size, env=env)
            output.seek(0)
            for index, oid in enumerate(batch):
                commit_control = exact_commit is not None and offset == 0 and index == 0
                kind = b"commit" if commit_control else b"blob"
                header = output.readline(256).split()
                if len(header) != 3 or header[0].decode("ascii") != oid or header[1] != kind:
                    raise ValueError(f"unreadable Git blob: {oid}")
                size = int(header[2])
                if size < 0:
                    raise ValueError(f"invalid Git blob size: {oid}")
                start = output.tell()
                if commit_control:
                    # An info response has no body or trailing body separator.
                    continue
                facts[oid] = observe(output, size)
                if output.tell() != start + size or output.read(1) != b"\n":
                    raise ValueError(f"invalid Git blob body: {oid}")
    return facts


def verify_blob_objects(root: Path, oids: list[str], *, batch_size: int = BATCH_SIZE,
                        exact_commit: str | None = None, env: dict[str, str] | None = None) -> None:
    """Retain actual object availability checks when content SHA256 is reused.

    A tree entry alone does not prove its promised blob is locally available.
    Let Git resolve/fetch the object as before, without rereading its body.
    Optional exact_commit adds one exact commit OID/type metadata assertion,
    including when no blobs are requested, within the first bounded batch.
    """
    unique = list(dict.fromkeys(oids))
    if exact_commit is not None:
        unique.insert(0, exact_commit)
    for offset in range(0, len(unique), batch_size):
        batch = unique[offset:offset + batch_size]
        with tempfile.TemporaryFile() as requests, tempfile.TemporaryFile() as output:
            requests.write(("\n".join(batch) + "\n").encode("ascii"))
            requests.seek(0)
            subprocess.run(["git", "-C", str(root), "cat-file", "--batch-check"],
                           stdin=requests, stdout=output, stderr=subprocess.PIPE,
                           check=True, timeout=20, env=env)
            output.seek(0)
            for index, oid in enumerate(batch):
                kind = b"commit" if exact_commit is not None and offset == 0 and index == 0 else b"blob"
                header = output.readline(256).split()
                if (len(header) != 3 or header[0].decode("ascii") != oid
                        or header[1] != kind or not header[2].isdigit()):
                    raise ValueError(f"unreadable Git blob: {oid}")


def hash_blob(stream: ByteReader, size: int) -> str:
    """SHA256 raw content using bounded reads, including empty blobs."""
    import hashlib

    digest = hashlib.sha256()
    while size:
        chunk = stream.read(min(size, CHUNK_SIZE))
        if not chunk:
            raise ValueError("truncated Git blob")
        digest.update(chunk)
        size -= len(chunk)
    return digest.hexdigest()
