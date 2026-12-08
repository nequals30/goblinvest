"""Notes on transactions, written from the description cell.

Core records a short note per transaction; this layer is the description link,
the one-line editor it opens, and the tint plus tooltip on a cell that has one.
"""

import re

import pytest

from goblinvest import storage, vaults

MAY = "/month?y=2026&mo=5"
FIND = "/find?search=1"


@pytest.fixture
def ledger(signed_up):
    with vaults.open_vault(1) as v:
        v.add_account("checking", account_group_name="cash")
        v.add_asset("VFIAX")
        v.add_transactions(
            "checking",
            ["2026-05-02", "2026-05-20"],
            ["Whole Foods", "Rent"],
            [-82.50, -2000.00],
        )
        v.add_transactions("checking", ["2026-05-17"], ["Buy VFIAX"], [1.5], assets=["VFIAX"])
    return signed_up


def transaction(description):
    with vaults.open_vault(1) as v:
        frame = v.list_transactions()
    return frame[frame["description"] == description].iloc[0]


def notes():
    with vaults.open_vault(1) as v:
        frame = v.list_transactions()
    return dict(zip(frame["description"], frame["note"]))


def desc_cell(html, description):
    """The description <td> of one row."""
    cells = re.findall(r'(<td class="desc[^"]*".*?</td>)', html, re.DOTALL)
    found = [c for c in cells if f'data-sort="{description}"' in c]
    assert found, f"no description cell for {description}"
    return found[0]


def post(client, description, text, *, url="/month/set-note", follow_redirects=True, **over):
    tx = transaction(description)
    data = {
        "y": 2026,
        "mo": 5,
        "text": text,
        "tid": int(tx["transaction_id"]),
        "account": tx["account_name"],
        "date": tx["original_date"].date().isoformat(),
        "description": tx["description"],
        "amount": float(tx["amount"]),
        "asset": tx["asset"],
    }
    return client.post(url, data={**data, **over}, follow_redirects=follow_redirects)


def test_every_description_is_a_link_to_its_own_editor(ledger):
    tid = int(transaction("Rent")["transaction_id"])
    cell = desc_cell(ledger.get(MAY).text, "Rent")
    assert f'href="/month?y=2026&amp;mo=5&amp;note={tid}#n{tid}"' in cell
    assert 'title="Add a note"' in cell
    assert "noted" not in cell


def test_the_link_opens_the_editor_for_that_row_only(ledger):
    tid = int(transaction("Rent")["transaction_id"])
    html = ledger.get(f"{MAY}&note={tid}").text
    assert html.count('class="note-form"') == 1
    assert 'name="text"' in desc_cell(html, "Rent")
    assert 'class="renote"' in desc_cell(html, "Whole Foods")


def test_a_note_is_saved_and_tints_the_cell_with_itself_as_the_tooltip(ledger):
    r = post(ledger, "Rent", "  May's, paid late  ", follow_redirects=False)
    assert r.status_code == 303
    tid = int(transaction("Rent")["transaction_id"])
    assert r.headers["location"] == f"{MAY}#n{tid}"
    assert notes()["Rent"] == "May's, paid late"

    cell = desc_cell(ledger.get(MAY).text, "Rent")
    assert "noted" in cell
    assert 'title="May&#39;s, paid late"' in cell


def test_the_editor_is_prefilled_with_the_note(ledger):
    post(ledger, "Rent", "paid late")
    tid = int(transaction("Rent")["transaction_id"])
    assert 'value="paid late"' in desc_cell(ledger.get(f"{MAY}&note={tid}").text, "Rent")


def test_saving_it_blank_removes_the_note(ledger):
    post(ledger, "Rent", "paid late")
    post(ledger, "Rent", "   ")
    assert notes()["Rent"] == ""
    assert "noted" not in desc_cell(ledger.get(MAY).text, "Rent")


def test_a_non_base_currency_row_carries_its_asset(ledger):
    post(ledger, "Buy VFIAX", "IRA contribution")
    assert notes()["Buy VFIAX"] == "IRA contribution"


def test_the_filter_rides_on_the_form_and_back(ledger):
    tid = int(transaction("Rent")["transaction_id"])
    html = ledger.get(f"{MAY}&acct=checking&note={tid}").text
    assert 'action="/month/set-note?acct=checking"' in html
    r = ledger.post(
        "/month/set-note?acct=checking",
        data={
            "y": 2026,
            "mo": 5,
            "text": "x",
            "tid": tid,
            "account": "checking",
            "date": "2026-05-20",
            "description": "Rent",
            "amount": -2000.0,
            "asset": "USD",
        },
        follow_redirects=False,
    )
    assert r.headers["location"] == f"{MAY}&acct=checking#n{tid}"


def test_a_transaction_that_does_not_match_is_refused_with_the_editor_open(ledger):
    r = post(ledger, "Rent", "x", amount=-1.0)
    assert r.status_code == 400
    assert 'class="note-form"' in desc_cell(r.text, "Rent")


def test_a_note_works_on_a_moved_transaction(ledger):
    with vaults.open_vault(1) as v:
        v.set_effective_date("checking", "2026-05-02", "Whole Foods", -82.50, "2026-05-10")
    post(ledger, "Whole Foods", "party")
    assert notes()["Whole Foods"] == "party"


def test_find_writes_notes_too(ledger):
    tid = int(transaction("Rent")["transaction_id"])
    html = ledger.get(f"{FIND}&note={tid}").text
    assert 'action="/find/set-note?search=1"' in html
    r = post(ledger, "Rent", "from find", url="/find/set-note?search=1", follow_redirects=False)
    assert r.headers["location"] == f"{FIND}#n{tid}"
    assert notes()["Rent"] == "from find"
    assert "noted" in desc_cell(ledger.get(FIND).text, "Rent")


def test_apply_all_adjustments_picks_up_a_hand_edited_notes_file(ledger):
    (storage.adjustments_dir(1) / "notes.csv").write_text(
        "account,date,description,amount,asset,note\n"
        "checking,2026-05-20,Rent,-2000.00,,hand written\n"
        "checking,2026-05-21,Gone,-1.00,,orphan\n"
    )
    r = ledger.post("/settings/adjustments/apply")
    assert notes()["Rent"] == "hand written"
    assert "1 note row matched no transaction." in r.text


def test_notes_require_login(client):
    r = client.post("/month/set-note", data={}, follow_redirects=False)
    assert r.status_code in (303, 422)
