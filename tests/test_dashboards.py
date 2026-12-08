"""Dashboards: the YAML file, its validation, and the page drawn from it."""

import json
import re

import pytest

from goblinvest import dashboards, storage, vaults

MAIN_FILE = "main-dashboard.yaml"


@pytest.fixture
def with_holdings(signed_up):
    """Two accounts in two groups, one holding a priced asset."""
    with vaults.open_vault(1) as v:
        v.add_account("checking", account_group_name="cash")
        v.add_account("brokerage", account_group_name="investments")
        v.add_asset("VFIAX")
        v.add_transactions("checking", ["2026-05-01"], ["Payroll"], [3000.0])
        v.add_transactions("brokerage", ["2026-05-17"], ["Buy VFIAX"], [2.0], assets=["VFIAX"])
    return signed_up


def chart_options(html):
    return [
        json.loads(block)
        for block in re.findall(
            r'<script type="application/json" class="chart-option">(.*?)</script>', html, re.DOTALL
        )
    ]


def save(client, url, text):
    return client.post(f"{url}/edit", data={"text": text}, follow_redirects=False)


# --- the file ---------------------------------------------------------------


def test_first_view_writes_the_main_dashboard_file(signed_up):
    path = storage.user_dir(1) / "dashboards" / MAIN_FILE
    assert not path.exists()
    assert signed_up.get("/dashboard").status_code == 200
    assert path.read_text() == dashboards.MAIN_DEFAULT


def test_a_hand_edited_file_is_what_renders(signed_up):
    signed_up.get("/dashboard")
    path = storage.dashboard_path(1, dashboards.MAIN_SLUG)
    path.write_text("title: Renamed\ncards: []\n")
    assert "<h1>Renamed</h1>" in signed_up.get("/dashboard").text


def test_user_dashboard_starts_empty_with_its_label_as_title(signed_up):
    signed_up.post("/settings/nav/dashboards", data={"label": 'Taxes "2026"'})
    page = signed_up.get("/dashboards/taxes-2026")
    assert page.status_code == 200
    parsed = dashboards.parse(storage.dashboard_path(1, "taxes-2026").read_text())
    assert parsed.ok and parsed.title == 'Taxes "2026"' and parsed.cards == []


def test_yaml_is_read_safely():
    parsed = dashboards.parse("!!python/object/apply:os.system ['true']")
    assert not parsed.ok and "not valid YAML" in parsed.error


def dash(client, text):
    """Replace user 1's Main Dashboard file and render it."""
    dashboards.write(1, dashboards.MAIN_SLUG, text)
    return client.get("/dashboard")


@pytest.mark.parametrize(
    "text, message",
    [
        ("- a\n- b\n", "should be a mapping"),
        ("title: x\nwidgets: []\n", "widgets: Extra inputs are not permitted"),
        ("cards:\n  - type: line\n", "card 1: sql: Field required"),
        ("cards:\n  - type: table\n    sql: select 1\n    width: 13\n", "width"),
        ("tables:\n  t: {source: nope}\n", "table t: unknown source 'nope'"),
        (
            "tables:\n  t: {source: accumulate_mv, args: {group_by: day}}\n",
            "table t: args: group_by:",
        ),
        ("tables:\n  t: {sql: select 1, source: list_assets}\n", "either `source:`"),
        ("tables:\n  t: {}\n", "either `source:`"),
        ("tables:\n  list_assets: {sql: select 1}\n", "already a source's name"),
        ("tables:\n  My-Table: {sql: select 1}\n", "a table name is lowercase"),
    ],
)
def test_bad_files_explain_themselves(text, message):
    parsed = dashboards.parse(text)
    assert not parsed.ok
    assert any(message in error for error in parsed.errors)


# --- the page ---------------------------------------------------------------


def test_main_dashboard_sums_holdings_by_account_and_stacks_the_groups(with_holdings):
    html = with_holdings.get("/dashboard").text
    assert "<h2>Holdings by account</h2>" in html
    tbody = html.split("<tbody>")[1].split("</tbody>")[0]
    rows = [
        re.findall(r"<td[^>]*>(.*?)</td>", r)
        for r in re.findall(r"<tr>(.*?)</tr>", tbody, re.DOTALL)
    ]
    # one row per account, VFIAX unpriced so brokerage's sum is empty
    assert [r[0] for r in rows] == ["brokerage", "checking"]
    assert rows[1] == ["checking", "cash", "3,000.00"]
    # and the total, in <tfoot> where a sort can't move it
    tfoot = html.split("<tfoot>")[1].split("</tfoot>")[0]
    assert re.findall(r"<td[^>]*>(.*?)</td>", tfoot) == ["Total", "—", "3,000.00"]

    [option] = chart_options(html)
    assert option["xAxis"]["type"] == "time"
    *groups, net = option["series"]
    assert sorted(s["name"] for s in groups) == ["cash", "investments"]
    assert all(s["stack"] == "left" and "areaStyle" in s for s in groups)
    # the net is a line over the stack, not a layer in it
    assert net["name"] == "net" and "stack" not in net and "areaStyle" not in net
    assert net["lineStyle"] == {"width": 3, "color": "#000"}
    assert option["dataset"]["dimensions"][0] == {"name": "date", "type": "time"}
    first = option["dataset"]["source"][0]
    assert first[0] == "2026-05-01"
    assert first[-1] == sum(v for v in first[1:-1] if v is not None)


