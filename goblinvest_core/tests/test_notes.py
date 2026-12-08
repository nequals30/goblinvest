import pytest

from goblinvest_core import Vault, _password, encrypt_file, forget_password


@pytest.fixture(autouse=True)
def forget_between_tests():
    forget_password()
    yield
    forget_password()


def _typed(monkeypatch, *entries):
    """Make the hidden password prompt 'type' these entries, in order."""
    it = iter(entries)
    monkeypatch.setattr(_password, "getpass", lambda prompt="": next(it))


@pytest.fixture
def vault(tmp_path):
    v = Vault.create(tmp_path / "Vault.db", adjustments_dir=tmp_path / "adjustments")
    v.add_account("checking", account_group_name="cash")
    v.add_account("credit-card", account_group_name="credit")
    v.add_asset("VTI")
    v.add_transactions(
        "credit-card",
        ["2026-02-03", "2026-02-04"],
        ["AMAZON.COM", "AMAZON MKTPL"],
        [-42.10, -17.99],
    )
    v.add_transactions("checking", ["2026-02-02"], ["buy VTI"], [3.2], assets="VTI")
    yield v
    v.close()


@pytest.fixture
def adjustments(vault):
    return vault.adjustments_dir


HEADER = "account,date,description,amount,asset,note\n"


def _file(adjustments_dir):
    return adjustments_dir / "notes.csv"


def _write_file(adjustments_dir, *rows):
    _file(adjustments_dir).write_text(HEADER + "".join(f"{r}\n" for r in rows))


def _notes_of(v):
    """description -> note, for every transaction."""
    return dict(zip(v.list_transactions()["description"], v.list_transactions()["note"]))


def _table(v):
    return v._conn.execute("SELECT trans_id, note FROM notes ORDER BY trans_id;").fetchall()


class TestTheFile:
    def test_create_starts_it_with_the_others(self, adjustments):
        assert _file(adjustments).read_text() == HEADER

    def test_a_folder_from_before_gets_it_on_next_use(self, vault, adjustments):
        _file(adjustments).unlink()
        vault.apply_notes()
        assert _file(adjustments).is_file()

    def test_it_joins_an_encrypted_folder_encrypted(self, tmp_path, monkeypatch):
        _typed(monkeypatch, "hunter2", "hunter2")
        with Vault.create(
            tmp_path / "V.db", adjustments_dir=tmp_path / "adj", encrypted=False
        ) as v:
            for name in ("categories.csv", "category_rules.csv", "category_exceptions.csv"):
                encrypt_file(v.adjustments_dir / name)
            _file(v.adjustments_dir).unlink()
            v.apply_notes()
            assert _file(v.adjustments_dir).read_bytes().startswith(b"GVENC1\n")

    def test_an_encrypted_vault_keeps_its_notes_encrypted(self, tmp_path, monkeypatch):
        _typed(monkeypatch, "hunter2", "hunter2")
        with Vault.create(tmp_path / "V.db", encrypted=True) as v:
            v.add_account("checking")
            v.add_transactions("checking", ["2026-02-02"], ["Venmo"], [-20.0])
            v.set_note("checking", "2026-02-02", "Venmo", -20.0, "pizza with Alex")
            raw = _file(v.adjustments_dir).read_bytes()
            assert raw.startswith(b"GVENC1\n")
            assert b"pizza" not in raw
            assert _notes_of(v)["Venmo"] == "pizza with Alex"


class TestListTransactions:
    def test_every_note_is_empty_until_one_is_set(self, vault):
        assert set(_notes_of(vault).values()) == {""}

    def test_the_note_is_the_last_column(self, vault):
        assert vault.list_transactions().columns[-1] == "note"

    def test_setting_one_shows_it_on_that_transaction_only(self, vault):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift for Sam")
        assert _notes_of(vault) == {
            "AMAZON.COM": "gift for Sam",
            "AMAZON MKTPL": "",
            "buy VTI": "",
        }

    def test_notes_live_in_their_own_table(self, vault):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift for Sam")
        columns = vault._conn.execute("PRAGMA table_info(transactions);").fetchall()
        assert not any(row[1] == "note" for row in columns)
        assert len(_table(vault)) == 1


