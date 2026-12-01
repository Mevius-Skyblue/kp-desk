"""Public app pages under Streamlit AppTest, Korean and English (config/public.yaml 6. bundle_checks 1_apptest).

Data: the SYNTHETIC fixtures in tests/fixtures/public_app (fake issuers, fake numbers; no real deal data), plus - inside the
public bundle only - the real as-of snapshot app/data when its four files exist. No database is used.
"""

from __future__ import annotations

import os
import re
import socket
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "app" / "Home.py").exists())
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
FIX = ROOT / "tests" / "fixtures" / "public_app"
SNAP = ROOT / "app" / "data"
SNAP_FILES = ("deals.csv", "curve.csv", "fair_spread.csv", "scorecard.json")
PAGES = ["views/home.py", "views/calculator.py", "views/comps.py", "views/fair_spread.py", "views/validation.py"]
HANGUL = re.compile(r"[가-힣]")


def _windows_socketpair():
    """Windows runners: IPv4 loopback socket pairs from several threads can fail (WinError 10014); build them on ::1.
    Adapted from KVI docs/ci/test_public_app.py (docs/provenance.md)."""
    if os.name != "nt":
        return
    orig = socket.socketpair

    def pair(family=None, type=socket.SOCK_STREAM, proto=0):
        if family not in (None, socket.AF_INET6):
            return orig(family, type, proto)
        ls = socket.socket(socket.AF_INET6, type, proto)
        try:
            ls.bind(("::1", 0))
            ls.listen(1)
            cs = socket.socket(socket.AF_INET6, type, proto)
            cs.connect(ls.getsockname()[:2])
            ss, _ = ls.accept()
        finally:
            ls.close()
        return ss, cs

    try:
        a, b = pair()
        a.close()
        b.close()
    except OSError:  # no IPv6 loopback: keep the original
        return
    socket.socketpair = pair


_windows_socketpair()

DATA_SETS = [("fixture", FIX / "data", FIX / "samples")]
if all((SNAP / f).is_file() for f in SNAP_FILES):  # public bundle: also the real snapshot
    DATA_SETS.append(("snapshot", SNAP, ROOT / "samples"))


@pytest.fixture(params=DATA_SETS, ids=[d[0] for d in DATA_SETS])
def data_env(request, monkeypatch):
    _, d, s = request.param
    monkeypatch.setenv("KPD_APP_DATA", str(d))
    monkeypatch.setenv("KPD_APP_SAMPLES", str(s))
    return request.param


def run_page(page: str, lang: str):
    """Run the entry script with a language and switch to a page; returns the AppTest after the run."""
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT / "app" / "Home.py"), default_timeout=120)
    at.session_state["lang"] = lang
    at.run()
    if page != PAGES[0]:
        at.switch_page(page)
        at.run()
    return at


def visible_text(at) -> str:
    """Text of the text elements (titles, markdown, captions, alerts, metric labels, button labels, table headers)."""
    parts = []
    for coll in (at.title, at.header, at.subheader, at.markdown, at.caption, at.info, at.warning, at.error, at.success):
        parts += [str(e.value) for e in coll]
    parts += [str(m.label) for m in at.metric]
    parts += [str(b.label) for b in at.get("download_button")] if hasattr(at, "get") else []
    for df in at.dataframe:
        parts += [str(c) for c in df.value.columns]
    return "\n".join(parts)


@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("page", PAGES)
def test_page_runs(page, lang, data_env):
    at = run_page(page, lang)
    assert not at.exception, [e.value for e in at.exception]
    txt = visible_text(at)
    from app.i18n import t

    assert t("a_disclaimer", _lang=lang) in txt
    if lang == "en" and data_env[0] == "fixture":
        # no Korean on English screens (data values such as Korean issuer names are inside tables, not checked here)
        assert not HANGUL.search(txt), [ln for ln in txt.splitlines() if HANGUL.search(ln)][:3]


def test_toggle_switches_language(data_env):
    at = run_page(PAGES[0], "ko")
    assert any("기준일" in c.value for c in at.caption)
    at.radio(key="lang").set_value("en").run()
    assert any(c.value.startswith("As of") for c in at.caption)
    assert at.session_state["lang"] == "en"


def test_calculator_equals_engine(monkeypatch):
    """Page ① shows the engine's numbers: defaults through the page == src/bond called directly."""
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    from app.lib import data as D
    from app.lib.calc import calculate, defaults
    from src.bond.curve import bootstrap, g_spread, z_spread
    from src.bond.pricing import Bond, accrued_interest, dv01, mod_duration, price_from_yield

    d = defaults(date.fromisoformat(D.asof()))
    pts = D.curve_points()
    r = calculate(d["conv"], d["coupon"], d["issue"], d["maturity"], d["settle"], d["face"], yield_pct=d["yield_pct"],
                  curve_points=pts)
    b = Bond(d["coupon"], d["issue"], d["maturity"], 2, "30/360")
    clean = price_from_yield(b, d["yield_pct"], d["settle"])
    assert r["clean"] == clean and r["accrued"] == accrued_interest(b, d["settle"])
    assert r["mod_duration"] == mod_duration(b, d["yield_pct"], d["settle"])
    assert r["dv01"] == dv01(b, d["yield_pct"], d["settle"], d["face"])
    assert r["g_spread_bp"] == g_spread(d["yield_pct"], pts, (d["maturity"] - d["settle"]).days / 365.25)
    assert r["z_spread_bp"] == z_spread(b, clean, d["settle"], bootstrap(pts, d["settle"], d["maturity"]))
    # price -> yield round trip through the same wrapper
    r2 = calculate(d["conv"], d["coupon"], d["issue"], d["maturity"], d["settle"], d["face"], clean_price=clean, curve_points=pts)
    assert abs(r2["yield_pct"] - d["yield_pct"]) < 1e-9

    at = run_page("views/calculator.py", "en")
    shown = at.dataframe[0].value
    assert f"{clean:,.4f}" in shown.iloc[:, 1].tolist()  # price shown with 4 decimals (fixes R3-9)


def test_calculator_bad_dates_message(monkeypatch):
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page("views/calculator.py", "en")
    at.date_input(key="calc_settle").set_value(date(2100, 1, 1)).run()
    assert not at.exception
    from app.i18n import t

    assert [e.value for e in at.error] == [t("a_calc_err_dates", _lang="en")]


def test_comps_filters_and_labels(monkeypatch):
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page("views/comps.py", "en")
    df = at.dataframe[0].value
    assert len(df) == 4  # defaults: senior unsecured only (fixes R3-8) and sample tiers A, B, S (fixes R3-10)
    assert set(df["Bond type"]) == {"Senior unsecured"} and "C" not in set(df["Sample tier"])
    at.multiselect(key="comps_tier_en").set_value(["A", "B", "S", "C"]).run()
    assert len(at.dataframe[0].value) == 5
    at.multiselect(key="comps_nature_en").set_value(["senior", "sub_hybrid", "guaranteed"]).run()
    df = at.dataframe[0].value
    assert len(df) == 7
    assert {"Subordinated / hybrid", "Guaranteed"} <= set(df["Bond type"])
    assert "Rating source to be confirmed" in df["Rating bucket"].tolist()  # check_source code is translated
    assert "zz_new_type" in df["Type"].tolist()  # unknown type falls back to its code
    assert "Guaranteed issuer" in df["Type"].tolist()  # audit A9-2
    at.multiselect(key="comps_tier_en").set_value(["A"]).run()
    assert len(at.dataframe[0].value) == 2


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_comps_default_shows_every_senior_row(lang, data_env):
    """Audit A9-3 + fixes R3-8: the default filters show every senior unsecured row (rows without an issue date included);
    with every bond type switched on, every snapshot row."""
    from app.lib import data as D

    deals = D.read_deals()
    at = run_page("views/comps.py", lang)
    default = (deals["bond_nature"] == "senior") & deals["sample_tier"].isin(["A", "B", "S"])  # fixes R3-8, R3-10
    assert len(at.dataframe[0].value) == int(default.sum())
    at.multiselect(key=f"comps_nature_{lang}").set_value(sorted(set(deals["bond_nature"]))).run()
    at.multiselect(key=f"comps_tier_{lang}").set_value(sorted(set(deals["sample_tier"]))).run()
    assert len(at.dataframe[0].value) == len(deals)