def test_dashboard_page_loads_echarts_and_other_pages_do_not(with_holdings):
    assert "/static/vendor/echarts-6.1.0/echarts.min.js" in with_holdings.get("/dashboard").text
    assert "echarts" not in with_holdings.get("/month").text


def test_group_rows_splits_a_table_into_one_body_per_value(with_holdings):
    html = dash(
        with_holdings,
        "cards:\n  - type: table\n    group_rows: account_name\n"
        "    sql: select account_name, asset, units from summarize_accounts\n",
    ).text
    assert re.findall(r'<tr class="group"><th colspan="2">(\w+)</th>', html) == [
        "brokerage",
        "checking",
    ]
    assert html.count("<tbody>") == 2 and "account name</th>" not in html


def test_footer_rows_take_the_last_rows_out_of_the_groups(with_holdings):
    html = dash(
        with_holdings,
        "cards:\n  - type: table\n    group_rows: g\n    footer_rows: 2\n"
        "    sql: select * from (values ('a', 1), ('a', 2), ('b', 3), ('x', 4), ('y', 5))"
        " t(g, n)\n",
    ).text
    assert html.count("<tbody>") == 2  # a and b; x and y were the footer
    tfoot = html.split("<tfoot>")[1].split("</tfoot>")[0]
    assert re.findall(r"<td[^>]*>(.*?)</td>", tfoot) == ["4", "5"]


def test_more_footer_rows_than_rows_is_all_footer(with_holdings):
    html = dash(
        with_holdings, "cards:\n  - type: table\n    footer_rows: 9\n    sql: select 1 as n\n"
    ).text
    assert "<tfoot>" in html and "<tbody>\n" in html


def test_an_ungrouped_table_has_one_body_and_no_group_rows(with_holdings):
    html = dash(with_holdings, "cards:\n  - type: table\n    sql: from summarize_accounts\n").text
    assert html.count("<tbody>") == 1 and 'class="group"' not in html
    assert "account name</th>" in html


def test_grouping_by_an_unknown_column_is_a_card_error(with_holdings):
    page = dash(
        with_holdings,
        "cards:\n  - type: table\n    sql: from summarize_accounts\n    group_rows: bank\n",
    )
    assert "no column &#39;bank&#39;" in page.text


def test_a_bad_card_shows_its_error_and_the_rest_still_render(with_holdings):
    page = dash(
        with_holdings,
        "tables:\n  mv: {source: accumulate_mv, args: {group_by: account_name}}\n"
        "cards:\n"
        "  - type: table\n    sql: select nope from summarize_accounts\n"
        "  - type: pie\n    sql: select * from mv\n",
    )
    assert page.status_code == 200
    assert "Referenced column" in page.text and "nope" in page.text
    [pie] = chart_options(page.text)
    slices = {d["name"] for d in pie["series"][0]["data"]}
    assert slices == {"checking", "brokerage"}


def test_unparseable_file_is_shown_not_raised(signed_up):
    page = dash(signed_up, "cards: [\n")
    assert page.status_code == 200 and "not valid YAML" in page.text


def test_a_bad_table_is_named_at_the_top(signed_up):
    page = dash(signed_up, "tables:\n  t: {source: nope}\ncards: []\n")
    assert "table t: unknown source" in page.text


def test_right_axis_and_echarts_passthrough(with_holdings):
    page = dash(
        with_holdings,
        "tables:\n  mv: {source: accumulate_mv, args: {group_by: account_name}}\n"
        "cards:\n"
        "  - type: bar\n    sql: from mv\n"
        "    stack: true\n    right: [brokerage]\n"
        "    series: {brokerage: {type: line}}\n"
        "    echarts: {legend: {top: 20}, color: ['#123456']}\n",
    )
    [option] = chart_options(page.text)
    by_name = {s["name"]: s for s in option["series"]}
    assert by_name["checking"] == by_name["checking"] | {"type": "bar", "yAxisIndex": 0}
    assert by_name["brokerage"]["type"] == "line" and by_name["brokerage"]["yAxisIndex"] == 1
    assert by_name["brokerage"]["stack"] == "right"
    assert len(option["yAxis"]) == 2
    assert option["legend"] == {"type": "scroll", "top": 20}
    assert option["color"] == ["#123456"]


# --- the SQL ----------------------------------------------------------------


def table_cells(html):
    return re.findall(r"<td[^>]*>(.*?)</td>", html.split("<tbody>")[1].split("</tbody>")[0])


def test_a_card_computes_with_sql(with_holdings):
    page = dash(
        with_holdings,
        "cards:\n  - type: table\n    sql: |\n"
        "      select count(*) as n, sum(market_value) as total from list_transactions\n",
    )
    # an integer column shows as one; VFIAX has no price, and SQL's sum skips it
    assert table_cells(page.text) == ["2", "3,000.00"]


