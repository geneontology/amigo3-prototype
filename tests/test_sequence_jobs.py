"""The sequence-job runner when things go wrong: bad and refused results, errors in a pass,
stopping during a local search, and one requester queueing far more than another."""

import subprocess
import time

import httpx
import pytest

from amigo3 import sequence_jobs
from amigo3.sequence_jobs import EbiDispatcher, JobRunner, JobStore, SequenceSettings

GOOD = {"interproscan-version": "5", "results": [{"matches": []}]}


def panther_match(score):
    release = {"library": "PANTHER", "version": "19.0"}
    return {"signature": {"accession": "PTHR1", "signatureLibraryRelease": release}, "score": score}


class Ebi:
    """An EBI whose every job has finished; ``result`` and ``status`` answer for a job's sequence."""

    def __init__(self, result=lambda sequence: httpx.Response(200, json=GOOD), status=None):
        self.result, self.status, self.submitted = result, status, []

    def handle(self, request: httpx.Request) -> httpx.Response:
        action, *rest = request.url.path.split("/iprscan5/")[1].split("/")
        if action == "run":
            self.submitted.append(dict(httpx.QueryParams(request.content.decode()))["sequence"])
            return httpx.Response(200, text=f"job-{len(self.submitted) - 1}")
        sequence = self.submitted[int(rest[0].removeprefix("job-"))]
        if action == "status":
            return self.status(sequence) if self.status else httpx.Response(200, text="FINISHED")
        return self.result(sequence)

    def runner(self, path, **options) -> JobRunner:
        client = httpx.Client(transport=httpx.MockTransport(self.handle))
        settings = SequenceSettings(ebi_email="ops@example.org")
        return JobRunner(JobStore(path), settings, EbiDispatcher("ops@example.org", client), **options)


def local_runner(path, search, **options) -> JobRunner:
    settings = SequenceSettings(backend="interproscan", interproscan=["ips"])
    return JobRunner(JobStore(path), settings, local=search, **options)


def jobs(runner) -> dict[str, dict]:
    return {j["checksum"]: j for j in runner.store.in_state("queued", "submitted", "done", "failed")}


def wait_for(condition, seconds: float = 10):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


@pytest.mark.parametrize(
    "bad,reason",
    [
        (httpx.Response(200, text='{"results": [{"mat'), "JSONDecodeError"),
        (
            httpx.Response(200, json={"results": [{"matches": [panther_match(None), panther_match(5)]}]}),
            "TypeError",
        ),
    ],
)
def test_an_unreadable_result_fails_its_job_only(tmp_path, bad, reason, caplog):
    runner = Ebi(lambda s: bad if s == "BAD" else httpx.Response(200, json=GOOD)).runner(
        tmp_path / "jobs.sqlite", poll_seconds=0.01
    )
    runner.ensure("bad", "interproscan", "BAD")
    runner.ensure("good", "interproscan", "MKV")
    runner.start()
    try:
        wait_for(lambda: jobs(runner)["good"]["state"] == "done")
        assert runner.thread.is_alive()
    finally:
        runner.stop()
    failed = jobs(runner)["bad"]
    assert failed["state"] == "failed"
    assert failed["error"].startswith(f"EBI's result could not be read: {reason}")
    assert "interproscan job bad failed" in caplog.text


def test_an_unexpected_local_error_fails_its_job_only(tmp_path):
    def search(sequence):
        if sequence == "BAD":
            raise RuntimeError("hmmsearch failed")
        return GOOD

    runner = local_runner(tmp_path / "jobs.sqlite", search)
    runner.ensure("bad", "interproscan", "BAD")
    runner.ensure("good", "interproscan", "MKV")
    runner.step()
    assert jobs(runner)["bad"]["error"] == "Local search failed: RuntimeError: hmmsearch failed"
    assert {k: j["state"] for k, j in jobs(runner).items()} == {"bad": "failed", "good": "done"}


def test_a_refused_result_fails_and_a_passing_error_is_retried(tmp_path):
    answers = {"GONE": [400], "BUSY": [503, 429]}

    def result(sequence):
        if answers.get(sequence):
            return httpx.Response(answers[sequence].pop(0))
        return httpx.Response(200, json=GOOD)

    runner = Ebi(result).runner(tmp_path / "jobs.sqlite")
    runner.ensure("gone", "interproscan", "GONE")
    runner.ensure("busy", "interproscan", "BUSY")
    runner.step()  # Submits both.
    runner.step()
    assert jobs(runner)["gone"]["state"] == "failed"
    assert jobs(runner)["gone"]["error"] == "EBI refused the result of a finished job: HTTP 400"
    assert jobs(runner)["busy"]["state"] == "submitted"
    assert jobs(runner)["busy"]["error"] == "EBI status check failed: HTTP 503"
    runner.step()
    assert jobs(runner)["busy"]["state"] == "submitted"
    runner.step()
    assert jobs(runner)["busy"]["state"] == "done" and jobs(runner)["busy"]["error"] is None