def _hangul_cells(at) -> list[str]:
    """Hangul anywhere in the data shown: table cells and headers, widget options (the language switch excepted)."""
    out = []
    for df in at.dataframe:
        for c in df.value.columns:
            out += [f"{c}: {v}" for v in df.value[c].map(str) if HANGUL.search(v)]
        out += [str(c) for c in df.value.columns if HANGUL.search(str(c))]
    for w in list(at.selectbox) + list(at.multiselect):
        out += [str(o) for o in w.options if HANGUL.search(str(o))]
    return out


@pytest.mark.parametrize("page", PAGES)
def test_english_screens_show_no_hangul_data(page, data_env):
    """Audit A9-1: EN screens show no Korean in any data cell or option (issuer_name_ko is not shown in EN)."""
    at = run_page(page, "en")
    assert _hangul_cells(at) == []


def test_fair_spread_none_and_value(monkeypatch):
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page("views/fair_spread.py", "en")
    at.selectbox(key="fair_issuer_en").set_value("zz_fake_b").run()
    at.selectbox(key="fair_tenor").set_value(5.0).run()
    from app.i18n import t

    assert t("a_fair_none", _lang="en") in [i.value for i in at.info]
    at.selectbox(key="fair_tenor").set_value(3.0).run()
    html = " ".join(m.value for m in at.markdown)
    assert ">222.2 bp<" in html  # point estimate in the U1 result card (fixes U1-1)


def test_validation_samples(monkeypatch):
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    monkeypatch.setenv("KPD_APP_SAMPLES", str(FIX / "samples"))
    at = run_page("views/validation.py", "ko")
    labels = [b.label for b in at.get("download_button")]
    assert len(labels) == 10
    # U1 (fixes U1-1): the current language's edition is open, the other edition (5 files) is folded in one expander
    assert len(at.expander) == 1 and "영문판" in at.expander[0].label
    assert len(at.expander[0].get("download_button")) == 5


def test_missing_data_message(monkeypatch, tmp_path):
    """No snapshot files: every page still runs and the data pages show the translated file-missing message."""
    monkeypatch.setenv("KPD_APP_DATA", str(tmp_path))
    monkeypatch.setenv("KPD_APP_SAMPLES", str(tmp_path))
    for page in PAGES:
        at = run_page(page, "en")
        assert not at.exception, (page, [e.value for e in at.exception])
    at = run_page("views/comps.py", "en")
    assert any("deals.csv" in w.value for w in at.warning)


def test_hangul_check_catches_korean_name(monkeypatch, tmp_path):
    """Positive control for the check above: an empty English name falls back to the Korean one and is caught."""
    import shutil

    d = tmp_path / "data"
    shutil.copytree(FIX / "data", d)
    p = d / "deals.csv"
    p.write_text(p.read_text(encoding="utf-8").replace("Fake Issuer B", ""), encoding="utf-8")
    monkeypatch.setenv("KPD_APP_DATA", str(d))
    at = run_page("views/comps.py", "en")
    assert any("가상발행사 B" in x for x in _hangul_cells(at))


def test_option_labels_follow_language_switch(monkeypatch):
    """After switching KO -> EN the issuer list and the selected issuer show English labels (language-scoped widget key)."""
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page("views/fair_spread.py", "ko")
    assert any(HANGUL.search(str(o)) for o in at.selectbox(key="fair_issuer_ko").options)
    at.radio(key="lang").set_value("en").run()
    sb = at.selectbox(key="fair_issuer_en")
    assert not any(HANGUL.search(str(o)) for o in sb.options) and not HANGUL.search(str(sb.format_func(sb.value)))


# ---------------------------------------------------------------- R3c design (config/public.yaml fixes R3-9)

@pytest.mark.parametrize("lang", ["ko", "en"])
def test_home_glance_cards(lang, data_env):
    """U1 evidence cards (fixes U1-1): numbers only from scorecard.json and the deals.csv row count; four tiles with links."""
    from app.i18n import t
    from app.lib import data as D

    at = run_page(PAGES[0], lang)
    assert not at.exception
    sc = D.read_scorecard()
    html = " ".join(m.value for m in at.markdown)
    it = lambda k: D.item(sc, k)["value"]  # noqa: E731
    total = int(it("a1_total"))
    assert t("a_card_deals_value", _lang=lang, n=f"{len(D.read_deals()):,}") in html
    assert t("a_g_match", _lang=lang, n=f"{total - int(it('a1_mismatch')):,}", total=f"{total:,}") in html
    assert t("a_g_ho_title", _lang=lang, n=it("ho_n")) in html
    for k in ("ho_n0_mae", "ho_p_mae"):
        assert ">" + t("a_bp", _lang=lang, v=it(k)) + "<" in html
    assert len(at.main.get("page_link")) == 4  # the four tiles (the sidebar menu has its own page links, U2-2 D5)


@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("page", PAGES)
def test_no_private_paths_on_screen(page, lang, data_env):
    """U1 (fixes U1-1): no private report paths or commit hashes on screen; links go to the public VALIDATION document."""
    at = run_page(page, lang)
    html = " ".join(m.value for m in at.markdown) + " ".join(c.value for c in at.caption)
    assert "reports/" not in html and ".md (" not in html


def test_validation_cards_and_links(monkeypatch):
    """④ cards: n / total from the report cells; detail links point to VALIDATION section anchors in the current language."""
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    from app.i18n import t

    for lang, doc in (("ko", "docs/VALIDATION_ko.md#"), ("en", "docs/VALIDATION_en.md#")):
        at = run_page("views/validation.py", lang)
        html = " ".join(m.value for m in at.markdown)
        for anchor in ("a_anchor_bond", "a_anchor_mtm", "a_anchor_model", "a_anchor_out"):
            assert doc + t(anchor, _lang=lang) in html
        assert html.count('class="kpd-card"') == 4


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_comps_chart_and_number_formats(lang, data_env):
    """② has one chart (altair, no wheel zoom, x from 0 to the longest shown tenor rounded up + 1 year, at least 5 (fixes
    U4-4), legend below); tenor / coupon / yield / spread stay numeric (header sort by value, fixes R3-10); no 'None' /
    'nan' text anywhere."""
    import math

    import json

    from app.i18n import t

    at = run_page("views/comps.py", lang)
    assert not at.exception
    charts = at.get("vega_lite_chart")
    assert len(charts) == 1
    spec = json.loads(charts[0].proto.spec)
    assert "params" not in spec  # no selection / zoom-pan interaction
    xs = [r["x"] for r in _chart_rows(at)]
    assert spec["encoding"]["x"]["scale"]["domain"] == [0, max(5, math.ceil(max(xs)) + 1)]
    # legend (fixes U1-2 B6): not drawn by the chart but as an HTML list under it, with the chart's own colour range
    assert spec["encoding"]["color"].get("legend", "absent") is None
    rng = spec["encoding"]["color"]["scale"]
    html = " ".join(m.value for m in at.markdown)
    assert 'class="kpd-legend"' in html
    for label, colour in zip(rng["domain"], rng["range"]):
        assert colour in html and label in html
    df = at.dataframe[0].value
    assert pd.api.types.is_float_dtype(df[t("a_col_spread", _lang=lang)])
    for col, nd in (("a_col_tenor", 2), ("a_col_coupon", 3), ("a_col_yield", 3)):
        vals = df[t(col, _lang=lang)].tolist()
        assert len({len(v) for v in vals}) <= 1, col  # equal width -> string sort = numeric sort
        for v in vals:
            assert v.strip() == "–" or re.fullmatch(rf"\d+\.\d{{{nd}}}", v.strip()), (col, v)
    text = df.drop(columns=[t("a_col_source", _lang=lang)])
    assert not any(c.strip() in ("None", "nan", "NaN", "<NA>", "NaT") for c in text.map(str).to_numpy().ravel().tolist())