def test_a_derived_table_is_shared_by_cards(with_holdings):
    page = dash(
        with_holdings,
        "tables:\n"
        "  checking_rows: {source: list_transactions, args: {accounts: checking}}\n"
        "  big: {sql: select * from checking_rows where amount > 100}\n"
        "cards:\n"
        "  - type: table\n    sql: select description from big\n",
    )
    assert table_cells(page.text) == ["Payroll"]


def test_only_the_tables_a_query_names_are_loaded(with_holdings, monkeypatch):
    asked = []
    for name, source in list(dashboards.SOURCES.items()):

        def spy(v, _call=source.call, _name=name, **a):
            asked.append(_name)
            return _call(v, **a)

        monkeypatch.setitem(dashboards.SOURCES, name, dashboards.Source(source.args, spy))
    dash(
        with_holdings,
        "cards:\n"
        "  - type: table\n    sql: select * from summarize_accounts\n"
        "  - type: table\n    sql: select count(*) from summarize_accounts\n",
    )
    assert asked == ["summarize_accounts"]  # once, and not list_transactions


def test_a_query_cannot_reach_the_file_system(with_holdings):
    page = dash(
        with_holdings,
        "cards:\n  - type: table\n    sql: select * from read_csv('/etc/passwd')\n",
    )
    assert "file system operations are disabled" in page.text


def test_a_card_cannot_write(with_holdings):
    page = dash(with_holdings, "cards:\n  - type: table\n    sql: drop table list_assets\n")
    assert "only queries can run here" in page.text


def test_a_pivot_runs(with_holdings):
    page = dash(
        with_holdings,
        "cards:\n  - type: table\n    sql: |\n"
        "      pivot (select account_name, market_value from list_transactions)\n"
        "      on account_name using sum(market_value)\n",
    )
    assert "brokerage</th>" in page.text and "3,000.00" in page.text


def test_core_errors_from_a_table_show_on_the_card(with_holdings):
    page = dash(
        with_holdings,
        "tables:\n  t: {source: list_transactions, args: {accounts: savings}}\n"
        "cards:\n  - type: table\n    sql: from t\n",
    )
    assert page.status_code == 200 and "savings" in page.text and 'class="error"' in page.text


def test_cards_on_an_empty_vault_render_empty(signed_up):
    page = signed_up.get("/dashboard")
    [option] = chart_options(page.text)
    assert option["dataset"]["source"] == []


# --- the editor -------------------------------------------------------------


def test_editor_shows_the_file_and_saving_writes_it(signed_up):
    assert "summarize_accounts" in signed_up.get("/dashboard/edit").text
    r = save(signed_up, "/dashboard", "title: Mine\r\ncards: []\r\n")
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    assert storage.dashboard_path(1, dashboards.MAIN_SLUG).read_text() == (
        "title: Mine\ncards: []\n"
    )


def test_an_invalid_save_is_refused_and_keeps_the_text(signed_up):
    signed_up.get("/dashboard")
    before = storage.dashboard_path(1, dashboards.MAIN_SLUG).read_text()
    r = save(signed_up, "/dashboard", "cards:\n  - type: donut\n    source: x\n")
    assert r.status_code == 400
    assert "card 1: type:" in r.text and "type: donut" in r.text
    assert storage.dashboard_path(1, dashboards.MAIN_SLUG).read_text() == before


def test_user_dashboard_editor_round_trip(signed_up):
    signed_up.post("/settings/nav/dashboards", data={"label": "Taxes"})
    r = save(signed_up, "/dashboards/taxes", "title: Tax things\ncards: []\n")
    assert r.status_code == 303 and r.headers["location"] == "/dashboards/taxes"
    assert "<h1>Tax things</h1>" in signed_up.get("/dashboards/taxes").text


def test_someone_elses_dashboard_cannot_be_edited(client):
    client.post("/signup", data={"username": "a", "password": "password1"})
    client.post("/settings/nav/dashboards", data={"label": "Private"})
    client.post("/logout")
    client.post("/signup", data={"username": "b", "password": "password2"})
    assert client.get("/dashboards/private/edit").status_code == 404
    assert save(client, "/dashboards/private", "cards: []\n").status_code == 404
    assert not storage.dashboard_path(2, "private").exists()


def test_saving_needs_the_csrf_token(signed_up):
    r = signed_up.post("/dashboard/edit", data={"text": "cards: []\n", "csrf_token": ""})
    assert r.status_code == 403


# --- the vendored library ---------------------------------------------------


def test_vendored_echarts_is_cached_for_good_and_compressed(client):
    r = client.get(
        "/static/vendor/echarts-6.1.0/echarts.min.js", headers={"Accept-Encoding": "gzip"}
    )
    assert r.status_code == 200
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert r.headers["content-encoding"] == "gzip"
    assert len(r.content) > 1_000_000  # httpx decompresses


def test_app_files_are_not_cached_for_good(client):
    r = client.get("/static/app.js")
    assert r.status_code == 200 and "immutable" not in r.headers.get("cache-control", "")
