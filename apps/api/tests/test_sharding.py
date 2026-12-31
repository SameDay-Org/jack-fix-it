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


def _under(lines: list[str], key: str) -> list[str]:
    """The lines nested under the one line that reads `key`: those after it that are indented
    deeper, up to the first that is not. Blank lines and comments are left out."""
    at = [index for index, line in enumerate(lines) if line.strip() == key]
    assert len(at) == 1, f"ci.yml must have exactly one `{key}` line for the api jobs"
    depth = len(lines[at[0]]) - len(lines[at[0]].lstrip())
    nested: list[str] = []
    for line in lines[at[0] + 1 :]:
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if len(line) - len(line.lstrip()) <= depth:
            break
        nested.append(line)
    return nested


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


def test_a_job_excluded_beside_the_complete_matrix_is_refused() -> None:
    """The case found in review (#999), on ci.yml itself: the list stays complete and one
    job is excluded beside it, so GitHub does not run that job. When it is the job that
    holds the proof, the proof goes with it, and with it that job's tests."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    shards = _ci_shards(workflow)  # the control: the workflow as it is passes
    listed = re.search(r"^( +)shard: \[[0-9, ]+\]\r?\n", workflow, re.MULTILINE)
    assert listed is not None

    for shard in shards:  # whichever job holds the proof
        index, indent = shard.partition("/")[0], listed.group(1)
        exclusion = f"{indent}exclude:\n{indent}  - shard: {index}\n"
        excluded = workflow[: listed.end()] + exclusion + workflow[listed.end() :]
        with pytest.raises(AssertionError, match="nothing else"):
            _ci_shards(excluded)


# The test CI runs in every api job, outside the split (#999): ci.yml names it by this id.
MATRIX_CHECK = "tests/test_sharding.py::test_the_ci_matrix_is_every_shard_of_its_count"


def test_the_ci_matrix_is_every_shard_of_its_count() -> None:
    """ci.yml's api matrix is shards 1 to the count its env names, and nothing else, so the
    jobs GitHub runs are those shards. The proof at the end of this file says the shards
    together are the whole suite, but it is a test in one of them: a matrix that lost that
    job would lose the proof with it. So CI runs this one test in every api job, outside the
    split (#999); with it true, the job that holds the proof runs."""
    assert len(_ci_shards(CI_WORKFLOW.read_text(encoding="utf-8"))) > 1


def _ci_matrix_check_step(workflow: str) -> str:
    """The workflow step that runs MATRIX_CHECK. It must run in every job (no `if:`) and
    outside the split (PYTEST_SHARD emptied for the step): the split leaves the test to one
    job, which is the job a broken matrix may have lost."""
    command = rf"^ *run: uv run pytest .*{re.escape(MATRIX_CHECK)}\r?$"
    steps = [
        step
        for step in re.split(r"^      - ", workflow, flags=re.MULTILINE)
        if re.search(command, step, re.MULTILINE)
    ]
    assert len(steps) == 1, "ci.yml must run the matrix check in exactly one step"
    (step,) = steps
    assert not re.search(r"^ *if:", step, re.MULTILINE), "the matrix check runs in every job"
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
