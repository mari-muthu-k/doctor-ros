from __future__ import annotations

import re
import subprocess
from decimal import Decimal

import pytest

from doctor_ros.dashboard.credits import (
    CreditEntry, CreditsStore, CreditsWriteError, credits_path_for, total_text,
)


def store_with(tmp_path, text: str) -> CreditsStore:
    path = tmp_path / "credits.yaml"
    path.write_text(text, encoding="utf-8")
    return CreditsStore(path)


def one(tmp_path, entry_yaml: str):
    return store_with(tmp_path, "entries:\n  - " + entry_yaml.replace("\n", "\n    ") + "\n").read()


def test_missing_file_reads_as_empty(tmp_path):
    result = CreditsStore(tmp_path / "none.yaml").read()
    assert (result.entries, result.invalid_positions, result.parse_error) == ((), (), None)
    assert total_text(result.total) == "0.00 credits"


def test_ensure_exists_writes_documented_empty_template(tmp_path):
    store = CreditsStore(tmp_path / "deep" / "credits.yaml")
    assert store.ensure_exists() == store.path
    text = store.path.read_text(encoding="utf-8")
    assert "entries: []" in text
    for needle in ("YYYY-MM-DD", "stage", "credits", "2 decimal", "note"):
        assert needle in text
    assert not re.search(r"token|model", text, re.IGNORECASE)
    assert store.read().entries == () and store.read().parse_error is None
    assert not [p for p in store.path.parent.iterdir() if p.name != "credits.yaml"]


def test_ensure_exists_keeps_an_existing_file(tmp_path):
    store = store_with(tmp_path, "entries: []\n# mine\n")
    store.ensure_exists()
    assert "# mine" in store.path.read_text(encoding="utf-8")


@pytest.mark.parametrize("credits,valid", [
    ("0", True), ("999999.99", True), ("12.5", True), ("1.005", False), ("0.001", False),
    ("1000000", False), ("999999.991", False), ("-0.01", False), ("'5'", False), ("true", False),
    (".inf", False), (".nan", False), ("null", False),
])
def test_credits_boundaries(tmp_path, credits, valid):
    result = one(tmp_path, f'date: "2024-01-15"\nstage: x\ncredits: {credits}')
    assert (len(result.entries) == 1) is valid
    assert (result.invalid_positions == ()) is valid


@pytest.mark.parametrize("date,valid", [
    ('"2024-01-15"', True), ("2024-01-15", True), ('"2024-02-30"', False), ('"2023-02-29"', False),
    ('"2024-02-29"', True), ('"24-01-15"', False), ('"2024-1-5"', False), ('"2024-01-15T10:00"', False),
    ("5", False), ("null", False),
])
def test_date_validation(tmp_path, date, valid):
    result = one(tmp_path, f"date: {date}\nstage: x\ncredits: 1")
    assert (len(result.entries) == 1) is valid
    if valid:
        assert result.entries[0].date in ("2024-01-15", "2024-02-29")


@pytest.mark.parametrize("stage,valid", [
    ("a", True), ("a" * 100, True), ("a" * 101, False), ('""', False), ("5", False), ("null", False),
])
def test_stage_length_boundaries(tmp_path, stage, valid):
    quoted = stage if stage in ('""', "5", "null") else f'"{stage}"'
    assert (len(one(tmp_path, f'date: "2024-01-15"\nstage: {quoted}\ncredits: 1').entries) == 1) is valid


@pytest.mark.parametrize("note,valid", [('""', True), ("null", True), ('"' + "n" * 500 + '"', True),
                                        ('"' + "n" * 501 + '"', False), ("5", False)])
def test_note_rules(tmp_path, note, valid):
    result = one(tmp_path, f'date: "2024-01-15"\nstage: x\ncredits: 1\nnote: {note}')
    assert (len(result.entries) == 1) is valid
    if valid:
        assert isinstance(result.entries[0].note, str)


def test_missing_note_defaults_to_empty_and_unknown_keys_are_ignored(tmp_path):
    result = one(tmp_path, 'date: "2024-01-15"\nstage: x\ncredits: 1\nsecret: "zzz"')
    assert result.entries == (CreditEntry("2024-01-15", "x", Decimal("1.00"), ""),)
    assert "zzz" not in repr(result)