def _chart_rows(at, i: int = 0) -> list[dict]:
    """Rows a Vega-Lite chart sends to the browser (its named Arrow data set)."""
    import pyarrow as pa

    ds = at.get("vega_lite_chart")[i].proto.datasets[0]
    return pa.ipc.open_stream(ds.data.data).read_all().to_pandas().to_dict("records")


def test_comps_chart_axis_follows_filters_and_colors_by_type(monkeypatch):
    """U4-4: the x-axis end follows the filtered deals (fixture: 10-year deal -> 11; with the 30-year hybrid on -> 31;
    only short deals -> the 5-year minimum); one issuer type has the same colour and legend place in Korean and English."""
    import json

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    from app.i18n import t

    dom = lambda a: json.loads(a.get("vega_lite_chart")[0].proto.spec)["encoding"]["x"]["scale"]["domain"]  # noqa: E731
    at = run_page("views/comps.py", "en")
    assert dom(at) == [0, 11]
    at.multiselect(key="comps_nature_en").set_value(["senior", "sub_hybrid"]).run()
    assert dom(at) == [0, 31]
    at.multiselect(key="comps_nature_en").set_value(["senior"]).run()
    at.multiselect(key="comps_bucket_en").set_value(["a_tb_0_3"]).run()
    assert dom(at) == [0, 5]
    scales = {}
    for lang in ("ko", "en"):
        a = run_page("views/comps.py", lang)
        sc = json.loads(a.get("vega_lite_chart")[0].proto.spec)["encoding"]["color"]["scale"]
        scales[lang] = sc
    assert scales["ko"]["range"] == scales["en"]["range"]  # same colours in the same legend order
    codes = ["policy", "bank", "zz_new_type"]  # fixture default view: types in keys.ISSUER_TYPES order, unknown last
    assert scales["en"]["domain"] == [t(f"a_type_{c}", _lang="en") if c != "zz_new_type" else c for c in codes]
    assert scales["ko"]["domain"] == [t(f"a_type_{c}", _lang="ko") if c != "zz_new_type" else c for c in codes]


def test_sortable_text_col_dash_and_numeric_order():
    """Empty -> '–'; equal-width text sorts like the numbers (ASCII space < digits; the browser collation was checked for
    en / ko / de / ja in R3-10)."""
    from app.lib import ui

    col = ui.sortable_text_col([4.125, None, 12.0, 0.5, 10.25], 3)
    assert [c.strip() for c in col] == ["4.125", "–", "12.000", "0.500", "10.250"]
    assert len({len(c) for c in col}) == 1
    nums = [c for c in col if c.strip() != "–"]
    assert sorted(nums) == sorted(nums, key=float)


def test_calculator_display_decimals(monkeypatch):
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page("views/calculator.py", "en")
    rows = dict(zip(at.dataframe[0].value.iloc[:, 0], at.dataframe[0].value.iloc[:, 1]))
    assert re.fullmatch(r"[\d,]+\.\d{4}", rows["Clean price (per 100 face)"])
    assert re.fullmatch(r"\d+\.\d{3}", rows["Yield (%)"])
    assert re.fullmatch(r"-?\d+\.\d{1}", rows["G-spread (bp)"]) and re.fullmatch(r"-?\d+\.\d{1}", rows["Z-spread (bp)"])
    assert re.fullmatch(r"[\d,]+\.\d{2}", rows["Settlement amount (for the face amount)"]) and "," in rows[
        "Settlement amount (for the face amount)"]


# ---------------------------------------------------------------- U1b (config/public.yaml fixes U1-2)

def test_fair_comps_dots_and_table(monkeypatch):
    """③ comparable deals (fixes U1-2 A): one hollow dot and one table row per listed deal, values from deals.csv, blank issue
    date shown as '–'; the axis covers the range, the point and the dots of this issuer with a margin (fixes U4-9: fixture
    66.6-122.2 -> 50-140bp); each dot has a hover box (fixes U4-4); EN screen uses English issuer names."""
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    from app.i18n import t

    for lang in ("ko", "en"):
        at = run_page("views/fair_spread.py", lang)  # default: first issuer by name = zz_fake_a, tenor 3 (3 listed deals)
        assert not at.exception
        html = " ".join(m.value for m in at.markdown)
        assert html.count('class="kpd-dot"') == 3
        assert t("a_fair_comps_title", _lang=lang) in html and html.count("<tr>") == 1 + 3
        name = "Fake Issuer F" if lang == "en" else "가상발행사 F"
        src = t("a_src_news", _lang=lang)
        assert t("a_fair_dot_tip", _lang=lang, issuer=name, date="–", tenor="5.00", v="66.6", src=src) in html  # dot name
        assert html.count('class="kpd-tip') == 3 and "title=" not in html  # page-drawn hover box, no browser tooltip
        for line in (t("a_fair_tip_issued", _lang=lang, date="–"), t("a_fair_tip_tenor", _lang=lang, v="5.00"),
                     t("a_fair_tip_spread", _lang=lang, v="66.6"), t("a_fair_tip_source", _lang=lang, src=src)):
            assert "<span>" + line + "</span>" in html
        assert html.count(t("a_fair_level", _lang=lang) + ":") == 1  # comparison group written once (fixes U4-9)
        for v in ("111.1", "66.6"):
            assert ">" + v + "<" in html
        # coupon-based spread (fixture deal a2) carries the mark and the note (audit A11-3)
        assert ">99.9" + t("a_fair_coupon_mark", _lang=lang) + "<" in html and t("a_fair_coupon_note", _lang=lang) in html
        assert ">50<" in html and t("a_bp", _lang=lang, v="140") in html  # axis 50..140bp (fixes U4-9)
        assert html.count('href="https://example.com/fake/') == 3  # source badges link to deals.csv source_url
        if lang == "en":
            assert not HANGUL.search(re.sub(r"<[^>]+>", " ", html))


def test_fair_comps_file_missing_hides_dots(monkeypatch, tmp_path):
    """Without fair_spread_comps.csv the page still runs: range bar without dots, no table, the old legend line."""
    import shutil

    d = tmp_path / "data"
    shutil.copytree(FIX / "data", d)
    (d / "fair_spread_comps.csv").unlink()
    monkeypatch.setenv("KPD_APP_DATA", str(d))
    from app.i18n import t

    at = run_page("views/fair_spread.py", "en")
    assert not at.exception
    html = " ".join(m.value for m in at.markdown)
    assert "kpd-dot" not in html and t("a_fair_comps_title", _lang="en") not in html
    assert t("a_fair_bar_legend", _lang="en") in html


