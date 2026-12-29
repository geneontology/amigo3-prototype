"""Long-running sequence searches: InterProScan (TreeGrafter placement, domains, InterPro2GO)
and BLAST against Swiss-Prot, run at EMBL-EBI's Job Dispatcher or by a local InterProScan.

A job is keyed by sequence checksum and method, so a protein pasted in several runs
is searched once. Jobs persist in SQLite beside the query store; a runner thread in
the server submits queued jobs, keeps at most ``MAX_ACTIVE`` in flight at EBI (which
asks for no more than 30 at a time), polls them and stores a compact parsed result.
Whoever queued jobs take turns, so one large batch does not hold up the next visitor. An
error in one job fails that job, with a reason; the thread goes on with the others.

InterProScan placement has selectable backends (``AMIGO3_SEQUENCE_BACKEND``):

- ``ebi`` (the default): EMBL-EBI's Job Dispatcher, asynchronous submit and poll.
- ``interproscan``: a local InterProScan 5 (``AMIGO3_INTERPROSCAN``), run by the runner thread.
- ``lean``: PANTHER (TreeGrafter) and Pfam on this host, from the data in
  ``AMIGO3_SEQUENCE_DATA`` (see ``amigo3.sequence_search``), run by the runner thread.

BLAST always runs at EBI. EBI requires a contact email on every submission. It comes
only from the ``AMIGO3_EBI_EMAIL`` setting; without it, EBI methods are unavailable
and pages say so.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import logging
import os
import signal
import sqlite3
import subprocess
import tempfile
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import httpx

LOG = logging.getLogger(__name__)
EBI = "https://www.ebi.ac.uk/Tools/services/rest"
MAX_ACTIVE = 25
POLL_SECONDS = 15.0
# A failed job is retried when a run is opened again, after this long.
RETRY_SECONDS = 3600
# A job EBI has given no usable answer about for this long is failed, which frees its place.
GIVE_UP_SECONDS = 3600
# HTTP client errors that say "not now" rather than "no".
NOT_NOW = {408, 425, 429}
JOB_VERSION = {"interproscan": "ips-1", "blast": "blast-1"}
TOOLS = {"interproscan": "iprscan5", "blast": "ncbiblast"}
PARAMETERS = {
    "interproscan": {"goterms": "true", "pathways": "false", "stype": "p"},
    "blast": {
        "program": "blastp",
        "database": "uniprotkb_swissprot",
        "stype": "protein",
        "exp": "1e-5",
        "alignments": "5",
        "scores": "5",
    },
}
FINAL = {"done", "failed"}
LOCAL = "local"  # The external ID of a job running in this process.
# EBI Job Dispatcher statuses.
EBI_RUNNING = {"QUEUED", "RUNNING", "PENDING"}
EBI_FAILED = {"ERROR", "FAILURE", "NOT_FOUND"}


BACKENDS = ("ebi", "interproscan", "lean")
EBI_EMAIL_REASON = "Set AMIGO3_EBI_EMAIL (a contact address EMBL-EBI requires)"


@dataclass
class SequenceSettings:
    """Which backend places new sequences, and which long-running methods this server can run."""

    backend: str = "ebi"
    ebi_email: str | None = None
    interproscan: list[str] | None = None  # A local InterProScan command, e.g. ["/opt/ips/interproscan.sh"].
    data: Path | None = None  # The lean backend's data (``amigo3 fetch-sequence-data``).

    def __post_init__(self):
        if self.backend not in BACKENDS:
            raise ValueError(
                f"Unknown sequence backend {self.backend!r}; expected one of {', '.join(BACKENDS)}"
            )

    @classmethod
    def from_env(cls) -> SequenceSettings:
        """Settings from ``AMIGO3_SEQUENCE_BACKEND``, ``AMIGO3_EBI_EMAIL``, ``AMIGO3_INTERPROSCAN``
        and ``AMIGO3_SEQUENCE_DATA``."""
        command, data = os.environ.get("AMIGO3_INTERPROSCAN"), os.environ.get("AMIGO3_SEQUENCE_DATA")
        return cls(
            backend=os.environ.get("AMIGO3_SEQUENCE_BACKEND") or "ebi",
            ebi_email=os.environ.get("AMIGO3_EBI_EMAIL") or None,
            interproscan=command.split() if command else None,
            data=Path(data) if data else None,
        )

    def methods(self) -> dict[str, str | None]:
        """Each method's availability: None when it can run, else why not.

        >>> SequenceSettings().methods()["interproscan"]
        'Set AMIGO3_EBI_EMAIL (a contact address EMBL-EBI requires) to search new sequences'
        >>> SequenceSettings(ebi_email="me@example.org").methods()
        {'interproscan': None, 'blast': None}
        >>> SequenceSettings(backend="interproscan").methods()["interproscan"]
        'Set AMIGO3_INTERPROSCAN to the local InterProScan command'
        >>> SequenceSettings(backend="lean").methods()["interproscan"]
        'Set AMIGO3_SEQUENCE_DATA to the directory amigo3 fetch-sequence-data prepared'
        """
        ebi = None if self.ebi_email else EBI_EMAIL_REASON
        if self.backend == "ebi":
            placement = ebi and ebi + " to search new sequences"
        elif self.backend == "interproscan":
            placement = (
                None if self.interproscan else "Set AMIGO3_INTERPROSCAN to the local InterProScan command"
            )
        else:
            placement = lean_reason(self.data)
        return {"interproscan": placement, "blast": ebi and ebi + " to search Swiss-Prot"}

    def version(self, method: str) -> str:
        """The job version: a result is reused only from a backend that gives the same output.

        EBI and a local InterProScan 5 report the same thing, so they share results; the lean
        backend runs fewer member databases, so its results are kept apart, and by the releases
        of its data (``sequence_search.job_version``).

        >>> SequenceSettings().version("interproscan"), SequenceSettings(backend="interproscan").version("interproscan")
        ('ips-1', 'ips-1')
        >>> SequenceSettings(backend="lean").version("interproscan"), SequenceSettings(backend="lean").version("blast")
        ('lean-1', 'blast-1')
        """
        if self.backend == "lean" and method == "interproscan":
            from amigo3.sequence_search import job_version

            return job_version(self.data)
        return JOB_VERSION[method]

    def searcher(self):
        """The in-process search of a local backend: a function from a sequence to InterProScan JSON."""
        if self.backend == "interproscan":
            return LocalInterProScan(self.interproscan)
        from amigo3.sequence_search import LeanSearch

        return LeanSearch(self.data)

    @property
    def local(self) -> bool:
        """Whether InterProScan runs in this process rather than at EBI."""
        return self.backend != "ebi"

    @property
    def where(self) -> str:
        """Where new sequences are searched, for pages.

        >>> SequenceSettings().where, SequenceSettings(backend="interproscan").where
        ('at EMBL-EBI', 'on this server')
        """
        return "on this server" if self.local else "at EMBL-EBI"


def lean_reason(data: Path | None) -> str | None:
    """Why the lean backend cannot run, or None when it can."""
    if data is None:
        return "Set AMIGO3_SEQUENCE_DATA to the directory amigo3 fetch-sequence-data prepared"
    if not (data / "manifest.json").exists():
        return f"Run amigo3 fetch-sequence-data to prepare {data}"
    if importlib.util.find_spec("treegrafter") is None or importlib.util.find_spec("pyhmmer") is None:
        return "Install the sequence-search extra (Python 3.12 or later) for the lean backend"
    return None


class JobStore:
    """Jobs per (checksum, method): queued → submitted → done | failed."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS jobs (checksum TEXT NOT NULL, method TEXT NOT NULL, "
                "version TEXT NOT NULL, sequence TEXT NOT NULL, state TEXT NOT NULL, external_id TEXT, "
                "error TEXT, result TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL, "
                "PRIMARY KEY (checksum, method, version))"
            )

    def connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def ensure(self, checksum: str, method: str, sequence: str, version: str | None = None) -> dict:
        """The job for this sequence and method, queued now if there is none (or it failed long ago)."""
        now, version = time.time(), version or JOB_VERSION[method]
        with self.lock, closing(self.connect()) as db, db:
            row = db.execute(
                "SELECT * FROM jobs WHERE checksum=? AND method=? AND version=?", (checksum, method, version)
            ).fetchone()
            if row is None or (row["state"] == "failed" and row["updated_at"] < now - RETRY_SECONDS):
                db.execute(
                    "INSERT OR REPLACE INTO jobs VALUES (?,?,?,?,'queued',NULL,NULL,NULL,?,?)",
                    (checksum, method, version, sequence, now, now),
                )
                row = db.execute(
                    "SELECT * FROM jobs WHERE checksum=? AND method=? AND version=?",
                    (checksum, method, version),
                ).fetchone()
        return job_view(row)

    def in_state(self, *states: str) -> list[dict]:
        marks = ",".join("?" * len(states))
        with closing(self.connect()) as db:
            rows = db.execute(
                f"SELECT * FROM jobs WHERE state IN ({marks}) ORDER BY created_at", states
            ).fetchall()
        return [{**job_view(r), "sequence": r["sequence"], "version": r["version"]} for r in rows]

    def update(self, job: dict, **fields) -> None:
        fields.setdefault("updated_at", time.time())
        if "result" in fields:
            fields["result"] = json.dumps(fields["result"])
        assignments = ", ".join(f"{k}=?" for k in fields)
        with self.lock, closing(self.connect()) as db, db:
            db.execute(
                f"UPDATE jobs SET {assignments} WHERE checksum=? AND method=? AND version=?",
                (*fields.values(), job["checksum"], job["method"], job["version"]),
            )


