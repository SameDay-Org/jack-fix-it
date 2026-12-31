"""The split of the API tests between CI jobs (#613, tests/sharding.py): every test runs in
exactly one job, and the jobs of one commit split alike."""

import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from tests.sharding import SHARD_ENV, parse_shard, split, weight

API_DIR = Path(__file__).resolve().parents[1]
CI_WORKFLOW = API_DIR.parents[1] / ".github" / "workflows" / "ci.yml"


def test_parse_shard() -> None:
    assert parse_shard("1/2") == (1, 2)
    assert parse_shard(" 2/2 ") == (2, 2)
    for bad in ("", "2", "0/2", "3/2", "a/2", "1/0", "1-2"):
        with pytest.raises(ValueError, match="not <index>/<count>"):
            parse_shard(bad)


def test_split_puts_every_file_in_one_share_and_balances() -> None:
    weights = {f"tests/test_{index:03}.py": (index * 37) % 400 + 1 for index in range(60)}

    shares = split(weights, 3)

    assert set(shares) == set(weights)
    assert set(shares.values()) == {1, 2, 3}
    loads = [sum(w for name, w in weights.items() if shares[name] == s) for s in (1, 2, 3)]
    # Greedy, heaviest first: no share is over its fair part by more than the heaviest file.
    assert max(loads) - min(loads) <= max(weights.values())
    # The same files, in any order, split alike.
    assert split(dict(reversed(list(weights.items()))), 3) == shares


def test_weight_counts_lines_whatever_the_line_ending(tmp_path: Path) -> None:
    unix, windows = tmp_path / "unix.py", tmp_path / "windows.py"
    unix.write_bytes(b"a = 1\nb = 2\n")
    windows.write_bytes(b"a = 1\r\nb = 2\r\n")

    assert weight(unix) == weight(windows) == 3


def _collected(shard: str | None) -> Counter[str]:
    """The tests one run collects, counted by test function: some parameters carry a fresh
    random id at each collection, so ids are compared without them."""
    env = {key: value for key, value in os.environ.items() if key != SHARD_ENV}
    if shard is not None:
        env[SHARD_ENV] = shard
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=API_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
    return Counter(line.partition("[")[0] for line in run.stdout.splitlines() if "::" in line)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _under_at(lines: list[str], key: str) -> list[int]:
    """Where the lines nested under the one line that reads `key` are: those after it that
    are indented deeper, up to the first that is not. Blank lines and comments are left out."""
    at = [index for index, line in enumerate(lines) if line.strip() == key]
    assert len(at) == 1, f"ci.yml must have exactly one `{key}` line for the api jobs"
    nested: list[int] = []
    for index in range(at[0] + 1, len(lines)):
        text = lines[index].strip()
        if not text or text.startswith("#"):
            continue
        if _indent(lines[index]) <= _indent(lines[at[0]]):
            break
        nested.append(index)
    return nested


def _under(lines: list[str], key: str) -> list[str]:
    """The lines nested under the one line that reads `key` (see `_under_at`)."""
    return [lines[index] for index in _under_at(lines, key)]


def _ci_shards(workflow: str) -> list[str]:
    """The PYTEST_SHARD value of each of CI's api jobs, read from the workflow's own text, so
    the proof below is about the split CI runs: the matrix's shards over the count the api
    job's env names, which must be 1 to that count, in order, none missing and none twice.

    The api job's matrix must be that one list and nothing else. With `exclude`, `include` or
    a second list beside it, the jobs GitHub runs are no longer the list: the list can stay
    complete while a job, and the tests it holds, never runs (#999)."""
    api = _under(workflow.splitlines(), "api:")
    matrix = [line.strip() for line in _under(api, "matrix:")]
    listed = re.fullmatch(r"shard: \[([0-9, ]+)\]", matrix[0]) if len(matrix) == 1 else None
    assert listed is not None, (
        "the api job's matrix must be `shard: [...]` and nothing else: "
        f"the jobs GitHub runs must be that list, and it holds {matrix}"
    )
    counts = [
        found.group(1)
        for line in api
        if (
            found := re.fullmatch(r"PYTEST_SHARD: \$\{\{ matrix\.shard \}\}/([0-9]+)", line.strip())
        )
    ]
    assert len(counts) == 1, (
        "the api job must set PYTEST_SHARD to `<matrix.shard>/<count>` once; "
        f"it does {len(counts)} times"
    )
    shards = [int(shard) for shard in listed.group(1).split(",")]
    assert shards == list(range(1, int(counts[0]) + 1))
    return [f"{shard}/{counts[0]}" for shard in shards]