def test_fair_comps_snapshot_rules():
    """The four pre-registered tests of the published list (fixes U1-2 A), on the real snapshot (public bundle / CI):
    every key is a deals.csv row, median of the listed spreads = point, count = n_comps (the chip), key columns only."""
    import statistics

    if not all((SNAP / f).is_file() for f in SNAP_FILES + ("fair_spread_comps.csv",)):
        pytest.skip("real snapshot not present (private repository)")
    comps = pd.read_csv(SNAP / "fair_spread_comps.csv", dtype=str)
    deals = pd.read_csv(SNAP / "deals.csv", dtype={"deal_key": str})
    fair = pd.read_csv(SNAP / "fair_spread.csv")
    assert list(comps.columns) == ["issuer_id", "tenor_years", "deal_key"]
    spread = dict(zip(deals["deal_key"], deals["rep_spread_bp"].astype(float)))
    groups = {(i, int(tn)): g["deal_key"].tolist() for (i, tn), g in comps.groupby(["issuer_id", "tenor_years"])}
    assert set(groups) <= set(zip(fair["issuer_id"], fair["tenor_years"].astype(int)))
    for r in fair.to_dict("records"):
        keys = groups.get((r["issuer_id"], int(r["tenor_years"])), [])
        assert keys and all(k in spread for k in keys), r["issuer_id"]
        assert len(keys) == int(r["n_comps"])
        assert abs(statistics.median(spread[k] for k in keys) - float(r["point_bp"])) <= 0.01 + 1e-9


def test_source_kind_and_dot_lanes():
    from app.lib import look, ui

    assert ui.source_kind("https://www.sec.gov/Archives/x") == "sec"
    assert ui.source_kind("https://dart.fss.or.kr/dsaf001/main.do?rcpNo=1") == "dart"
    assert ui.source_kind("https://news.example.com/a") == "news"
    assert ui.source_kind(None) is None and ui.source_kind(float("nan")) is None and ui.source_kind(pd.NA) is None
    assert ui.source_kind("") is None
    # overlapping dots take other lanes; distant dots stay on the axis lane; the order of the input is kept
    assert look.dot_lanes([50.0, 50.5, 51.0, 90.0]) == [0, -1, 1, 0]
    assert look.dot_lanes([10.0, 10.0, 10.0, 10.0, 10.0, 10.0]) == [0, -1, 1, -2, 2, 0]
    assert look.dot_lanes([]) == []


def test_language_switch_keeps_selection(monkeypatch):
    """A9-R17 / fixes U1-2 C: switching KO <-> EN keeps ③ issuer and tenor, ② filters and ① choices (as ids)."""
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page("views/fair_spread.py", "ko")
    at.selectbox(key="fair_issuer_ko").set_value("zz_fake_b").run()
    at.selectbox(key="fair_tenor").set_value(7.0).run()
    html_ko = " ".join(m.value for m in at.markdown)
    at.radio(key="lang").set_value("en").run()
    assert at.selectbox(key="fair_issuer_en").value == "zz_fake_b" and at.selectbox(key="fair_tenor").value == 7.0
    html_en = " ".join(m.value for m in at.markdown)
    assert ">222.2 bp<" in html_ko and ">222.2 bp<" in html_en
    at.radio(key="lang").set_value("ko").run()
    assert at.selectbox(key="fair_issuer_ko").value == "zz_fake_b"

    at = run_page("views/comps.py", "en")
    at.multiselect(key="comps_tier_en").set_value(["A"]).run()
    at.multiselect(key="comps_nature_en").set_value(["senior", "guaranteed"]).run()
    n_en = len(at.dataframe[0].value)
    at.radio(key="lang").set_value("ko").run()
    assert at.multiselect(key="comps_tier_ko").value == ["A"]
    assert at.multiselect(key="comps_nature_ko").value == ["senior", "guaranteed"]
    assert len(at.dataframe[0].value) == n_en == 2

    at = run_page("views/calculator.py", "ko")
    at.radio(key="calc_mode_ko").set_value("price").run()
    at.radio(key="lang").set_value("en").run()
    assert at.radio(key="calc_mode_en").value == "price"


def _scorecard_copy(tmp_path, changes: dict):
    import json
    import shutil

    d = tmp_path / "data"
    shutil.copytree(FIX / "data", d)
    p = d / "scorecard.json"
    sc = json.loads(p.read_text(encoding="utf-8"))
    for k, v in changes.items():
        sc["items"][k]["value"] = v
    p.write_text(json.dumps(sc, ensure_ascii=False), encoding="utf-8")
    return d


@pytest.mark.parametrize("bad", [False, True])
def test_validation_status_follows_values(bad, monkeypatch, tmp_path):
    """fixes U1-2 B5 (A10-R3): the three check cards show the green check + green bar only when nothing mismatched;
    with a mismatch (synthetic scorecard) the grey info icon + grey bar. The fair-spread card is always the info icon."""
    changes = {"a1_mismatch": "1", "a3_hand": "10/11", "r3_mismatch": "1"} if bad else {}
    monkeypatch.setenv("KPD_APP_DATA", str(_scorecard_copy(tmp_path, changes)))
    from app.i18n import t

    at = run_page("views/validation.py", "en")
    assert not at.exception
    html = " ".join(m.value for m in at.markdown)
    n_pass = html.count('aria-label="' + t("a_ico_pass", _lang="en") + '"')
    n_info = html.count('aria-label="' + t("a_ico_info", _lang="en") + '"')
    assert (n_pass, n_info) == ((0, 4) if bad else (3, 1))
    assert html.count("kpd-fill-pass") == (0 if bad else 3)
    assert html.count("kpd-fill-base") == (3 if bad else 0) + 1  # + the baseline bar of the fair-spread card


def test_validation_layout_links_and_notes(monkeypatch):
    """fixes U1-2 B1-B3: four cards in the two-column grid, one 'details' link per card (none under the title), the
    public-mode sentence with its 95% interval below the cards as a grey note (not inside the card)."""
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    from app.i18n import t

    at = run_page("views/validation.py", "ko")
    html = " ".join(m.value for m in at.markdown)
    assert html.count(">" + t("a_more", _lang="ko") + "<") == 4
    assert 'class="kpd-grid2"' in html
    assert "95%" not in html  # the interval sentence is no longer inside a card
    assert any("95%" in c.value and "단순 기준선" in c.value for c in at.caption)  # N0 renamed on screen (fixes U4-2)


def test_grid2_never_three_columns():
    """B1: the two-column grid's minimum column width is at least 40% of the row, so a third column cannot fit."""
    from app.lib import look

    rule = ";".join(look.CSS[".kpd-grid2"])
    assert "minmax(max(min(100%,340px),40%),1fr)" in rule


def test_snapshot_numbers_are_numeric():
    """Audit A11-1: spreads, ranges and yields are read as numbers (a comment inside the NUMERIC set once turned six
    columns into text, which moved the ③ axis end when the comps file is missing)."""
    from app.lib import data as D

    for name in ("tenor_years", "coupon_pct", "reoffer_yield_pct", "rep_spread_bp", "yield_pct", "point_bp", "low_bp",
                 "high_bp", "level", "n_comps", "range_n"):
        assert name in D.NUMERIC
    fair = D.read_fair(FIX / "data")
    deals = D.read_deals(FIX / "data")
    for df, cols in ((fair, ("point_bp", "low_bp", "high_bp", "n_comps")), (deals, ("rep_spread_bp", "reoffer_yield_pct"))):
        for c in cols:
            assert pd.api.types.is_numeric_dtype(df[c]), c


