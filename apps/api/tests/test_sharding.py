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


def _own_under_at(block: list[str], key: str) -> list[int]:
    """Where the lines nested under `block`'s own `key` are: the key at the depth of the
    block's first line. A key of the same name deeper in is not it (a step's `env:` is not
    the job's). `block` is what `_under` gives: no blank lines and no comments."""
    own = [
        index
        for index, line in enumerate(block)
        if line.strip() == key and _indent(line) == _indent(block[0])
    ]
    assert len(own) == 1, f"the api job must have exactly one `{key}` of its own: it has {len(own)}"
    nested: list[int] = []
    for index in range(own[0] + 1, len(block)):
        if _indent(block[index]) <= _indent(block[own[0]]):
            break
        nested.append(index)
    return nested


def _ci_shards(workflow: str) -> list[str]:
    """The PYTEST_SHARD value of each of CI's api jobs, read from the workflow's own text, so
    the proof below is about the split CI runs: the matrix's shards over the count the api
    job's env names, which must be 1 to that count, in order, none missing and none twice.

    The api job's matrix must be that one list and nothing else. With `exclude`, `include` or
    a second list beside it, the jobs GitHub runs are no longer the list: the list can stay
    complete while a job, and the tests it holds, never runs (#999).

    And the count must be what the step that runs the tests gets (#1013). It is an entry of
    the api job's own `env:`: on a step, or left behind when the `env:` line goes, it reaches
    no test. And PYTEST_SHARD is named nowhere else in the workflow, but for the one line that
    empties it for the per-job step: a line a step writes for the steps after it
    (`>> $GITHUB_ENV`) replaces the job's value, and every job would run that one share.

    This reader says what that one line reads, not where it is: `_ci_matrix_check_step` says
    it is the per-job step's own, and the test every job runs asks both."""
    api = _under(workflow.splitlines(), "api:")
    matrix = [line.strip() for line in _under(api, "matrix:")]
    listed = re.fullmatch(r"shard: \[([0-9, ]+)\]", matrix[0]) if len(matrix) == 1 else None
    assert listed is not None, (
        "the api job's matrix must be `shard: [...]` and nothing else: "
        f"the jobs GitHub runs must be that list, and it holds {matrix}"
    )
    env = _own_under_at(api, "env:")
    counts = [
        (found.group(1), index)
        for index in env
        if _indent(api[index]) == _indent(api[env[0]])
        and (
            found := re.fullmatch(
                r"PYTEST_SHARD: \$\{\{ matrix\.shard \}\}/([0-9]+)", api[index].strip()
            )
        )
    ]
    assert len(counts) == 1, (
        "the api job's own `env:` must set PYTEST_SHARD to `<matrix.shard>/<count>` once, as "
        f"an entry of its own: it does {len(counts)} times"
    )
    assert len([index for index in env if SHARD_ENV in api[index]]) == 1, (
        "the api job's own `env:` must name PYTEST_SHARD on one line, the count"
    )
    count, at = counts[0]
    assert api[at + 1 :] == [] or _indent(api[at + 1]) <= _indent(api[at]), (
        "the api job's PYTEST_SHARD must end on its own line: YAML reads a deeper line after "
        f"it as more of the value, and it is followed by {api[at + 1].strip()!r}"
    )
    named = [
        line.strip()
        for line in workflow.splitlines()
        if SHARD_ENV in line and not line.lstrip().startswith("#")
    ]
    named.remove(api[at].strip())
    assert named in ([], [f'{SHARD_ENV}: ""']), (
        "PYTEST_SHARD may be named on two lines of the workflow: the api job's count, and the "
        "one that empties it for the per-job step. A value from anywhere else replaces the "
        "count, as a line a step writes for the later steps (GITHUB_ENV) does, or looks as "
        f"if it did. It is also named in: {named}"
    )
    shards = [int(shard) for shard in listed.group(1).split(",")]
    assert shards == list(range(1, int(count) + 1))
    return [f"{shard}/{count}" for shard in shards]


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
    # More of the count on a deeper line: YAML reads `<matrix.shard>/3 0`, which is no count.
    with pytest.raises(AssertionError, match="must end on its own line"):
        _ci_shards(whole.replace("/3\n", "/3\n        0\n"))

    # The count is an entry of the api job's own `env:` (#1013). Anywhere else it does not
    # reach the step that runs the tests, and every job would run the whole suite.
    own = "    env:\n      PYTEST_SHARD: ${{ matrix.shard }}/3\n"
    entry = "PYTEST_SHARD: ${{ matrix.shard }}/3\n"
    assert own in whole
    for moved, why in (
        # On a step: that step's alone.
        (f"    steps:\n      - env:\n          {entry}        run: uv sync\n", "it has 0"),
        # The `env:` line gone: an entry of what stands above it (here, of `strategy:`).
        (f"      {entry}", "it has 0"),
        # One level down in the job's env: part of another variable's value.
        (f"    env:\n      OTHER:\n        {entry}", "it does 0 times"),
        # Under the key that follows the job's env: the env ended one line before.
        (f"    env:\n      APP_ENV: test\n    defaults:\n      {entry}", "it does 0 times"),
        # Under one of two `env:` keys of the job.
        (f"    env:\n      APP_ENV: test\n{own}", "it has 2"),
        # Twice in the job's env, and once there with a second line that names it.
        (f"{own}      {entry}", "it does 2 times"),
        (f'{own}      PYTEST_SHARD: ""\n', "on one line, the count"),
    ):
        with pytest.raises(AssertionError, match=why):
            _ci_shards(whole.replace(own, moved))

    # PYTEST_SHARD from anywhere else (#1013). The first two are lines a step writes for the
    # steps after it: GitHub's runner keeps those where it keeps the job's `env:`, so the
    # tests step would get that value, the same in every job. The rest change nothing a test
    # sees today, and are refused all the same: the count has one source.
    for elsewhere in (
        '      - run: echo "PYTEST_SHARD=1/3" >> "$GITHUB_ENV"\n',
        "      - run: |\n          echo PYTEST_SHARD=1/3 >> $GITHUB_ENV\n",
        "      - env:\n          PYTEST_SHARD: 1/3\n        run: uv sync\n",
        f"      - env:\n          {entry}        run: uv sync\n",
        '      - env:\n          PYTEST_SHARD: ""\n        run: a\n' * 2,  # emptied twice
    ):
        with pytest.raises(AssertionError, match="also named in"):
            _ci_shards(whole.replace("  js:\n", f"    steps:\n{elsewhere}  js:\n"))
    for elsewhere in (
        whole.replace("jobs:\n", "env:\n  PYTEST_SHARD: 1/3\njobs:\n"),  # the workflow's env
        whole + "    env:\n      PYTEST_SHARD: 1/3\n",  # another job's
    ):
        with pytest.raises(AssertionError, match="also named in"):
            _ci_shards(elsewhere)
    # The controls: a comment that names it, and the one line that empties it for a step.
    for harmless in (
        "    # PYTEST_SHARD is set above.\n",
        '    steps:\n      - env:\n          PYTEST_SHARD: ""\n        run: a\n',
    ):
        assert _ci_shards(whole.replace("  js:\n", f"{harmless}  js:\n")) == ["1/3", "2/3", "3/3"]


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
    top = r"^jobs:[ \t]*(?:#.*)?\r?\n"  # the line, whatever comment or spaces end it
    crowded, placed = re.subn(top, earlier, workflow, count=1, flags=re.MULTILINE)
    assert placed == 1
    assert _ci_shards(crowded) == shards  # the control: the other job's list does not count
    with pytest.raises(AssertionError, match="nothing else"):
        _ci_shards(_with_job_excluded(crowded, "1"))