def test_ci_shards_are_the_matrix_over_the_count_and_a_mismatch_is_refused() -> None:
    # Not part of the api matrix: a comment in it, the keys beside `matrix:`, and another
    # job's matrix.
    job = (
        "jobs:\n"
        "  api:\n"
        "    strategy:\n"
        "      fail-fast: false\n"
        "      matrix:\n"
        "        # One job per shard.\n"
        "        shard: [{shards}]\n"
        "{beside}"
        "      max-parallel: 4\n"
        "    env:\n"
        "      PYTEST_SHARD: {env}\n"
        "  js:\n"
        "    strategy:\n"
        "      matrix:\n"
        "        node: [22, 24]\n"
        "        exclude:\n"
        "          - node: 24\n"
    )
    over = "${{{{ matrix.shard }}}}/{count}"

    def read(shards: str, count: int, beside: str = "") -> list[str]:
        env = over.format(count=count)
        return _ci_shards(job.format(shards=shards, beside=beside, env=env))

    assert read("1, 2, 3", 3) == ["1/3", "2/3", "3/3"]
    # A job missing, one too many, one twice, out of order: each would leave tests unrun or
    # run them twice.
    for shards, count in (("1, 2", 3), ("1, 2, 3, 4", 3), ("1, 1, 2", 3), ("2, 1, 3", 3)):
        with pytest.raises(AssertionError):
            read(shards, count)
    # The list complete, but something beside it changes the jobs GitHub runs: a job
    # excluded (in both spellings), a job included, a second list.
    for beside in (
        "        exclude:\n          - shard: 1\n",
        "        exclude: [{shard: 1}]\n",
        "        include:\n          - shard: 9\n",
        "        os: [ubuntu-latest, windows-latest]\n",
    ):
        with pytest.raises(AssertionError, match="nothing else"):
            read("1, 2, 3", 3, beside)
    # The same on one line, or the list not a plain one: not a shape this reader vouches for.
    inline = "      matrix: {shard: [1, 2, 3], exclude: [{shard: 1}]}\n"
    block = "      matrix:\n        # One job per shard.\n        shard: [1, 2, 3]\n"
    whole = job.format(shards="1, 2, 3", beside="", env=over.format(count=3))
    assert block in whole
    with pytest.raises(AssertionError, match="exactly one `matrix:` line"):
        _ci_shards(whole.replace(block, inline))
    with pytest.raises(AssertionError, match="nothing else"):
        read("${{ fromJSON(vars.SHARDS) }}", 3)
    with pytest.raises(AssertionError, match="exactly one `api:` line"):
        _ci_shards("jobs: {}\n")
    with pytest.raises(AssertionError, match="PYTEST_SHARD"):
        _ci_shards(job.format(shards="1, 2", beside="", env="1/2"))
    # A second count in the api job (a step's own, say) is not one count.
    step = "    steps:\n      - env:\n          PYTEST_SHARD: ${{ matrix.shard }}/2\n"
    with pytest.raises(AssertionError, match="it does 2 times"):
        read("1, 2, 3", 3, step)


def _api_lines(workflow: str) -> tuple[list[str], list[str], list[int]]:
    """The workflow's lines as written, the same without their line ends, and where the api
    job's lines are among them: what a test needs to change one line of that job."""
    lines = workflow.splitlines(keepends=True)
    bare = [line.rstrip("\r\n") for line in lines]
    return lines, bare, _under_at(bare, "api:")


def _with_job_excluded(workflow: str, shard: str) -> str:
    """`workflow` with `shard` excluded beside the api job's own list: the edit GitHub reads
    as "do not run that job". It looks where `_ci_shards` looks, so another job's `shard`
    list, wherever it is, is left alone (#1001)."""
    lines, bare, api = _api_lines(workflow)
    (listed,) = _under_at([bare[index] for index in api], "matrix:")
    at = api[listed]
    indent = " " * _indent(bare[at])
    exclusion = f"{indent}exclude:\n{indent}  - shard: {shard}\n"
    return "".join(lines[: at + 1]) + exclusion + "".join(lines[at + 1 :])