# ---------------------------------------------------------------- U2 (config/public.yaml fixes U2-1)
def _cf_inputs(n: int = 20, seed: int = 20261127):
    """Default calculator inputs + n random ones (all three conventions, off-cycle maturities, yields -1..15%)."""
    import random
    from datetime import timedelta

    from app.lib.calc import defaults
    from src.bond.daycount import add_months
    from src.bond.pricing import CONVENTIONS

    d = defaults(date(2026, 11, 25))
    out = [(d["conv"], d["coupon"], d["issue"], d["maturity"], d["settle"], d["yield_pct"])]
    rng = random.Random(seed)
    for _ in range(n):
        issue = date(2015, 1, 1) + timedelta(days=rng.randrange(0, 4000))
        # off-cycle maturities give short first periods
        maturity = add_months(issue, rng.choice([12, 24, 36, 60, 84, 120, 360])) + timedelta(days=rng.randrange(0, 40))
        settle = issue + timedelta(days=rng.randrange(0, (maturity - issue).days))
        out.append((rng.choice(list(CONVENTIONS)), round(rng.uniform(0, 9), 3), issue, maturity, settle,
                    round(rng.uniform(-1, 15), 4)))
    return out


@pytest.mark.parametrize("case", range(21))
def test_cash_flow_chart_matches_engine(case):
    """① chart (fixes U2-1 A): present value of the chart's flows at the engine yield = engine dirty price (1e-8, per 100
    face); number of payments = engine schedule after settlement; coupon + principal = total; principal 100 once."""
    from app.lib.calc import calculate, cash_flow_rows
    from src.bond.pricing import CONVENTIONS, Bond, schedule

    conv, cpn, issue, mat, settle, y = _cf_inputs()[case]
    r = calculate(conv, cpn, issue, mat, settle, 100.0, yield_pct=y)
    rows = cash_flow_rows(conv, cpn, issue, mat, settle)
    f, dc = CONVENTIONS[conv]
    pv = sum(x["total"] / (1 + y / 100 / f) ** x["periods"] for x in rows)
    assert abs(pv - r["dirty"]) <= 1e-8
    assert len(rows) == len([p for _, p in schedule(Bond(cpn, issue, mat, f, dc)) if p > settle])
    assert all(abs(x["coupon"] + x["principal"] - x["total"]) <= 1e-12 for x in rows)
    assert [x["principal"] for x in rows].count(100.0) == 1 and rows[-1]["principal"] == 100.0 and rows[-1]["date"] == mat


def _cards(at) -> dict[str, str]:
    """① number cards: label -> value text, read from the card grid HTML."""
    html = next(m.value for m in at.markdown if "kpd-grid6" in m.value)
    labels = re.findall(r'<div class="kpd-head"><span class="kpd-ico-sm">.*?</span><span>(.*?)</span></div>', html)
    values = re.findall(r'<div class="kpd-stat-v">(.*?)</div>', html)
    return dict(zip(labels, values))


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_calculator_cards_equal_table(lang, data_env):
    """① six cards show exactly the results-table texts (fixes U2-1 A); the table row height is fixed so the page can size
    the table to its rows (no inner scroll); non-USD -> spread cards '–'."""
    from app.i18n import t

    at = run_page("views/calculator.py", lang)
    assert not at.exception
    cards = _cards(at)
    tbl = at.dataframe[0].value
    table = dict(zip(tbl[t("a_col_item", _lang=lang)], tbl[t("a_col_value", _lang=lang)]))
    pairs = [("a_card_clean", "a_res_clean"), ("a_card_yield", "a_res_yield"), ("a_card_mod", "a_res_mod"),
             ("a_card_dv01", "a_res_dv01"), ("a_card_g", "a_res_g"), ("a_card_z", "a_res_z")]
    assert len(cards) == 6
    for card, row in pairs:
        assert cards[t(card, _lang=lang)] == table[t(row, _lang=lang)]
    assert at.dataframe[0].proto.row_height == 35
    at.selectbox(key=f"calc_conv_{lang}").set_value("EUR").run()
    c = _cards(at)
    assert c[t("a_card_g", _lang=lang)] == t("a_na") == c[t("a_card_z", _lang=lang)]


def test_calculator_chart_hover_fields(monkeypatch):
    """① chart hover: payment date, coupon, principal, total (fixes U2-1 A)."""
    import json

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page("views/calculator.py", "en")
    spec = json.loads(at.get("vega_lite_chart")[0].proto.spec)
    assert [x["title"] for x in spec["encoding"]["tooltip"]] == ["Payment date", "Coupon", "Principal", "Total"]


def _src_display(at) -> list[str]:
    """Shown text of the ② table's source column (the Styler display values, i.e. what the browser draws)."""
    import pyarrow as pa

    from app.i18n import t

    ad = at.dataframe[0].proto.arrow_data
    disp = pa.ipc.open_stream(ad.styler.display_values).read_all().to_pandas()
    col = list(at.dataframe[0].value.columns).index(t("a_col_source", _lang="en"))
    return disp.iloc[:, col].tolist()


def test_comps_filter_box_reset_columns_and_badges(monkeypatch):
    """② (fixes U2-1 B): count line, summary labels on the filter buttons, reset to the defaults, source badge text right
    after the issuer (same rule as ③), base columns and the 'More columns' switch, chart hover fields."""
    import json

    from app.i18n import t
    from app.lib import ui

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page("views/comps.py", "en")
    pops = [p.proto.popover.label for p in at.get("popover")]
    assert pops[:3] == ["Bond type: Senior unsecured", "Issuer type: All", "Sample tier: A +2"]
    assert any(">4 deals match the filters<" in m.value for m in at.markdown)
    order = list(at.dataframe[0].proto.column_order)
    assert order == ["Issuer", "Source", "Bond type", "Type", "Issue date", "Tenor (years)", "Representative spread (bp)",
                     "Spread basis", "Sample tier"]
    df = at.dataframe[0].value
    want = [t(ui.SOURCE_KEYS[k], _lang="en") if (k := ui.source_kind(u)) else t("a_na") for u in df["Source"]]
    assert _src_display(at) == want and "Press" in want  # fixture URLs are example.com pages -> press
    at.toggle(key="comps_more_cols").set_value(True).run()
    assert list(at.dataframe[0].proto.column_order)[9:] == ["Currency", "Coupon (%)", "Reoffer yield (%)", "Maturity",
                                                            "Rating bucket"]
    at.multiselect(key="comps_tier_en").set_value(["A", "B", "S", "C"]).run()
    at.multiselect(key="comps_nature_en").set_value(["senior", "guaranteed"]).run()
    labels = [p.proto.popover.label for p in at.get("popover")]
    assert labels[:3] == ["Bond type: Senior unsecured +1", "Issuer type: All", "Sample tier: All"]
    assert len(at.dataframe[0].value) != 4
    at.button(key="comps_reset").click().run()
    assert len(at.dataframe[0].value) == 4
    assert at.multiselect(key="comps_tier_en").value == ["A", "S", "B"]  # display order A -> S -> B -> C (fixes U4-3)
    assert [p.proto.popover.label for p in at.get("popover")][2] == "Sample tier: A +2"
    spec = json.loads(at.get("vega_lite_chart")[0].proto.spec)
    assert [x["title"] for x in spec["encoding"]["tooltip"]] == ["Issuer", "Issue date", "Tenor (years)",
                                                                  "Representative spread (bp)", "Spread basis", "Sample tier"]