# What the api job's last step runs: the whole suite, of which PYTEST_SHARD keeps one share.
TESTS_COMMAND = "run: uv run pytest"


def _api_steps(workflow: str) -> list[list[str]]:
    """The api job's steps, each as ALL of its lines, with the indentation counted from the
    step's own keys: a key of the step starts at column 0 (the dash of the first one is left
    out), and a line nested or continued under a key keeps the spaces it has beyond that.

    Every line counts. YAML reads a deeper line after `run: uv run pytest` as more of the same
    command (`uv run pytest -k ...`), so a reader that kept the step's keys alone could not
    tell where a command ends (#1001, found in review)."""
    api = _under(workflow.splitlines(), "api:")
    listed = _under(api, "steps:")
    assert listed, "the api job's steps must be a list nested under its `steps:`"
    dash = _indent(listed[0])
    steps: list[list[str]] = []
    for line in listed:
        starts = _indent(line) == dash
        assert line[dash:].startswith("- ") if starts else _indent(line) >= dash + 2, (
            f"a line of the api job's steps is neither a step nor inside one: {line.strip()!r}"
        )
        if starts:
            steps.append([])
        steps[-1].append(line[dash + 2 :].rstrip())
    return steps


def _ci_tests_step(workflow: str) -> list[str]:
    """The api job's step that runs the tests, as its own lines: the one step whose command
    is the plain `uv run pytest`, which may hold a name and nothing else, on any line.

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
    plain = [step for step in _api_steps(workflow) if TESTS_COMMAND in step]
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
        "{after}"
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
        after: str = "",
    ) -> list[str]:
        made = job.format(
            command=command, beside=beside, env=env, before=before, top=top, own=own, after=after
        )
        return _ci_tests_step(made)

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
    # More of the command on a deeper line, one space deeper being enough: YAML reads
    # `uv run pytest -k ...`, and the line that names the command still reads plain. The same
    # under the name.
    for after in (
        "          -k 'not test_sharding'\n",
        "          tests/test_sharding.py\n",
        "          --collect-only\n",
        "          || true\n",
        "         -x\n",
    ):
        with pytest.raises(AssertionError, match="a name and the command only"):
            read(after=after)
    with pytest.raises(AssertionError, match="a name and the command only"):
        read(beside="          and more\n")
    with pytest.raises(AssertionError, match="neither a step nor inside one"):
        read(after="       -x\n")
    assert read(after="          # A comment is not more of the command.\n")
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


def _with_tests_step_changed(
    workflow: str, beside: str = "", command: str = "", more: str = ""
) -> str:
    """`workflow` with one more key on the api job's tests step, another command in it, or
    `more` of its command on a deeper line.

    The step's command is found as `_api_steps` reads it: a key of a step, on the line of the
    step's dash or under it. The same text deeper in (an input of an action, say) is not it."""
    lines, bare, api = _api_lines(workflow)
    listed = [api[index] for index in _under_at([bare[index] for index in api], "steps:")]
    key = _indent(bare[listed[0]]) + 2
    (at,) = [index for index in listed if bare[index][key:].rstrip() == TESTS_COMMAND]
    run = f"{bare[at][:key]}run: {command}\n" if command else lines[at]
    continued = f"{' ' * key}  {more}\n" if more else ""
    added = f"{' ' * key}{beside}\n" if beside else ""
    return "".join(lines[:at]) + run + continued + added + "".join(lines[at + 1 :])


