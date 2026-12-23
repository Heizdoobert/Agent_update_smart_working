"""The board's words for a shell command are read as fact by a person: they must be true and must not carry a secret."""

from __future__ import annotations

import time

import pytest

from agent_system.observe import _wrole


@pytest.mark.parametrize(
    ("command", "want"),
    [
        # wrappers
        ("sudo -u bob rm -rf /srv/x", "running sudo"),
        ("/usr/bin/sudo -n rm x", "running sudo"),
        ("timeout -s KILL 5 rm x", "running timeout"),
        ("timeout $T rm x", "running timeout"),
        ("env -i sh x.sh", "running env"),
        ("env | sort", "running env and more"),
        ("timeout 100 rm x", "running rm x"),
        ("timeout 1.5m sudo rm x", "running rm x"),
        ("nohup ./serve.sh &", "running serve.sh"),
        ("env A=1 B=2 rm x", "running rm x"),
        # first argument
        ("rm 1.txt keep", "running rm 1.txt"),
        ("rm -rf x", "running rm"),
        ("git -C /repo push --force", "running git"),
        ("rm 'a b' keep", "running rm"),
        ("rm a' b' keep", "running rm"),
        (r"rm a\ b keep", "running rm"),
        ("rm $(cat list) keep", "running rm"),
        ("make >log all", "running make"),
        ("make 2>&1", "running make"),
        (">log 2>&1 make all", "running make all"),
        ("cat " + "a/" * 30, "running cat " + "a/" * 20 + "…"),
        (r"C:\tools\x.exe go", "running x.exe go"),
        # what follows
        ("echo ok; rm -rf b", "running echo ok and more"),
        ("git log | head", "running git log and more"),
        ("git log |& head", "running git log and more"),
        ("make a && make b", "running make a and more"),
        ("make a || true", "running make a and more"),
        ("make a & make b", "running make a and more"),
        ("make a\nmake b", "running make a and more"),
        ("make a;\n", "running make a"),
        ("make a # ; rm b", "running make a"),
        ("make \\\n  all", "running make all"),
        ("make a &> log", "running make a"),
        ("make a >& log", "running make a"),
        ("find . -exec rm {} \\;", "running find ."),
        # setup, and what runs only when setup fails
        ("cd x && ls y", "running ls y"),
        ("cd x || exit 1\nls y", "running ls y"),
        ("cd /tmp/sleep", "running a command"),
        ("cd x; sleep 5", "waiting"),
        ("time sleep 5", "waiting"),
        ('X="$(echo "a; rm b")"; ls y', "running ls y"),
        ("a=(1 2); ls y", "running ls y"),
        # scripts
        ("(cd x; rm y)", "running a script"),
        ("f() { rm x; }; f", "running a script"),
        ("cd x || { echo no; exit 1; }", "running a script"),
        # heredoc: the body is input, not commands
        ("cat > f <<'EOF'\nrm -rf b\nEOF", "running cat"),
        ("cat > f <<'EOF'\nrm -rf b", "running cat"),
        ("cat > f <<-EOF\nrm -rf b\n\tEOF\nls", "running cat and more"),
        ("cat <<A <<B; ls\nrm\nA\nrm\nB\n", "running cat and more"),
        ("cat <<<'a; b'", "running cat"),
        # tests
        ("pytest -q x", "running tests"),
        (".venv/bin/pytest", "running tests"),
        ("npm test", "running tests"),
        ("npm run test:unit", "running tests"),
        ("cargo test foo", "running tests"),
        ("python -m pytest", "running tests"),
        ("python3.11 -m unittest a", "running tests"),
        ("A=1 timeout 60 pytest", "running tests"),
        ("cd x && pytest -q", "running tests"),
        ("pytest -q | tail -3", "running tests and more"),
        ("pytest --version", "running pytest"),
        ("echo 'pytest'; rm -rf build", "running echo and more"),
        ("pip install pytest", "running pip install"),
        ("echo pytest", "running echo pytest"),
        ("python -m pip install pytest", "running python"),
        ("rm -rf build; pytest", "running rm and more"),
        # quotes and secrets
        ('python -c "import os; print(1)"', "running python"),
        ('python -c "import os; pri', "running python"),
        ('sh "a \\"; b" ; ls', "running sh and more"),
        ("echo $'it\\'s; x'", "running echo"),
        ("echo `date; id`", "running echo"),
        ('curl -H "Authorization: Bearer ABC" h', "running curl"),
        ("curl https://bob:ABC@h/", "running curl"),
        ("TOKEN=ABC cmd", "running cmd"),
        ("TOKEN='A B C' cmd x", "running cmd x"),
        ("TOKEN=ABC", "running a command"),
        ("$env:TOKEN=ABC/d; ls", "running a command and more"),
        ("make TOKEN=ABC", "running make"),
        ("'/opt/my tool' x", "running a command"),
        ("", "running a command"),
        (" ; ", "running a command"),
    ],
)
def test_command(command: str, want: str) -> None:
    assert _wrole.now("Bash", command) == want


def test_a_word_that_the_200_character_cut_may_have_shortened_is_not_shown() -> None:
    pad = "cd " + "d" * 180 + " && "
    assert _wrole.now("Bash", (pad + "rm /srv/data/old")[:200]) == "running rm"
    assert _wrole.now("Bash", (pad + "a" * 40)[:200]) == "running a command"


@pytest.mark.parametrize("size", [200, 2000])
@pytest.mark.parametrize(
    "piece",
    ["a", "a=", "a=b ", "'", '"', "$(", '"$(', "`", "\\", "(", "()", "${", "1", "sudo ", "timeout 1 ", "cd x;", "cd x ||", "<<A ",
     "<<A\n", "#", "\n", " ", "&", "<", "> ", "a='b' ", "a=$", "=\"'", "$'", "a/", "[", "-m "],
)  # fmt: skip
def test_hostile_input_is_fast(piece: str, size: int) -> None:
    start = time.perf_counter()
    for tail in ("", "!", "'"):
        assert _wrole.now("Bash", (piece * size)[:size] + tail)
        assert _wrole.now("Bash", "x " + (piece * size)[:size] + tail)
    assert time.perf_counter() - start < 0.5