def test_source_label_rule_shared_by_comps_and_fair():
    """One badge rule for ② and ③: sec.gov -> SEC, dart.fss.or.kr -> DART, other web page -> press, else '–'."""
    from app.i18n import t
    from app.lib import ui

    assert ui.source_label("https://www.sec.gov/Archives/x.htm") == t("a_src_sec")
    assert ui.source_label("https://dart.fss.or.kr/dsaf001/main.do?rcpNo=1") == t("a_src_dart")
    assert ui.source_label("https://m.thebell.co.kr/a") == t("a_src_news")
    assert ui.source_label(None) == ui.source_label(float("nan")) == ui.source_label("") == t("a_na")
    assert ">SEC</a>" in ui.source_badge("https://www.sec.gov/x") and ui.source_badge(None) == t("a_na")
    src = (ROOT / "app" / "views" / "fair_spread.py").read_text(encoding="utf-8")
    assert "ui.source_badge(" in src and "a_src_" not in src  # ③ no longer has its own label table


@pytest.mark.parametrize("q,want", [("en", "en"), ("ko", "ko"), ("xx", "ko"), (" EN ", "en"), (None, "ko")])
@pytest.mark.parametrize("page", PAGES)
def test_lang_from_address(page, q, want, monkeypatch):
    """?lang= (fixes U2-1 C): each page opens in the address language (wrong value -> Korean) and the address then holds
    the current language.

    Audit A12-1: AppTest's switch_page before the first run looks the page up by file name, and the app registers
    views/fair_spread.py under the url path 'fair-spread', so the earlier version silently ran the home page for ③.
    The address is read by the common entry script on the session's first run whatever the page, so the test now runs
    once (address read), then switches to the page, and checks the page's own title in the expected language."""
    from streamlit.testing.v1 import AppTest

    from app.i18n import t

    titles = dict(zip(PAGES, ("a_home_title", "a_calc_title", "a_comps_title", "a_fair_title", "a_val_title")))
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = AppTest.from_file(str(ROOT / "app" / "Home.py"), default_timeout=120)
    if q is not None:
        at.query_params["lang"] = q
    at.run()
    if page != PAGES[0]:
        at.switch_page(page)
        at.run()
    assert not at.exception
    assert [x.value for x in at.title] == [t(titles[page], _lang=want)]  # the page itself, in the expected language
    assert at.session_state["lang"] == want
    assert at.query_params.get("lang") == want
    assert t("a_disclaimer", _lang=want) in visible_text(at)


def test_lang_address_follows_switch_and_page(monkeypatch):
    """Switching the language rewrites ?lang=; a page switch keeps the language and the address value."""
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = AppTest.from_file(str(ROOT / "app" / "Home.py"), default_timeout=120)
    at.query_params["lang"] = "en"
    at.switch_page("views/comps.py")
    at.run()
    at.multiselect(key="comps_tier_en").set_value(["A"]).run()
    at.radio(key="lang").set_value("ko").run()
    assert at.query_params.get("lang") == "ko" and at.multiselect(key="comps_tier_ko").value == ["A"]  # U1-2 C kept
    at.switch_page("views/fair_spread.py")
    at.run()
    assert at.session_state["lang"] == "ko" and at.query_params.get("lang") == "ko"
    at.radio(key="lang").set_value("en").run()
    assert at.query_params.get("lang") == "en"


def test_fair_intro_says_priced():
    """U1b-D3: the ③ intro names the engine's window (priced in the 18 months), both languages."""
    from app.i18n import t

    assert "가격이 정해진" in t("a_fair_intro", _lang="ko") and "발행된" not in t("a_fair_intro", _lang="ko")
    assert "가격 결정일 기준" in t("a_fair_comps_note", _lang="ko") and "(by pricing date)" in t("a_fair_comps_note", _lang="en")
    assert "priced in the 18 months" in t("a_fair_intro", _lang="en")


def _cf_spec(at) -> dict:
    import json

    return json.loads(at.get("vega_lite_chart")[0].proto.spec)


def _cf_rows(at) -> list[dict]:
    """Rows the ① chart sends to the browser (the named Arrow data set of the Vega-Lite element)."""
    import pyarrow as pa

    ds = at.get("vega_lite_chart")[0].proto.datasets[0]
    return pa.ipc.open_stream(ds.data.data).read_all().to_pandas().to_dict("records")


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_cash_flow_chart_views_and_hover_date(lang, monkeypatch):
    """① chart (fixes U2-2 A): the hover date is its own text field, not the temporal axis field (Vega-Lite parses a temporal
    field to a date for the whole data set, which showed milliseconds); default view = coupon bars only with the principal
    line above; 'Include principal' stacks it again; the x domain leaves room before the first and after the last date."""
    import pandas as pd

    from app.i18n import t
    from app.lib.calc import cash_flow_rows, defaults

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page("views/calculator.py", lang)
    assert not at.exception
    spec = _cf_spec(at)
    enc = spec["encoding"]
    assert enc["x"]["field"] == "d" and enc["x"]["type"] == "temporal"
    assert enc["tooltip"][0]["field"] == "dt" and enc["tooltip"][0]["type"] == "nominal"
    assert [x["title"] for x in enc["tooltip"]] == [t(k, _lang=lang) for k in ("a_cf_date", "a_cf_coupon", "a_cf_principal",
                                                                               "a_cf_total")]
    rows = _cf_rows(at)
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["dt"]) for r in rows) and all(r["dt"] == r["d"] for r in rows)
    assert {r["part"] for r in rows} == {t("a_cf_coupon", _lang=lang)}  # default: coupons only
    from app.lib import data as D

    asof = date.fromisoformat(D.asof())
    d = defaults(asof)
    flows = cash_flow_rows(d["conv"], d["coupon"], d["issue"], d["maturity"], d["settle"])
    assert len(rows) == len(flows)
    line = t("a_cf_principal_line", _lang=lang, v="100.0000", d=d["maturity"].isoformat())
    assert line in [m.value for m in at.markdown]
    lo, hi = (pd.Timestamp(year=x["year"], month=x["month"], day=x["date"]).date() for x in enc["x"]["scale"]["domain"])
    assert lo < flows[0]["date"] and hi > flows[-1]["date"]
    at.toggle(key="calc_cf_principal").set_value(True).run()
    rows2 = _cf_rows(at)
    parts = [r["part"] for r in rows2]
    assert parts.count(t("a_cf_principal", _lang=lang)) == 1 and parts.count(t("a_cf_coupon", _lang=lang)) == len(flows)
    assert line in [m.value for m in at.markdown]


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_menu_and_open_links_carry_lang(lang, monkeypatch):
    """U2-2 D5: the sidebar menu (Home through the hidden /home page) and the home 'Open' links pass ?lang=<current>.
    AppTest cannot open a function page, so '/home -> home page in the address language' is checked in the real browser
    (scripts/u2b_browser_checks.py: new tab from the menu on ①)."""
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page(PAGES[0], lang)
    side = at.sidebar.get("page_link")
    main = at.main.get("page_link")
    assert [p.proto.page for p in side] == ["home", "calculator", "comps", "fair-spread", "validation"]
    assert all(p.proto.query_string == f"lang={lang}" for p in side + main) and len(main) == 4