class TestSetNote:
    def test_it_writes_one_row_naming_the_transaction(self, vault, adjustments):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift for Sam")
        assert _file(adjustments).read_text() == (
            HEADER + "credit-card,2026-02-03,AMAZON.COM,-42.1,USD,gift for Sam\n"
        )

    def test_a_comma_in_a_note_survives_the_round_trip(self, vault, adjustments):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "Sam, for March")
        assert vault.apply_notes().empty
        assert _notes_of(vault)["AMAZON.COM"] == "Sam, for March"

    def test_one_note_applies_to_a_batch(self, vault):
        vault.set_note(
            "credit-card",
            ["2026-02-03", "2026-02-04"],
            ["AMAZON.COM", "AMAZON MKTPL"],
            [-42.10, -17.99],
            "returned",
        )
        assert _notes_of(vault)["AMAZON.COM"] == _notes_of(vault)["AMAZON MKTPL"] == "returned"

    def test_setting_it_again_replaces_the_row(self, vault, adjustments):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "first")
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "second")
        assert _file(adjustments).read_text().count("AMAZON.COM") == 1
        assert _notes_of(vault)["AMAZON.COM"] == "second"

    def test_none_removes_it_and_drops_the_row(self, vault, adjustments):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift")
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, None)
        assert _file(adjustments).read_text() == HEADER
        assert _notes_of(vault)["AMAZON.COM"] == ""
        assert _table(vault) == []

    def test_one_call_can_set_some_and_remove_others(self, vault):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift")
        vault.set_note(
            "credit-card",
            ["2026-02-03", "2026-02-04"],
            ["AMAZON.COM", "AMAZON MKTPL"],
            [-42.10, -17.99],
            [None, "returned"],
        )
        assert _notes_of(vault)["AMAZON.COM"] == ""
        assert _notes_of(vault)["AMAZON MKTPL"] == "returned"

    def test_surrounding_spaces_are_trimmed(self, vault):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "  gift  ")
        assert _notes_of(vault)["AMAZON.COM"] == "gift"

    def test_the_asset_column_pins_a_non_base_row(self, vault, adjustments):
        vault.set_note("checking", "2026-02-02", "buy VTI", 3.2, "rollover", assets="VTI")
        assert _notes_of(vault)["buy VTI"] == "rollover"

    def test_it_names_the_original_date_of_a_moved_transaction(self, vault):
        vault.set_effective_date("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "2026-01-28")
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift")
        assert _notes_of(vault)["AMAZON.COM"] == "gift"

    @pytest.mark.parametrize("note", ["", "   "])
    def test_an_empty_note_raises_and_writes_nothing(self, vault, adjustments, note):
        with pytest.raises(ValueError, match="cannot be empty"):
            vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, note)
        assert _file(adjustments).read_text() == HEADER

    def test_a_note_of_two_lines_raises_and_writes_nothing(self, vault, adjustments):
        with pytest.raises(ValueError, match="one line"):
            vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "a\nb")
        assert _file(adjustments).read_text() == HEADER

    def test_a_row_matching_nothing_raises_and_writes_nothing(self, vault, adjustments):
        with pytest.raises(ValueError, match="No transaction matches"):
            vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -99.0, "gift")
        assert _file(adjustments).read_text() == HEADER