def test_a_job_excluded_beside_the_complete_matrix_is_refused() -> None:
    """The case found in review (#999), on ci.yml itself: the list stays complete and one
    job is excluded beside it, so GitHub does not run that job. When it is the job that
    holds the proof, the proof goes with it, and with it that job's tests."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    shards = _ci_shards(workflow)  # the control: the workflow as it is passes

    for shard in shards:  # whichever job holds the proof
        with pytest.raises(AssertionError, match="nothing else"):
            _ci_shards(_with_job_excluded(workflow, shard.partition("/")[0]))

    # Another job with a `shard` list of its own, before the api job (#1001): the exclusion
    # still goes to the api job's list. Put in the other job's, it would leave the api matrix
    # whole and nothing would be refused.
    earlier = "jobs:\n  lint:\n    strategy:\n      matrix:\n        shard: [1, 2]\n"
    crowded, placed = re.subn(r"^jobs:\r?\n", earlier, workflow, count=1, flags=re.MULTILINE)
    assert placed == 1
    assert _ci_shards(crowded) == shards  # the control: the other job's list does not count
    with pytest.raises(AssertionError, match="nothing else"):
        _ci_shards(_with_job_excluded(crowded, "1"))


# What the api job's last step runs: the whole suite, of which PYTEST_SHARD keeps one share.
TESTS_COMMAND = "run: uv run pytest"


def _ci_tests_step(workflow: str) -> list[str]:
    """The api job's step that runs the tests, as its own lines: the one step whose command
    is the plain `uv run pytest`, which may hold a name and nothing else.

    An `if:` on that step, an `env:` (a fixed PYTEST_SHARD, say), a `continue-on-error:` or
    another command (a path, `-k`, `|| true`) skips or forgives tests inside a job that still
    runs and stays green, and so does PYTEST_ADDOPTS wherever the workflow sets it (#1001).
    The matrix check cannot see that: it is about which jobs run.

    A `continue-on-error:` of the job itself is refused too: every test would run, and a
    failing job would leave the run green, which is what a deploy waits for."""
    api = _under(workflow.splitlines(), "api:")
    own = [line.strip().partition(":")[0] for line in api if _indent(line) == _indent(api[0])]
    assert not any("continue-on-error" in key for key in own), (
        "the api job must not set `continue-on-error:`: a failing job would leave the run green"
    )
    listed = _under(api, "steps:")
    steps: list[list[str]] = []
    for line in listed:
        if _indent(line) == _indent(listed[0]) and line.lstrip().startswith("- "):
            steps.append([line.strip()[2:].strip()])
        elif steps and _indent(line) == _indent(listed[0]) + 2:
            steps[-1].append(line.strip())
    plain = [step for step in steps if TESTS_COMMAND in step]
    assert len(plain) == 1, (
        "the api job must run the tests in exactly one step whose command is the plain "
        f"`uv run pytest`; it has {len(plain)}"
    )
    beside = [line for line in plain[0] if line != TESTS_COMMAND and not line.startswith("name: ")]
    assert not beside, (
        f"the step that runs the tests may hold a name and the command only: it also holds {beside}"
    )
    written = [line for line in workflow.splitlines() if not line.lstrip().startswith("#")]
    assert not any("PYTEST_ADDOPTS" in line for line in written), (
        "ci.yml must not set PYTEST_ADDOPTS anywhere: it changes what the tests command runs"
    )
    return plain[0]


def test_the_ci_tests_step_is_the_plain_command_and_nothing_else() -> None:
    # Not the api job's tests step: a comment, the steps before it, and another job's pytest.
    job = (
        "{top}"
        "jobs:\n"
        "  api:\n"
        "{own}"
        "    env:\n"
        "      APP_ENV: test\n"
        "{env}"
        "    steps:\n"
        "      - run: uv sync\n"
        "      - if: matrix.shard == 1\n"
        "        run: uv run ruff check .\n"
        "{before}"
        "      # The tests.\n"
        "      - name: Tests (quarter ${{{{ matrix.shard }}}} of 4)\n"
        "{beside}"
        "        run: {command}\n"
        "  js:\n"
        "    steps:\n"
        "      - if: github.ref == 'refs/heads/develop'\n"
        "        run: uv run pytest -k other\n"
    )

    def read(
        command: str = "uv run pytest",
        beside: str = "",
        env: str = "",
        before: str = "",
        top: str = "",
        own: str = "",
    ) -> list[str]:
        return _ci_tests_step(
            job.format(command=command, beside=beside, env=env, before=before, top=top, own=own)
        )

    assert read() == ["name: Tests (quarter ${{ matrix.shard }} of 4)", "run: uv run pytest"]
    # One more key on the step: it runs in some jobs only, on another share, or its failure
    # no longer fails the job.
    for beside in (
        "        if: matrix.shard != 1\n",
        "        if: github.event_name == 'push'\n",
        "        env:\n          PYTEST_SHARD: 1/4\n",
        "        continue-on-error: true\n",
        "        working-directory: tests/unit\n",
    ):
        with pytest.raises(AssertionError, match="a name and the command only"):
            read(beside=beside)
    # Another command: part of the suite, or a failure forgiven.
    for command in (
        "uv run pytest -k fast",
        "uv run pytest tests/test_sharding.py",
        "uv run pytest || true",
        "|\n          uv run pytest",
    ):
        with pytest.raises(AssertionError, match="exactly one step"):
            read(command=command)
    # The plain command twice, and the same command changed from the job's env.
    with pytest.raises(AssertionError, match="it has 2"):
        read(before="      - run: uv run pytest\n")
    for options in (
        {"env": "      PYTEST_ADDOPTS: -k fast\n"},
        {"top": "env:\n  PYTEST_ADDOPTS: -k fast\n"},  # for every job of the workflow
        {"before": "      - run: echo PYTEST_ADDOPTS=-x >> $GITHUB_ENV\n"},  # for later steps
    ):
        with pytest.raises(AssertionError, match="PYTEST_ADDOPTS"):
            read(**options)
    assert read(top="# PYTEST_ADDOPTS is set nowhere in this workflow.\n")  # a comment sets nothing
    # The job forgives its own failure, for every shard or for one: the run stays green.
    for own in (
        "    continue-on-error: true\n",
        "    continue-on-error: ${{ matrix.shard == 3 }}\n",
        '    "continue-on-error": true\n',
    ):
        with pytest.raises(AssertionError, match="a failing job would leave the run green"):
            read(own=own)
    # The control: the same key on another step is that step's business (a cache that may miss).
    assert read(before="      - run: restore the cache\n        continue-on-error: true\n")
    with pytest.raises(AssertionError, match="exactly one `steps:` line"):
        _ci_tests_step("jobs:\n  api:\n    env:\n      APP_ENV: test\n")


def _with_tests_step_changed(workflow: str, beside: str = "", command: str = "") -> str:
    """`workflow` with one more key on the api job's tests step, or another command in it."""
    lines, bare, api = _api_lines(workflow)
    (at,) = [index for index in api if bare[index].strip() == TESTS_COMMAND]
    indent = " " * _indent(bare[at])
    added = f"{indent}{beside}\n" if beside else ""
    run = f"{indent}run: {command}\n" if command else lines[at]
    return "".join(lines[:at]) + added + run + "".join(lines[at + 1 :])


def test_a_condition_or_another_command_on_the_tests_step_is_refused() -> None:
    """On ci.yml itself (#1001): every job still runs and is green, and one of them, or each
    of them, runs no tests or not all. When that job holds the proof, the proof goes too."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert _ci_tests_step(workflow)  # the control: the workflow as it is passes
    shards = range(1, len(_ci_shards(workflow)) + 1)

    for beside in (
        *(f"if: matrix.shard != {shard}" for shard in shards),  # whichever holds the proof
        "if: matrix.shard == 1",
        "continue-on-error: true",
    ):
        with pytest.raises(AssertionError, match="a name and the command only"):
            _ci_tests_step(_with_tests_step_changed(workflow, beside=beside))
    for command in ("uv run pytest -k fast", "uv run pytest || true"):
        with pytest.raises(AssertionError, match="exactly one step"):
            _ci_tests_step(_with_tests_step_changed(workflow, command=command))

    # Every test runs, and the job that fails does not fail the run: the key on the job itself.
    lines, bare, api = _api_lines(workflow)
    for forgiven in ("true", "${{ matrix.shard == 2 }}"):
        key = f"{' ' * _indent(bare[api[0]])}continue-on-error: {forgiven}\n"
        with pytest.raises(AssertionError, match="a failing job would leave the run green"):
            _ci_tests_step("".join(lines[: api[0]]) + key + "".join(lines[api[0] :]))


# The test CI runs in every api job, outside the split (#999): ci.yml names it by this id.
MATRIX_CHECK = "tests/test_sharding.py::test_the_ci_matrix_is_every_shard_of_its_count"


def test_the_ci_matrix_is_every_shard_of_its_count() -> None:
    """ci.yml's api matrix is shards 1 to the count its env names, and nothing else, so the
    jobs GitHub runs are those shards. The proof at the end of this file says the shards
    together are the whole suite, but it is a test in one of them: a matrix that lost that
    job would lose the proof with it. So CI runs this one test in every api job, outside the
    split (#999); with it true, the job that holds the proof runs.

    And each job runs its share: the step that runs the tests is the plain command and nothing
    else (#1001). It is checked here, not in a test of its own, because a test in the split
    can sit in the very job whose tests are skipped."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert len(_ci_shards(workflow)) > 1
    assert _ci_tests_step(workflow)


def test_the_per_job_check_refuses_a_job_left_out_and_a_tests_step_that_may_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The test CI runs in every job is the one that must say no: the readers above are its
    parts, and a part it stopped asking would be tested here and enforced nowhere. So it runs
    against ci.yml with a job excluded, then with the tests step under a condition."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    changed = tmp_path / "ci.yml"
    monkeypatch.setattr(sys.modules[__name__], "CI_WORKFLOW", changed)

    for broken, why in (
        (_with_job_excluded(workflow, "1"), "nothing else"),
        (_with_tests_step_changed(workflow, beside="if: matrix.shard != 1"), "the command only"),
    ):
        changed.write_bytes(broken.encode("utf-8"))
        with pytest.raises(AssertionError, match=why):
            test_the_ci_matrix_is_every_shard_of_its_count()
    changed.write_bytes(workflow.encode("utf-8"))
    test_the_ci_matrix_is_every_shard_of_its_count()  # the control: ci.yml as it is passes


def _ci_matrix_check_step(workflow: str) -> str:
    """The workflow step that runs MATRIX_CHECK. It must run in every job (no `if:`) and
    outside the split (PYTEST_SHARD emptied for the step): the split leaves the test to one
    job, which is the job a broken matrix may have lost. And its failure must fail the job
    (no `continue-on-error:`), or the check says no and nothing stops."""
    command = rf"^ *run: uv run pytest .*{re.escape(MATRIX_CHECK)}\r?$"
    steps = [
        step
        for step in re.split(r"^      - ", workflow, flags=re.MULTILINE)
        if re.search(command, step, re.MULTILINE)
    ]
    assert len(steps) == 1, "ci.yml must run the matrix check in exactly one step"
    (step,) = steps
    assert not re.search(r"^ *if:", step, re.MULTILINE), "the matrix check runs in every job"
    assert not re.search(r"^ *[\"']?continue-on-error", step, re.MULTILINE), (
        "a matrix check that fails must fail its job"
    )
    assert re.search(r'^ *PYTEST_SHARD: ""\r?$', step, re.MULTILINE), (
        "the matrix check runs outside the split"
    )
    return step


def test_ci_runs_the_matrix_check_in_every_api_job_outside_the_split() -> None:
    assert _ci_matrix_check_step(CI_WORKFLOW.read_text(encoding="utf-8"))

    steps = (
        "    steps:\n"
        "      - run: uv sync\n"
        "      # A comment that names {check} is not a step.\n"
        "      - {condition}name: Shard matrix matches the shard count\n"
        "        env:\n"
        "          {env}\n"
        "        run: uv run pytest -q {command}\n"
        "      - if: matrix.shard == 1\n"
        "        run: uv run ruff check .\n"
    )
    unset, only_first = 'PYTEST_SHARD: ""', "if: matrix.shard == 1\n        "

    def read(condition: str = "", env: str = unset, command: str = MATRIX_CHECK) -> str:
        return _ci_matrix_check_step(
            steps.format(check=MATRIX_CHECK, condition=condition, env=env, command=command)
        )

    assert read().startswith("name: Shard matrix")
    # The step gone, limited to some jobs, or left inside the split: each ends the guard.
    with pytest.raises(AssertionError, match="exactly one step"):
        read(command="tests/test_sharding.py")
    with pytest.raises(AssertionError, match="every job"):
        read(condition=only_first)
    with pytest.raises(AssertionError, match="must fail its job"):
        read(condition="continue-on-error: true\n        ")
    for inside in ("OTHER: x", "PYTEST_SHARD: 1/4", "PYTEST_SHARD: ${{ matrix.shard }}/4"):
        with pytest.raises(AssertionError, match="outside the split"):
            read(env=inside)


def test_the_ci_shards_run_every_test_once() -> None:
    """CI's api jobs (PYTEST_SHARD 1/N to N/N, as ci.yml names them) together collect exactly
    what one run collects, with nothing in two of them."""
    everything = _collected(None)
    shares = [_collected(shard) for shard in _ci_shards(CI_WORKFLOW.read_text(encoding="utf-8"))]

    assert len(shares) > 1
    together: Counter[str] = Counter()
    for share in shares:
        assert share  # no job runs nothing
        assert set(share).isdisjoint(together)  # a test function runs in one job only
        together += share
    assert together == everything