def test_readme_app_links_have_lang():
    """U2-2 D1: the Korean README links the app with ?lang=ko, the English one with ?lang=en."""
    ko = (ROOT / "docs" / "public" / "README.md") if (ROOT / "docs" / "public").exists() else ROOT / "README.md"
    en = ko.with_name("README_en.md")
    links = lambda p: re.findall(r"\]\((https://kp-desk\.streamlit\.app[^)]*)\)", p.read_text(encoding="utf-8"))  # noqa: E731
    assert links(ko) and all(u.endswith("/?lang=ko") for u in links(ko))
    assert links(en) and all(u.endswith("/?lang=en") for u in links(en))


def test_language_handover_across_switch_page(monkeypatch):
    """U2-2a: a st.switch_page from the script (the hidden /home page) reset the language toggle to Korean in the browser;
    switch_keep_lang hands the language over in a plain session key that init_lang reads once on the next run."""
    from streamlit.testing.v1 import AppTest

    from app.i18n import HANDOVER_KEY

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = AppTest.from_file(str(ROOT / "app" / "Home.py"), default_timeout=120)
    at.session_state[HANDOVER_KEY] = "en"
    at.run()
    assert not at.exception and at.session_state["lang"] == "en" and at.query_params.get("lang") == "en"
    assert HANDOVER_KEY not in at.session_state  # read once
    src = (ROOT / "app" / "Home.py").read_text(encoding="utf-8")
    assert "switch_keep_lang(pages[0])" in src and "st.switch_page(" not in src


def test_readme_usage_gif():
    """U3-1 D: each README shows the usage GIF of its language, and the GIF exists (private repo: docs/public/,
    bundle: docs/)."""
    pub = ROOT / "docs" / "public"
    ko = (pub / "README.md") if pub.exists() else ROOT / "README.md"
    for lang, readme in (("ko", ko), ("en", ko.with_name("README_en.md"))):
        assert f"](docs/usage_{lang}.gif)" in readme.read_text(encoding="utf-8")
        assert (pub / f"usage_{lang}.gif").is_file() or (ROOT / "docs" / f"usage_{lang}.gif").is_file()


def test_logo_svg():
    """U3-1 A: the small logo is one standalone SVG (namespace, accent square, lines only - no font text), used as the tab
    icon (Streamlit turns an SVG string into a data address) and 24px next to the app name in the sidebar."""
    from app.lib import look

    s = look.logo(64)
    assert s.startswith("<svg") and look.SVG_NS in s and look.ACCENT in s and "<text" not in s
    assert 'width="24"' in look.brand("x") and "kpd-brand" in look.brand("x")


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_sidebar_brand(lang):
    """U3-1 A: the sidebar starts with the logo + app name (same text in both languages, from the glossary key)."""
    at = run_page(PAGES[0], lang)
    md = [m.value for m in at.sidebar.markdown]
    assert md and "kpd-brand" in md[0] and "<svg" in md[0] and "KP Desk" in md[0]


def test_phone_tap_target_css():
    """U3-1 C: the 40px tap-target rules apply on phone widths only (one media block at the end of the style sheet)."""
    from app.lib import look

    css = look.css()
    head, _, phone = css.partition(look.PHONE_MEDIA + "{")
    assert phone and "min-height:40px" in phone and "min-height:40px" not in head
    assert "[data-testid=stExpandSidebarButton]{min-width:40px;min-height:40px}" in phone


# ---------------------------------------------------------------- U4 (config/public.yaml fixes U4-1 ~ U4-9)
U4_BANNED = ("independently verified", "독립 검증", "N0", "I4", "MasterCheck")  # W1 / W2 words that must not be on screen


def test_u4_no_internal_codes_in_screen_strings():
    """U4-1 / U4-2: no screen string (KO or EN) holds the old honesty wording or an internal code; the README files neither."""
    import json

    table = json.loads((ROOT / "app" / "i18n_strings.json").read_text(encoding="utf-8"))["strings"]
    hits = [(k, lang, w) for k, v in table.items() for lang in ("ko", "en") for w in U4_BANNED if w in v[lang]]
    assert hits == []
    pub = ROOT / "docs" / "public"
    ko = (pub / "README.md") if pub.exists() else ROOT / "README.md"
    for p in (ko, ko.with_name("README_en.md")):
        text = p.read_text(encoding="utf-8")
        assert [w for w in U4_BANNED if w in text] == [], p.name
        assert "**\"What spread" not in text and "**\"이 발행사는" not in text  # W7: no bold question


@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("page", PAGES)
def test_u4_screens_show_no_internal_codes(page, lang, data_env):
    """U4-2 on the rendered pages (text, markdown HTML, captions, table headers)."""
    at = run_page(page, lang)
    shown = visible_text(at) + " ".join(m.value for m in at.sidebar.markdown)
    assert [w for w in U4_BANNED if re.search(rf"(?<![A-Za-z0-9]){re.escape(w)}(?![A-Za-z0-9])", shown)] == []


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_u4_footer_lines_and_links(lang, monkeypatch):
    """U4-1 / U4-6 / U4-8: footer = three stacked lines (disclaimer, built with + documents, other project with the KVI app
    and GitHub links in a new tab); no e-mail address."""
    from app.i18n import t
    from app.lib import ui

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page(PAGES[0], lang)
    foot = next(m.value for m in at.markdown if 'class="kpd-foot"' in m.value)
    assert foot.count("<span>") >= 3 and t("a_built_with", _lang=lang) in foot
    assert f'href="{ui.KVI_URL}" target="_blank"' in foot and f'href="{ui.AUTHOR_URL}" target="_blank"' in foot
    assert ">" + t("a_foot_kvi", _lang=lang) + "</a>" in foot and ">GitHub</a>" in foot
    assert "@" not in foot and "{kvi}" not in foot and "{gh}" not in foot
    assert t("a_built_with", _lang="en") == "Built with Claude Code; results cross-checked by separate automated reviews."
    from app.lib import look

    assert "flex-direction:column" in ";".join(look.CSS[".kpd-foot"])


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_u4_home_tiles_have_no_numbers(lang, monkeypatch):
    """U4-5: home card titles without ①-④ (the sidebar menu keeps them)."""
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page(PAGES[0], lang)
    tiles = [m.value for m in at.main.markdown if "kpd-preview" in m.value]
    assert len(tiles) == 4 and not any(re.search("[①②③④]", x) for x in tiles)
    assert any("①" in p.proto.label for p in at.sidebar.get("page_link"))


@pytest.mark.parametrize("lang,first,last", [("ko", "1개월", "30년"), ("en", "1 Mo", "30 Yr")])
def test_u4_curve_table_names_and_height(lang, first, last, data_env):
    """U4-8: curve tenor names follow the language (snapshot text untouched) and the table shows every row."""
    from app.i18n import t

    at = run_page("views/calculator.py", lang)  # fixture and (in the bundle) the real snapshot: both 1 month .. 30 years
    tbl = at.dataframe[1]
    names = tbl.value[t("a_curve_tenor", _lang=lang)].tolist()
    assert names[0] == first and names[-1] == last and "Month" not in " ".join(names)
    if lang == "en" and "1.5 Mo" in names:  # real snapshot: US Treasury column '1.5 Month' shown as '1.5 Mo'
        assert names[:3] == ["1 Mo", "1.5 Mo", "2 Mo"]
    # height is not in the element proto under AppTest: fixed row height + the page's own sizing line (as for the results
    # table, U2-1 A); the browser check confirms no inner scroll
    assert tbl.proto.row_height == 35
    src = (ROOT / "app" / "views" / "calculator.py").read_text(encoding="utf-8")
    assert "row_height=ROW_PX, height=(len(curve_df) + 1) * ROW_PX + 3)" in src