def test_invalid_positions_are_one_based_and_excluded_from_total(tmp_path):
    result = store_with(tmp_path, """
entries:
  - {date: "2024-01-01", stage: a, credits: 1.5}
  - {date: "bad", stage: b, credits: 2}
  - just text
  - {date: "2024-01-03", stage: c, credits: 2.25, note: hi}
""").read()
    assert [e.stage for e in result.entries] == ["a", "c"]
    assert result.invalid_positions == (2, 3)
    assert result.total == Decimal("3.75") and total_text(result.total) == "3.75 credits"


def test_entries_beyond_one_thousand_are_invalid(tmp_path):
    lines = "".join('  - {date: "2024-01-01", stage: a, credits: 1}\n' for _ in range(1002))
    result = store_with(tmp_path, "entries:\n" + lines).read()
    assert len(result.entries) == 1000 and result.invalid_positions == (1001, 1002)


@pytest.mark.parametrize("text", ["entries: [unclosed", "entries: 5\n", "- a\n- b\n", "entries: {a: 1}\n", "\tbad: : :"])
def test_unparsable_file_gives_parse_error_naming_path_and_is_untouched(tmp_path, text):
    store = store_with(tmp_path, text)
    result = store.read()
    assert result.parse_error and str(store.path) in result.parse_error
    assert (result.entries, result.total) == ((), Decimal("0.00"))
    assert store.path.read_text(encoding="utf-8") == text
    store.ensure_exists()
    assert store.path.read_text(encoding="utf-8") == text


def test_empty_file_and_missing_entries_are_empty_lists(tmp_path):
    assert store_with(tmp_path, "").read().parse_error is None
    assert store_with(tmp_path, "entries:\n").read().entries == ()


def test_unwritable_location_raises_error_naming_path(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a folder", encoding="utf-8")
    store = CreditsStore(blocker / "credits.yaml")
    with pytest.raises(CreditsWriteError) as raised:
        store.ensure_exists()
    assert raised.value.path == store.path and str(store.path) in str(raised.value)
    with pytest.raises(CreditsWriteError):
        store.write([])


def test_round_trip_on_a_fixed_example(tmp_path):
    entries = [
        CreditEntry("2024-01-15", "analyze", Decimal("12.50"), "initial scan"),
        CreditEntry("2024-03-01", 'say "hi": \\ #x\nline', Decimal("0.00"), ""),
        CreditEntry("2024-02-29", "ünï ✓ 😀", Decimal("999999.99"), "multi\nline \u2028 end"),
        CreditEntry("2024-01-15", "nul\x00\x7f\x85", Decimal("3.00"), "a: b - c"),
    ]
    store = CreditsStore(tmp_path / "credits.yaml")
    store.write(entries)
    result = store.read()
    assert result.parse_error is None and result.invalid_positions == ()
    assert list(result.entries) == entries
    assert result.total == Decimal("1000015.49")
    store.write(result.entries)
    assert list(store.read().entries) == entries
    assert not [p for p in tmp_path.iterdir() if p.name != "credits.yaml"]


def test_sorted_for_display_is_newest_first_and_stable(tmp_path):
    a, b, c, d = (CreditEntry(day, name, Decimal(1)) for day, name in
                  [("2024-01-01", "a"), ("2024-03-01", "b"), ("2024-01-01", "c"), ("2024-03-01", "d")])
    assert [e.stage for e in CreditsStore.sorted_for_display([a, b, c, d])] == ["b", "d", "a", "c"]


def git(path, *args):
    return subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, check=True).stdout


def test_path_inside_git_common_dir_and_working_tree_stays_clean(tmp_path):
    repo = tmp_path / "repo"
    (repo / "fleet").mkdir(parents=True)
    git(repo, "init", "-q")
    top = credits_path_for(repo, "id1")
    sub = credits_path_for(repo / "fleet", "id2")
    common = (repo / ".git").resolve()
    assert top == common / "doctor-ros" / "credits.yaml"
    assert sub.parent.parent == common / "doctor-ros" / "fleets" and sub.name == "credits.yaml"
    before = git(repo, "status", "--porcelain")
    for path in (top, sub):
        store = CreditsStore(path)
        store.ensure_exists()
        store.write([CreditEntry("2024-01-01", "x", Decimal("1.00"))])
        store.read()
    assert git(repo, "status", "--porcelain") == before == ""


def test_path_outside_git_falls_back_to_home(tmp_path, monkeypatch):
    monkeypatch.setattr("doctor_ros.dashboard.credits.Path.home", classmethod(lambda cls: tmp_path / "home"))
    plain = tmp_path / "plain"
    plain.mkdir()
    assert credits_path_for(plain, "abc") == tmp_path / "home" / ".doctor-ros" / "credits" / "plain-abc.yaml"