def job_view(row) -> dict:
    return {
        "checksum": row["checksum"],
        "method": row["method"],
        "version": row["version"],
        "state": row["state"],
        "external_id": row["external_id"],
        "error": row["error"],
        "result": json.loads(row["result"]) if row["result"] else None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class EbiDispatcher:
    """EMBL-EBI Job Dispatcher REST: run, status and result for one tool."""

    def __init__(self, email: str, client: httpx.Client | None = None, base: str = EBI):
        self.email, self.base = email, base.rstrip("/")
        self.client = client or httpx.Client(timeout=60, headers={"User-Agent": "AmiGO3 sequence annotation"})

    def submit(self, method: str, sequence: str) -> str:
        response = self.client.post(
            f"{self.base}/{TOOLS[method]}/run",
            data={"email": self.email, "title": "amigo3", "sequence": sequence, **PARAMETERS[method]},
        )
        response.raise_for_status()
        return response.text.strip()

    def status(self, method: str, job_id: str) -> str:
        response = self.client.get(f"{self.base}/{TOOLS[method]}/status/{job_id}")
        response.raise_for_status()
        return response.text.strip()

    def result(self, method: str, job_id: str) -> dict:
        response = self.client.get(f"{self.base}/{TOOLS[method]}/result/{job_id}/json")
        response.raise_for_status()
        return response.json()


class LocalInterProScan:
    """Runs a local InterProScan on one sequence at a time and returns its JSON output.

    InterProScan is a script that starts Java, which starts the member databases' programs.
    They run in a process group of their own, so that ``stop`` (or a timeout) ends them all.
    """

    def __init__(self, command: list[str]):
        self.command = command
        self.lock = threading.Lock()
        self.process: subprocess.Popen | None = None
        self.stopped = False

    def __call__(self, sequence: str) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            fasta, output = Path(directory) / "query.fasta", Path(directory) / "query.json"
            fasta.write_text(f">query\n{sequence}\n")
            command = [*self.command, "-i", str(fasta), "-f", "JSON", "-o", str(output), "-goterms", "-dp"]
            with self.lock:
                if self.stopped:
                    raise InterruptedError("The server is stopping")
                process = self.process = subprocess.Popen(
                    command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True
                )
            try:
                messages = process.communicate(timeout=3600)
            except BaseException:
                end_group(process)
                raise
            finally:
                self.process = None
            if process.returncode:
                raise subprocess.CalledProcessError(process.returncode, command, *messages)
            return json.loads(output.read_text())

    def stop(self) -> None:
        """End the running search, if there is one, and start no more."""
        with self.lock:
            self.stopped, process = True, self.process
        if process:
            end_group(process)


def end_group(process: subprocess.Popen, grace: float = 3) -> None:
    """End a process that leads its own group, and all it started: asked first, then killed."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        # None left, or (macOS) only ones that have ended already.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, number)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=grace)


class JobRunner:
    """Advances jobs: submits queued ones within the EBI limit, polls, parses finished results."""

    def __init__(
        self,
        store: JobStore,
        settings: SequenceSettings,
        ebi: EbiDispatcher | None = None,
        poll_seconds: float = POLL_SECONDS,
        local=None,
    ):
        # ``local`` (tests) stands in for the backend's in-process search, made on first use
        # and again when the job version changes (the lean backend's data was replaced).
        self.store, self.settings, self.poll_seconds, self.local = store, settings, poll_seconds, local
        self.local_version: str | None = None
        # Who asked for each queued job, and each requester's last turn. A requester is a client
        # address, so this is kept in memory only, as the query store's rate limit is. Jobs queued
        # by another process or before a restart count as one requester, until a page re-reads them.
        self.requesters: dict[tuple, str] = {}
        self.turns: dict[str, int] = {}
        self.ebi = ebi or (EbiDispatcher(settings.ebi_email) if settings.ebi_email else None)
        self.stopping = threading.Event()
        self.wake = threading.Event()
        self.thread: threading.Thread | None = None

    def available(self) -> dict[str, str | None]:
        return self.settings.methods()

    def ensure(self, checksum: str, method: str, sequence: str, requester: str = "") -> dict:
        """The job for this sequence and method under this runner's backend."""
        job = self.store.ensure(checksum, method, sequence, self.settings.version(method))
        if requester and job["state"] == "queued":
            self.requesters.setdefault(job_key(job), requester)
        return job

    def step(self) -> None:
        """One pass: poll submitted EBI jobs, then submit or run queued ones, requesters in turn."""
        self.fail_superseded()
        self.poll_submitted()
        polled, active = time.monotonic(), len(self.at_ebi())
        # The queue is read again for each job: a local search takes a while, and others may ask meanwhile.
        while not self.stopping.is_set() and (job := self.next_job(active < MAX_ACTIVE)):
            if self.runs_here(job):
                self.run_local(job)
                if time.monotonic() - polled >= self.poll_seconds:
                    self.poll_submitted()
                    polled, active = time.monotonic(), len(self.at_ebi())
            else:
                self.submit(job)
                active += 1

    def runs_here(self, job: dict) -> bool:
        return job["method"] == "interproscan" and self.settings.local

    def at_ebi(self) -> list[dict]:
        return [j for j in self.store.in_state("submitted") if j["external_id"] != LOCAL]

    def poll_submitted(self) -> None:
        # Without an EBI client (the email was unset since), EBI jobs wait until it is set again.
        for job in self.at_ebi() if self.ebi else []:
            self.poll(job)

    def next_job(self, ebi_free: bool) -> dict | None:
        """The queued job to start now: the oldest one of whoever has waited longest for a turn."""
        versions = {method: self.settings.version(method) for method in JOB_VERSION}
        # A job queued under another backend is left to it: this one has its own for the sequence.
        queued = [j for j in self.store.in_state("queued") if j["version"] == versions.get(j["method"])]
        here = self.available()["interproscan"] is None
        job = min(
            (j for j in queued if (here if self.runs_here(j) else self.ebi and ebi_free)),
            key=lambda j: self.turns.get(self.requesters.get(job_key(j), ""), 0),
            default=None,
        )
        if job:
            waiting = {self.requesters.get(job_key(j), "") for j in queued}
            self.turns = {r: turn for r, turn in self.turns.items() if r in waiting}
            requester = self.requesters.pop(job_key(job), "")
            self.turns[requester] = max(self.turns.values(), default=0) + 1
        return job

    def fail_superseded(self) -> None:
        """Fail lean searches queued for data that has been replaced: nothing would run them. A run
        that is opened again queues its own, for the data there is now."""
        if self.settings.backend != "lean" or self.available()["interproscan"]:
            return
        version = self.settings.version("interproscan")
        for job in self.store.in_state("queued"):
            if job["version"].startswith("lean-") and job["version"] != version:
                self.fail(job, "The sequence-search data was replaced before this search ran")

    def fail(self, job: dict, reason: str, trace: bool = False) -> None:
        """Fail one job, with the reason its card shows."""
        LOG.warning("%s job %s failed: %s", job["method"], job["checksum"], reason, exc_info=trace)
        self.store.update(job, state="failed", error=reason)

    def submit(self, job: dict) -> None:
        try:
            external_id = self.ebi.submit(job["method"], job["sequence"])
        except httpx.HTTPError as error:
            self.fail(job, f"EBI submission failed: {ebi_message(error)}")
        except Exception as error:
            self.fail(job, f"EBI submission failed: {error_text(error)}", trace=True)
        else:
            self.store.update(job, state="submitted", external_id=external_id)

    def poll(self, job: dict) -> None:
        status = result = None
        try:
            status = self.ebi.status(job["method"], job["external_id"])
            if status == "FINISHED":
                result = PARSERS[job["method"]](self.ebi.result(job["method"], job["external_id"]))
        except httpx.HTTPError as error:
            self.poll_failed(job, error, finished=status == "FINISHED")
        except Exception as error:
            self.fail(job, f"EBI's result could not be read: {error_text(error)}", trace=True)
        else:
            if status in EBI_RUNNING:
                self.store.update(job, error=None)
            elif status == "FINISHED":
                self.store.update(job, state="done", error=None, result=result)
            else:
                self.fail(job, f"EBI job {job['external_id']} ended with {status}")

    def poll_failed(self, job: dict, error: httpx.HTTPError, finished: bool) -> None:
        """Leave the job for the next pass, unless its result was refused or EBI has not answered
        for ``GIVE_UP_SECONDS``."""
        message, now = ebi_message(error), time.time()
        # While checks fail, updated_at stays at the first failure.
        since = job["updated_at"] if job["error"] else now
        code = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else 0
        if finished and 400 <= code < 500 and code not in NOT_NOW:
            self.fail(job, f"EBI refused the result of a finished job: {message}")
        elif now - since >= GIVE_UP_SECONDS:
            self.fail(job, f"EBI status checks failed for {round((now - since) / 60)} minutes: {message}")
        else:
            self.store.update(job, error=f"EBI status check failed: {message}", updated_at=since)

    def run_local(self, job: dict) -> None:
        self.store.update(job, state="submitted", external_id=LOCAL)
        try:
            if self.local is None or self.local_version not in (None, job["version"]):
                self.local, self.local_version = self.settings.searcher(), job["version"]
            # stop() ends the search it finds in self.local; it did not find one made since.
            result = None if self.stopping.is_set() else parse_interproscan(self.local(job["sequence"]))
        except Exception as error:
            if not self.stopping.is_set():
                self.fail(job, f"Local search failed: {error_text(error)}", trace=True)
                return
            result = None
        if result is None:  # Ended by stop(), not by an error: the next server runs it.
            self.store.update(job, state="queued", external_id=None)
        else:
            self.store.update(job, state="done", result=result)

    def run(self) -> None:
        healthy = True
        while not self.stopping.is_set():
            try:
                if not healthy:
                    self.requeue_interrupted()
                self.step()
                healthy = True
            except Exception:
                # Not one job's error (those fail the job), e.g. the job store cannot be written.
                healthy = False
                LOG.exception("Sequence job pass failed; trying again in %s seconds", self.poll_seconds)
            self.wake.wait(self.poll_seconds)
            self.wake.clear()

    def requeue_interrupted(self) -> None:
        """Queue again the local runs the last server, or a failed pass, stopped in the middle of."""
        for job in self.store.in_state("submitted"):
            if job["external_id"] == LOCAL:
                self.store.update(job, state="queued", external_id=None)

    def start(self) -> None:
        self.requeue_interrupted()
        if self.thread is None and any(v is None for v in self.available().values()):
            self.thread = threading.Thread(target=self.run, name="sequence-jobs", daemon=True)
            self.thread.start()

    def stop(self) -> None:
        self.stopping.set()
        self.wake.set()
        if end := getattr(self.local, "stop", None):
            end()
        if self.thread:
            self.thread.join(timeout=10)

    def nudge(self) -> None:
        """Wake the runner now, e.g. when a run queues new jobs."""
        self.wake.set()

    def wait(self, checksums: list[str], timeout: float, progress=None) -> None:
        """Advance jobs in this thread until those for these checksums settle (used by the CLI)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.step()
            # Not those of another backend, or of replaced data: they do not advance here.
            pending = [
                j
                for j in self.store.in_state("queued", "submitted")
                if j["checksum"] in set(checksums) and j["version"] == self.settings.version(j["method"])
            ]
            if progress:
                progress(len(pending))
            if not pending:
                return
            time.sleep(self.poll_seconds)


def default_runner(state_dir: Path) -> JobRunner:
    """The runner the server and CLI use: jobs in the state directory, methods from the environment."""
    return JobRunner(JobStore(state_dir / "sequence-jobs.sqlite"), SequenceSettings.from_env())


def job_key(job: dict) -> tuple[str, str, str]:
    return job["checksum"], job["method"], job["version"]


def error_text(error: Exception) -> str:
    """An unexpected error's type and message.

    >>> error_text(KeyError("signature")), error_text(ValueError())
    ("KeyError: 'signature'", 'ValueError')
    """
    return f"{type(error).__name__}: {error}" if str(error) else type(error).__name__


def ebi_message(error: httpx.HTTPError) -> str:
    """EBI explains refusals (e.g. a fair-use block) in an XML <description>; show that text."""
    if isinstance(error, httpx.HTTPStatusError):
        text = error.response.text
        if "<description>" in text:
            return text.split("<description>", 1)[1].split("</description>", 1)[0].strip()
        return f"HTTP {error.response.status_code}"
    return str(error) or type(error).__name__


def parse_interproscan(raw: dict) -> dict:
    """InterPro entries with coordinates and InterPro2GO terms, unintegrated signatures, and the
    PANTHER match (family, subfamily, TreeGrafter graft point, score) from InterProScan JSON.

    >>> parse_interproscan({"interproscan-version": "5.77-108.0", "results": [{"matches": [
    ...   {"signature": {"accession": "PTHR1", "name": "FAM", "signatureLibraryRelease": {"library": "PANTHER", "version": "19.0"},
    ...     "entry": {"accession": "IPR1", "name": "F", "description": "Fam", "type": "FAMILY", "goXRefs": [{"id": "GO:1"}]}},
    ...    "model-ac": "PTHR1:SF2", "name": "SUB", "score": 291.6, "evalue": 8.8e-84, "graftPoint": "PTN1", "proteinClass": None,
    ...    "locations": [{"start": 1, "end": 90}]},
    ...   {"signature": {"accession": "PF1", "name": "dom", "signatureLibraryRelease": {"library": "PFAM", "version": "37"}, "entry": None},
    ...    "locations": [{"start": 5, "end": 50}]}]}]})  # doctest: +NORMALIZE_WHITESPACE
    {'version': '5.77-108.0',
     'domains': [{'accession': 'IPR1', 'name': 'Fam', 'type': 'family', 'locations': [{'start': 1, 'end': 90}],
                  'go_terms': ['GO:1'], 'signatures': ['PTHR1']}],
     'unintegrated': [{'accession': 'PF1', 'library': 'PFAM', 'name': 'dom', 'locations': [{'start': 5, 'end': 50}]}],
     'panther': {'family_id': 'PTHR1', 'family_name': 'FAM', 'subfamily_id': 'PTHR1:SF2', 'subfamily_name': 'SUB',
                 'graft_point': 'PTN1', 'score': 291.6, 'evalue': 8.8e-84, 'release': '19.0'}}
    """
    results = raw.get("results") or [{}]
    entries: dict[str, dict] = {}
    unintegrated, panther = [], None
    for match in results[0].get("matches", []):
        signature = match["signature"]
        library = signature["signatureLibraryRelease"]["library"]
        locations = [{"start": loc["start"], "end": loc["end"]} for loc in match.get("locations", [])]
        if library == "PANTHER" and (panther is None or match.get("score", 0) > panther["score"]):
            subfamily = match.get("model-ac") if ":SF" in (match.get("model-ac") or "") else None
            panther = {
                "family_id": signature["accession"],
                "family_name": signature.get("name") or "",
                "subfamily_id": subfamily,
                "subfamily_name": (match.get("name") or "") if subfamily else "",
                "graft_point": match.get("graftPoint"),
                "score": match.get("score"),
                "evalue": match.get("evalue"),
                "release": signature["signatureLibraryRelease"].get("version", ""),
            }
        entry = signature.get("entry")
        if not entry:
            unintegrated.append(
                {
                    "accession": signature["accession"],
                    "library": library,
                    "name": signature.get("name") or "",
                    "locations": locations,
                }
            )
            continue
        found = entries.setdefault(
            entry["accession"],
            {
                "accession": entry["accession"],
                "name": entry.get("description") or entry.get("name") or "",
                "type": (entry.get("type") or "").lower(),
                "locations": [],
                "go_terms": sorted({g["id"] for g in entry.get("goXRefs") or []}),
                "signatures": [],
            },
        )
        found["signatures"].append(signature["accession"])
        for location in locations:
            if location not in found["locations"]:
                found["locations"].append(location)
    for entry in entries.values():
        entry["locations"].sort(key=lambda loc: loc["start"])
    return {
        "version": raw.get("interproscan-version", ""),
        "domains": sorted(
            entries.values(), key=lambda e: e["locations"][0]["start"] if e["locations"] else 0
        ),
        "unintegrated": unintegrated,
        "panther": panther,
    }


def parse_blast(raw: dict) -> dict:
    """The top Swiss-Prot hits of an EBI NCBI BLAST JSON result, with query coverage.

    >>> parse_blast({"query_len": 300, "hits": [{"hit_acc": "P1", "hit_id": "ONE_HUMAN", "hit_uni_de": "Protein one",
    ...   "hit_uni_os": "Homo sapiens", "hit_uni_gn": "ONE", "hit_len": 310, "hit_hsps": [{"hsp_identity": 41.5,
    ...   "hsp_expect": 1e-60, "hsp_query_from": 1, "hsp_query_to": 270}]}]})  # doctest: +NORMALIZE_WHITESPACE
    {'hits': [{'accession': 'P1', 'entry_name': 'ONE_HUMAN', 'description': 'Protein one', 'organism': 'Homo sapiens',
               'gene': 'ONE', 'identity': 41.5, 'evalue': 1e-60, 'query_coverage': 90.0, 'length': 310}]}
    """
    hits, query_length = [], raw.get("query_len") or 0
    for hit in (raw.get("hits") or [])[:5]:
        hsp = (hit.get("hit_hsps") or [{}])[0]
        covered = (hsp.get("hsp_query_to") or 0) - (hsp.get("hsp_query_from") or 1) + 1
        hits.append(
            {
                "accession": hit.get("hit_acc"),
                "entry_name": hit.get("hit_id", ""),
                "description": hit.get("hit_uni_de") or hit.get("hit_desc", ""),
                "organism": hit.get("hit_uni_os") or hit.get("hit_os", ""),
                "gene": hit.get("hit_uni_gn", ""),
                "identity": hsp.get("hsp_identity"),
                "evalue": hsp.get("hsp_expect"),
                "query_coverage": round(100 * covered / query_length, 1) if query_length else None,
                "length": hit.get("hit_len"),
            }
        )
    return {"hits": hits}


PARSERS = {"interproscan": parse_interproscan, "blast": parse_blast}