def test_u4_cash_flow_ticks(monkeypatch):
    """U4-9: date ticks once a year on the maturity's month and day (thinned to at most 8), every tick a payment date."""
    import json

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page("views/calculator.py", "en")
    for mat in (date(2031, 11, 25), date(2056, 11, 25)):  # 5 years: yearly ticks; 30 years: every 5th year
        at.date_input(key="calc_maturity").set_value(mat).run()
        enc = json.loads(at.get("vega_lite_chart")[0].proto.spec)["encoding"]
        ticks = [date(v["year"], v["month"], v["date"]) for v in enc["x"]["axis"]["values"]]
        pay = {date.fromisoformat(r["dt"]) for r in _chart_rows(at)}
        assert ticks and len(ticks) <= 8 and set(ticks) <= pay and ticks[-1] == mat
        assert all((d.month, d.day) == (mat.month, mat.day) for d in ticks)
        gaps = {b.year - a.year for a, b in zip(ticks, ticks[1:])}
        assert len(gaps) <= 1


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_u4_validation_wording_and_edition_marks(lang, monkeypatch):
    """U4-2 / U4-3 / U4-5: must-pass wording, all check cells passed, all 6 PDFs on one page, MI defined on first use,
    an edition mark next to every sample card title (open and folded editions)."""
    from app.i18n import t

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    monkeypatch.setenv("KPD_APP_SAMPLES", str(FIX / "samples"))
    at = run_page("views/validation.py", lang)
    html = " ".join(m.value for m in at.markdown)
    from app.lib import data as D

    ok, n = (int(x) for x in D.item(D.read_scorecard(), "r3_pdf_1p")["value"].split("/"))
    assert ok == n and t("a_val_pdf_all", _lang=lang, n=n) in html  # fixture 4/4 -> 'all 4 ...' (snapshot 6/6)
    assert ("필수 통과" if lang == "ko" else "must-pass") in html
    assert ("MI(경영 정보) 대시보드" if lang == "ko" else "MI (management information) dashboard") in html
    titles = re.findall(r'<div class="kpd-gtitle">(.*?)</div>', html)
    assert len(titles) == 8
    other = "en" if lang == "ko" else "ko"
    marks = [re.findall(r'<span class="kpd-b-lang">(KO|EN)</span>', x) for x in titles]
    assert marks == [[lang.upper()]] * 4 + [[other.upper()]] * 4
    assert t("a_sg_book", _lang="en") == "Book & MI reports"


def test_u4_tier_order_and_bp_spacing():
    """U4-3: sample tiers shown A -> S -> B -> C; every 'bp' in the screen strings has one space before it."""
    import json

    from app.lib.keys import TIER_DEFAULT, TIER_ORDER

    assert TIER_ORDER == ("A", "S", "B", "C") and TIER_DEFAULT == ("A", "S", "B")
    table = json.loads((ROOT / "app" / "i18n_strings.json").read_text(encoding="utf-8"))["strings"]
    tight = [(k, lang) for k, v in table.items() for lang in ("ko", "en") if re.search(r"[0-9}]bp", v[lang])]
    assert tight == []


def test_u4_korean_line_break_rule():
    """U4-10a: the Korean style sheet breaks lines between words (keep-all, long words may still wrap anywhere); English
    keeps the default breaking; the entry script passes the current language."""
    from app.lib import look

    ko, en = look.css("ko"), look.css("en")
    assert "[data-testid=stApp],[data-testid=stApp] *{word-break:keep-all!important;overflow-wrap:anywhere!important}" in ko
    assert "keep-all!important" not in en  # (the HTML table cells keep their own keep-all, audit A11-2)
    assert "look.css(current_lang())" in (ROOT / "app" / "Home.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_u4_sample_language_marks_same_on_home_and_validation(lang, monkeypatch):
    """U4-11a: the home sample card shows the same KO / EN marks as the ④ sample cards, in both languages."""
    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page(PAGES[0], lang)
    html = " ".join(m.value for m in at.markdown)
    marks = re.findall(r'<span class="kpd-b-lang">([^<]*)</span>', html)
    assert marks == ["KO", "EN"]


# ---------------------------------------------------------------- U4b (config/public.yaml fixes U4b-1~3, 2a)

@pytest.mark.parametrize("lang", ["ko", "en"])
def test_u4b_menu_home_icon(lang, monkeypatch):
    """U4b-1: the sidebar Home link reads '홈' / 'Home' and carries the house icon; the four page links keep their circled
    number and no icon; the style sheet lines the icon up with the numbers (offset and gap measured in the browser)."""
    from app.i18n import t
    from app.lib import look

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    at = run_page(PAGES[0], lang)
    side = at.sidebar.get("page_link")
    assert t("a_nav_home", _lang="ko") == "홈" and t("a_nav_home", _lang="en") == "Home"
    assert side[0].proto.label == t("a_nav_home", _lang=lang) and side[0].proto.icon == look.HOME_ICON == ":material/home:"
    assert [p.proto.icon for p in side[1:]] == [""] * 4
    assert [p.proto.label[0] for p in side[1:]] == ["①", "②", "③", "④"]
    css = look.css(lang)
    assert "a>span:has(>[data-testid=stIconMaterial]){margin-left:-2px}" in css
    assert "a:has([data-testid=stIconMaterial]){gap:1.7px}" in css


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_u4b_sample_card_head_one_line(lang, monkeypatch):
    """U4b-2: every sample card head (open and folded edition) is title, then the format badge(s), then the edition mark,
    in one element; no separate badge row is left between the head and the buttons."""
    from app.i18n import t

    monkeypatch.setenv("KPD_APP_DATA", str(FIX / "data"))
    monkeypatch.setenv("KPD_APP_SAMPLES", str(FIX / "samples"))
    at = run_page("views/validation.py", lang)
    html = " ".join(m.value for m in at.markdown)
    heads = re.findall(r'<div class="kpd-gtitle">(.*?)</div>', html)
    assert len(heads) == 8
    other = "en" if lang == "ko" else "ko"
    for i, h in enumerate(heads):
        parts = re.findall(r'<span class="(kpd-gtitle-t|kpd-b-pdf|kpd-b-xlsx|kpd-b-lang)">([^<]*)</span>', h)
        kinds = [k for k, _ in parts]
        assert kinds[0] == "kpd-gtitle-t" and kinds[-1] == "kpd-b-lang" and len(kinds) >= 3
        assert set(kinds[1:-1]) <= {"kpd-b-pdf", "kpd-b-xlsx"} and kinds[1:-1]
        assert parts[-1][1] == t(f"a_ed_{lang if i < 4 else other}")
    assert '<div class="kpd-badges">' not in html  # the old format-badge row under the title is gone
    from app.lib import look

    assert "[class*=st-key-kpd_card_sg]{padding:14px}" in look.css(lang)  # U4b-2a: +8px content width


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_u4b_home_baseline_definition(lang, data_env):
    """U4b-3: the third evidence card (holdout) ends with the baseline definition, as a grey note like the line above it."""
    from app.i18n import t
    from app.lib import look

    assert t("a_g_ho_def", _lang="ko") == "기준선 = 같은 유형·등급 비교 사례의 스프레드 중앙값"
    assert t("a_g_ho_def", _lang="en") == "Baseline = median spread of comparable deals (same issuer type and rating bucket)"
    at = run_page(PAGES[0], lang)
    html = " ".join(m.value for m in at.markdown)
    tail = look.note(t("a_g_ho_note", _lang=lang)) + look.note(t("a_g_ho_def", _lang=lang))
    assert tail in html
    assert html.index(t("a_similar", _lang=lang)) < html.index(tail)