class TestApplyNotes:
    def test_a_hand_written_file_is_applied(self, vault, adjustments):
        _write_file(adjustments, 'Credit-Card,2026-02-03,AMAZON.COM,-42.10,,"gift, for Sam"')
        assert vault.apply_notes().empty
        assert _notes_of(vault)["AMAZON.COM"] == "gift, for Sam"

    def test_removing_a_row_removes_the_note(self, vault, adjustments):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift")
        _write_file(adjustments)
        vault.apply_notes()
        assert _notes_of(vault)["AMAZON.COM"] == ""

    def test_the_last_row_for_a_transaction_wins(self, vault, adjustments):
        _write_file(
            adjustments,
            "credit-card,2026-02-03,AMAZON.COM,-42.10,,first",
            "credit-card,2026-02-03,AMAZON.COM,-42.10,,second",
        )
        vault.apply_notes()
        assert _notes_of(vault)["AMAZON.COM"] == "second"

    def test_a_row_matching_nothing_comes_back_as_an_orphan(self, vault, adjustments):
        _write_file(
            adjustments,
            "credit-card,2026-02-03,AMAZON.COM,-42.10,,gift",
            "credit-card,2026-02-03,NETFLIX,-15.49,,who signed up for this",
        )
        orphans = vault.apply_notes()
        assert list(orphans["description"]) == ["NETFLIX"]
        assert _notes_of(vault)["AMAZON.COM"] == "gift"

    def test_an_empty_note_raises(self, vault, adjustments):
        _write_file(adjustments, "credit-card,2026-02-03,AMAZON.COM,-42.10,,")
        with pytest.raises(ValueError, match="no note"):
            vault.apply_notes()

    def test_a_note_of_two_lines_raises(self, vault, adjustments):
        _write_file(adjustments, 'credit-card,2026-02-03,AMAZON.COM,-42.10,,"a\nb"')
        with pytest.raises(ValueError, match="more than one line"):
            vault.apply_notes()

    def test_a_non_numeric_amount_raises(self, vault, adjustments):
        _write_file(adjustments, "credit-card,2026-02-03,AMAZON.COM,lots,,gift")
        with pytest.raises(ValueError, match="non-numeric amount"):
            vault.apply_notes()

    def test_a_missing_column_raises(self, vault, adjustments):
        _file(adjustments).write_text("account,date,description,amount,asset\n")
        with pytest.raises(ValueError, match="missing the column"):
            vault.apply_notes()


class TestItSurvives:
    def test_a_statement_reload_keeps_the_note(self, vault):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift")
        vault.add_transactions("credit-card", ["2026-02-03"], ["AMAZON.COM"], [-42.10])
        assert _notes_of(vault)["AMAZON.COM"] == "gift"

    def test_a_rebuild_from_the_files_restores_it(self, vault, tmp_path):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift")
        vault.close()
        with Vault.create(
            tmp_path / "Vault.db", overwrite=True, adjustments_dir=tmp_path / "adjustments"
        ) as rebuilt:
            rebuilt.add_account("credit-card")
            rebuilt.add_transactions("credit-card", ["2026-02-03"], ["AMAZON.COM"], [-42.10])
            assert rebuilt.apply_notes().empty
            assert _notes_of(rebuilt)["AMAZON.COM"] == "gift"

    def test_a_vault_from_before_the_table_gets_it_on_open(self, vault, tmp_path):
        with vault._conn:
            vault._conn.execute("DROP TABLE notes;")
        vault.close()
        with Vault.open(tmp_path / "Vault.db") as reopened:
            assert set(_notes_of(reopened).values()) == {""}
            reopened.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift")
            assert _notes_of(reopened)["AMAZON.COM"] == "gift"

    def test_deleting_an_account_takes_its_notes_and_leaves_the_file(self, vault, adjustments):
        vault.set_note("credit-card", "2026-02-03", "AMAZON.COM", -42.10, "gift")
        vault.set_note("checking", "2026-02-02", "buy VTI", 3.2, "rollover", assets="VTI")
        vault.delete_account("credit-card", confirm=False)
        assert [note for _, note in _table(vault)] == ["rollover"]
        assert "AMAZON.COM" in _file(adjustments).read_text()

    def test_deleting_an_asset_takes_its_notes(self, vault):
        vault.set_note("checking", "2026-02-02", "buy VTI", 3.2, "rollover", assets="VTI")
        vault.delete_asset("VTI", confirm=False)
        assert _table(vault) == []