def _with_earlier_step(workflow: str, script: str) -> str:
    """`workflow` with one more step at the start of the api job, which runs `script`: a step
    before the one that runs the tests."""
    lines, bare, api = _api_lines(workflow)
    first = api[_under_at([bare[index] for index in api], "steps:")[0]]
    step = f"{' ' * _indent(bare[first])}- run: {script}\n"
    return "".join(lines[:first]) + step + "".join(lines[first:])


def _without_job_env_line(workflow: str) -> str:
    """`workflow` without the `env:` line of the api job itself: what was under it, the count
    among it, is then read as entries of the key above."""
    lines, bare, api = _api_lines(workflow)
    (env,) = [
        index
        for index in api
        if bare[index].strip() == "env:" and _indent(bare[index]) == _indent(bare[api[0]])
    ]
    return "".join(lines[:env] + lines[env + 1 :])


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
    # The case found in review: the command's own line unchanged, more of it one line below.
    for more in ("-k 'not test_sharding'", "tests/test_sharding.py", "--collect-only", "|| true"):
        with pytest.raises(AssertionError, match="a name and the command only"):
            _ci_tests_step(_with_tests_step_changed(workflow, more=more))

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
    else (#1001), and the share it gets is the job's own, set in the job's `env:` and by no
    other line of the workflow (#1013). It is checked here, not in a test of its own, because
    a test in the split can sit in the very job whose tests are skipped.

    The one other line that names PYTEST_SHARD empties it for this check's own step, and it
    must be that step's (#1013, found in review). The same two lines under another step read
    the same to `_ci_shards`, and leave this check inside the split: so the step is read
    here too, whole."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert len(_ci_shards(workflow)) > 1
    assert _ci_tests_step(workflow)
    assert _ci_matrix_check_step(workflow)


def test_the_per_job_check_refuses_a_job_left_out_and_a_tests_step_that_may_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The test CI runs in every job is the one that must say no: the readers above are its
    parts, and a part it stopped asking would be tested here and enforced nowhere. So it runs
    against ci.yml with a job excluded, with the tests step under a condition, with more of
    its command on a deeper line (which leaves this file's own tests out of every job), with
    an earlier step that writes PYTEST_SHARD for the steps after it (every job would run one
    share), and with the job's `env:` line gone (the count would reach no step).

    And, on a small workflow made here, with the two lines that empty PYTEST_SHARD for the
    per-job step put anywhere else, as they are (#1013, found in review): the variable is
    still named on two lines, and that step is back inside the split. That workflow is not
    ci.yml's own text on purpose (found in review too): cut out of ci.yml by its lines, these
    cases failed on a comment or a blank line there that changes nothing. What names nothing
    may be anywhere: a comment, a blank line, another step's `env:`, one more step, and the
    per-job step itself at another place."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    changed = tmp_path / "ci.yml"
    monkeypatch.setattr(sys.modules[__name__], "CI_WORKFLOW", changed)

    for broken, why in (
        (_with_job_excluded(workflow, "1"), "nothing else"),
        (_with_tests_step_changed(workflow, beside="if: matrix.shard != 1"), "the command only"),
        (_with_tests_step_changed(workflow, more="-k 'not test_sharding'"), "the command only"),
        (_with_earlier_step(workflow, 'echo "PYTEST_SHARD=1/4" >> "$GITHUB_ENV"'), "also named in"),
        (_without_job_env_line(workflow), "`env:` of its own: it has 0"),
    ):
        changed.write_bytes(broken.encode("utf-8"))
        with pytest.raises(AssertionError, match=why):
            test_the_ci_matrix_is_every_shard_of_its_count()
    changed.write_bytes(workflow.encode("utf-8"))
    test_the_ci_matrix_is_every_shard_of_its_count()  # the control: ci.yml as it is passes

    def made(steps: str, top: str = "", other: str = "") -> str:
        """A workflow of the shape the check reads: `steps` before the api job's tests step,
        `top` before the jobs, `other` in a second job."""
        return (
            f"{top}jobs:\n"
            "  api:\n"
            "    strategy:\n"
            "      matrix:\n"
            "        shard: [1, 2]\n"
            "    env:\n"
            "      PYTEST_SHARD: ${{ matrix.shard }}/2\n"
            f"    steps:\n{steps}"
            f"      - name: Tests\n        {TESTS_COMMAND}\n"
            f"  js:\n{other}"
            "    steps:\n"
            "      - run: pnpm test\n"
        )

    sync = "      - run: uv sync\n"
    lint = "      - if: matrix.shard == 1\n        run: uv run ruff check .\n"
    name = "      - name: Shard matrix matches the shard count\n"
    entry = f'{SHARD_ENV}: ""\n'
    emptying = f"        env:\n          {entry}"
    command = f"        {MATRIX_COMMAND}\n"
    bare = name + command  # the per-job step without the lines that empty the variable
    for steps, top, other in (
        (sync + bare + lint, "", ""),  # gone
        (sync + emptying + bare + lint, "", ""),  # on the step before
        (sync + bare + lint + emptying, "", ""),  # on a step after, one with a condition
        (sync + "      - run: echo none\n" + emptying + bare + lint, "", ""),  # on a new step
        (sync + bare + lint, f"env:\n  {entry}", ""),  # in the workflow's env
        (sync + bare + lint, "", f"    env:\n      {entry}"),  # in another job
    ):
        changed.write_bytes(made(steps, top, other).encode("utf-8"))
        with pytest.raises(AssertionError, match="runs outside the split"):
            test_the_ci_matrix_is_every_shard_of_its_count()
    check = name + emptying + command
    # The same step with a comment on it, one inside its `env:` and a blank line after the entry.
    noted = (
        f"{name}        # Outside the split.\n        env:\n"
        f"          # Emptied for this step.\n          {entry}\n{command}"
    )
    for steps, top in (
        (sync + check + lint, ""),  # the control: the workflow made here passes
        (sync + "        env:\n          OTHER: x\n" + check + lint, ""),  # another step's env
        (sync + "      - run: echo none\n" + check + lint, ""),  # one more step
        (check + sync + lint, ""),  # the per-job step first
        (sync + lint + check, ""),  # and last before the tests
        # Comments and a blank line: on the step before, on and in the per-job step, and one
        # that quotes the entry.
        ("      - run: uv sync  # install\n" + noted + lint, f"# The check has {entry}"),
    ):
        changed.write_bytes(made(steps, top).encode("utf-8"))
        test_the_ci_matrix_is_every_shard_of_its_count()


# The per-job step's command, whole: nothing before the test's id but `-q`, nothing after it.
MATRIX_COMMAND = f"run: uv run pytest -q {MATRIX_CHECK}"


def _ci_matrix_check_step(workflow: str) -> list[str]:
    """The api job's step that runs MATRIX_CHECK, as its own lines. It must run in every job
    (no `if:`) and outside the split (PYTEST_SHARD emptied for the step): the split leaves the
    test to one job, which is the job a broken matrix may have lost. And its failure must fail
    the job (no `continue-on-error:`), or the check says no and nothing stops.

    The step is a name, that env and that command, and nothing else on any line: a key in
    quotes (`"if":`), a key this reader does not know, or more of the command on a deeper line
    (`|| true`) is refused, not read past (#1001, found in review).

    The test every job runs asks this reader too (#1013, found in review): the line that
    empties PYTEST_SHARD is then this step's own, not any line of the workflow that reads
    the same. The test inside the split still asks it: a check has no say from a step that
    is gone or whose failure is forgiven."""
    steps = [step for step in _api_steps(workflow) if any(MATRIX_CHECK in line for line in step)]
    assert len(steps) == 1, "ci.yml must run the matrix check in exactly one step"
    (step,) = steps
    keys = [line.partition(":")[0].strip("\"'") for line in step if not line.startswith(" ")]
    assert "if" not in keys, "the matrix check runs in every job"
    assert "continue-on-error" not in keys, "a matrix check that fails must fail its job"
    body = [line for line in step if not line.startswith("name: ")]
    assert '  PYTEST_SHARD: ""' in body, "the matrix check runs outside the split"
    assert body == ["env:", '  PYTEST_SHARD: ""', MATRIX_COMMAND], (
        "the matrix check step may hold a name, the env that empties PYTEST_SHARD and its "
        f"command only: it holds {body}"
    )
    return step


def test_ci_runs_the_matrix_check_in_every_api_job_outside_the_split() -> None:
    assert _ci_matrix_check_step(CI_WORKFLOW.read_text(encoding="utf-8"))

    steps = (
        "jobs:\n"
        "  api:\n"
        "    steps:\n"
        "      - run: uv sync\n"
        "      # A comment that names {check} is not a step.\n"
        "      - {condition}name: Shard matrix matches the shard count\n"
        "        env:\n"
        "          {env}\n"
        "        run: uv run pytest {command}\n"
        "{after}"
        "      - if: matrix.shard == 1\n"
        "        run: uv run ruff check .\n"
    )
    unset, only_first = 'PYTEST_SHARD: ""', "if: matrix.shard == 1\n        "
    quiet = f"-q {MATRIX_CHECK}"

    def read(
        condition: str = "", env: str = unset, command: str = quiet, after: str = ""
    ) -> list[str]:
        made = steps.format(
            check=MATRIX_CHECK, condition=condition, env=env, command=command, after=after
        )
        return _ci_matrix_check_step(made)

    assert read()[0].startswith("name: Shard matrix")
    # The step gone, limited to some jobs, or left inside the split: each ends the guard.
    with pytest.raises(AssertionError, match="exactly one step"):
        read(command="-q tests/test_sharding.py")
    with pytest.raises(AssertionError, match="every job"):
        read(condition=only_first)
    with pytest.raises(AssertionError, match="must fail its job"):
        read(condition="continue-on-error: true\n        ")
    # The same two keys in quotes are the same keys.
    with pytest.raises(AssertionError, match="every job"):
        read(condition='"if": matrix.shard != 4\n        ')
    with pytest.raises(AssertionError, match="must fail its job"):
        read(condition="'continue-on-error': true\n        ")
    # Anything else on the step: more of the command on a deeper line (YAML reads it as the
    # same command), another command, a key this reader does not know, a second variable.
    for changed in (
        {"after": "          || true\n"},
        {"after": "          --collect-only\n"},
        {"command": f"-q {MATRIX_CHECK} || true"},
        {"command": f"--co {MATRIX_CHECK}"},
        {"condition": "shell: bash\n        "},
        {"env": f"{unset}\n          OTHER: x"},
    ):
        with pytest.raises(AssertionError, match="its command only"):
            read(**changed)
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