def test_status_checks_that_keep_failing_give_the_job_up(tmp_path, monkeypatch):
    now, answer = [time.time()], [httpx.Response(500)]
    monkeypatch.setattr(sequence_jobs.time, "time", lambda: now[0])
    runner = Ebi(status=lambda s: answer[0]).runner(tmp_path / "jobs.sqlite")
    runner.ensure("C", "interproscan", "MKV")
    runner.step()
    for _ in range(3):  # An answer in between starts the hour again.
        now[0] += sequence_jobs.GIVE_UP_SECONDS - 1
        answer[0] = httpx.Response(500)
        runner.step()
        assert jobs(runner)["C"]["error"] == "EBI status check failed: HTTP 500"
        answer[0] = httpx.Response(200, text="RUNNING")
        runner.step()
        assert jobs(runner)["C"]["state"] == "submitted" and jobs(runner)["C"]["error"] is None
    answer[0] = httpx.Response(500)
    for _ in range(2):
        runner.step()
        assert jobs(runner)["C"]["state"] == "submitted"
        now[0] += sequence_jobs.GIVE_UP_SECONDS / 2
    runner.step()
    assert jobs(runner)["C"]["state"] == "failed"
    assert jobs(runner)["C"]["error"] == "EBI status checks failed for 60 minutes: HTTP 500"


def test_the_thread_survives_an_error_in_a_pass(tmp_path, monkeypatch, caplog):
    """E.g. the job store cannot be written: the pass ends, the next one finishes the job."""
    runner = local_runner(tmp_path / "jobs.sqlite", lambda s: GOOD, poll_seconds=0.05)
    update, failures = runner.store.update, []

    def broken(job, **fields):
        if fields.get("state") == "done" and len(failures) < 3:
            failures.append(time.monotonic())
            raise OSError("disk full")
        update(job, **fields)

    monkeypatch.setattr(runner.store, "update", broken)
    runner.ensure("C", "interproscan", "MKV")
    runner.start()
    try:
        wait_for(lambda: jobs(runner)["C"]["state"] == "done")
        assert runner.thread.is_alive()
    finally:
        runner.stop()
    assert len(failures) == 3 and "disk full" in caplog.text
    # Passes that fail are as far apart as those that do not.
    assert failures[2] - failures[0] >= 0.1


def running(pid: str) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def test_stopping_ends_a_local_search_and_all_it_started(tmp_path):
    pids = tmp_path / "pids"
    # Like interproscan.sh: a script whose child does the work.
    script = f'sleep 300 & echo "$$ $!" > {pids}.partial; mv {pids}.partial {pids}; wait'
    settings = SequenceSettings(backend="interproscan", interproscan=["sh", "-c", script])
    runner = JobRunner(JobStore(tmp_path / "jobs.sqlite"), settings)
    runner.ensure("C", "interproscan", "MKV")
    runner.start()
    wait_for(pids.exists)
    started = pids.read_text().split()
    assert all(running(pid) for pid in started)
    runner.stop()
    assert not runner.thread.is_alive()
    assert not any(running(pid) for pid in started)
    # It is not a failure: the next server runs it.
    assert jobs(runner)["C"]["state"] == "queued" and jobs(runner)["C"]["error"] is None


def test_requesters_take_turns_at_ebi(tmp_path):
    ebi = Ebi(status=lambda s: httpx.Response(200, text="RUNNING"))
    runner = ebi.runner(tmp_path / "jobs.sqlite")
    for i in range(60):
        runner.ensure(f"A{i}", "interproscan", f"A{i}", "192.0.2.1")
    for i in range(3):
        runner.ensure(f"B{i}", "interproscan", f"B{i}", "192.0.2.2")
    runner.step()
    assert ebi.submitted == ["A0", "B0", "A1", "B1", "A2", "B2", *(f"A{i}" for i in range(3, 22))]
    # A later visitor gets the next place, although 38 of the first one's jobs were queued before.
    runner.ensure("C0", "interproscan", "C0", "192.0.2.3")
    ebi.status = lambda s: httpx.Response(200, text="FINISHED" if s == "A0" else "RUNNING")
    runner.step()
    assert ebi.submitted[25:] == ["C0"]
    # Addresses stay in memory, only while their jobs are queued.
    assert set(runner.requesters.values()) == {"192.0.2.1"}
    assert b"192.0.2" not in (tmp_path / "jobs.sqlite").read_bytes()


def test_a_local_batch_lets_a_later_visitor_in(tmp_path):
    order = []

    def search(sequence):
        order.append(sequence)
        if len(order) == 2:  # Asked for while the first visitor's batch runs.
            runner.ensure("B0", "interproscan", "B0", "192.0.2.2")
        return GOOD

    runner = local_runner(tmp_path / "jobs.sqlite", search)
    for i in range(5):
        runner.ensure(f"A{i}", "interproscan", f"A{i}", "192.0.2.1")
    runner.step()
    assert order == ["A0", "A1", "B0", "A2", "A3", "A4"]


def test_waiting_ignores_jobs_of_another_backend(tmp_path):
    """The CLI waits for its own jobs, not for one the lean backend left for the same sequence."""
    runner = Ebi().runner(tmp_path / "jobs.sqlite", poll_seconds=0)
    runner.store.ensure("C", "interproscan", "MKV", "lean-1")
    runner.ensure("C", "interproscan", "MKV")
    started = time.monotonic()
    runner.wait(["C"], 5)
    assert time.monotonic() - started < 4
    assert [j["version"] for j in runner.store.in_state("done")] == ["ips-1"]
