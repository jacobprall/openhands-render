import pytest

from workflows.issues import normalize_repo, parse_issue, slugify

BASE = {"repo": "acme/widgets", "title": "Fix the thing!", "task": "Do it."}


def test_defaults():
    issue = parse_issue(BASE)
    assert issue.base == "main"
    assert issue.workdir == "."
    assert issue.id == "fix-the-thing"
    assert issue.branch == "openhands/fix-the-thing"
    assert issue.clone_url == "https://github.com/acme/widgets.git"
    assert parse_issue(issue.to_dict()) == issue  # round-trips through JSON-able dicts


@pytest.mark.parametrize(
    "repo",
    ["acme/widgets", "https://github.com/acme/widgets", "https://github.com/acme/widgets.git"],
)
def test_normalize_repo(repo):
    assert normalize_repo(repo) == "acme/widgets"


@pytest.mark.parametrize("repo", ["widgets", "https://gitlab.com/a/b/c", "acme/wid gets"])
def test_bad_repo(repo):
    with pytest.raises(ValueError):
        normalize_repo(repo)


def test_missing_fields():
    with pytest.raises(ValueError, match="task"):
        parse_issue({"repo": "a/b", "title": "t"})


def test_missing_repo_explains_how_to_set_it(monkeypatch):
    monkeypatch.delenv("TARGET_REPO", raising=False)
    with pytest.raises(ValueError, match="TARGET_REPO"):
        parse_issue({"title": "Fix the thing!", "task": "Do it."})


def test_target_repo_env_fills_in_a_blank_issue(monkeypatch):
    monkeypatch.setenv("TARGET_REPO", "https://github.com/acme/widgets.git")
    issue = parse_issue({"title": "Fix the thing!", "task": "Do it."})
    assert issue.repo == "acme/widgets"


def test_issue_repo_wins_over_the_env(monkeypatch):
    monkeypatch.setenv("TARGET_REPO", "other/repo")
    issue = parse_issue(BASE)
    assert issue.repo == "acme/widgets"


def test_unknown_fields_are_rejected():
    with pytest.raises(ValueError, match="verfiy"):
        parse_issue({**BASE, "verfiy": "pytest"})


def test_workdir_cannot_escape_the_repo():
    with pytest.raises(ValueError):
        parse_issue({**BASE, "workdir": "../etc"})
    assert parse_issue({**BASE, "workdir": "/pkg/"}).workdir == "pkg"


def test_slugify_limits():
    assert slugify("!!!") == "task"
    assert len(slugify("x" * 200)) == 48
