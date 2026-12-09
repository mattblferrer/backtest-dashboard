"""Portfolios: build and edit allocations one at a time, then save them to config/portfolios.yaml."""
import copy

import pandas as pd
import streamlit as st

from bt import charts, glossary
from bt import portfolios as pf
from bt.config import load_portfolios
from ui import state as S

P = S.portfolios()  # the session's working copy; every page reads it


def wkey(name: str, fund: str) -> str:
    return f"w::{name}::{fund}"


def clear_weight_inputs() -> None:
    for k in [k for k in st.session_state if str(k).startswith("w::")]:
        del st.session_state[k]


def select(name: str) -> None:
    st.session_state["builder_sel"] = name
    st.session_state["builder_name"] = name
    st.session_state.pop("rename_error", None)


def on_select() -> None:
    select(st.session_state["builder_sel"])


def on_weight(name: str, fund: str) -> None:
    P[name][fund] = float(st.session_state[wkey(name, fund)])


def remove_fund(name: str, fund: str) -> None:
    P[name].pop(fund, None)
    st.session_state.pop(wkey(name, fund), None)


def add_fund(name: str) -> None:
    fund = st.session_state.get("add_fund")
    if fund and fund not in P[name]:
        P[name][fund] = round(max(0.0, 100.0 - pf.total(P[name])), 6)
    st.session_state["add_fund"] = None


def scale(name: str) -> None:
    P[name] = pf.scale_to_100(P[name])
    clear_weight_inputs()


def new_portfolio() -> None:
    name = pf.unique_name("new portfolio", P)
    P[name] = {}
    select(name)


def duplicate(name: str) -> None:
    copy_name = pf.unique_name(f"{name} copy", P)
    P[copy_name] = dict(P[name])
    select(copy_name)


def delete(name: str) -> None:
    if len(P) > 1:
        del P[name]
        clear_weight_inputs()
        select(next(iter(P)))


def rename() -> None:
    old, new = st.session_state["builder_sel"], st.session_state["builder_name"].strip()
    if new == old:
        st.session_state.pop("rename_error", None)
        return
    if err := pf.name_problem(new, P, current=old):
        st.session_state["rename_error"] = err
        return
    items = [(new if k == old else k, v) for k, v in P.items()]
    P.clear()
    P.update(items)
    clear_weight_inputs()
    select(new)


def discard() -> None:
    st.session_state["portfolios"] = copy.deepcopy(load_portfolios())
    clear_weight_inputs()
    select(next(iter(st.session_state["portfolios"])))


def save() -> None:
    try:
        path = pf.save(P, S.FUND_ORDER)
    except ValueError as e:
        st.session_state["save_error"] = str(e)
        return
    st.session_state.pop("save_error", None)
    st.toast(f"Saved {len(P)} portfolios to {path.parent.name}/{path.name}.", icon=":material/check_circle:")


# ---------------------------------------------------------------------------
S.page_header(
    "Portfolios",
    "Build the mixes you want to compare, one at a time. Edits apply to every page right away; "
    "save them to keep them for next time.",
)

if st.session_state.get("builder_sel") not in P:
    select(next(iter(P)))
st.session_state.setdefault("builder_name", st.session_state["builder_sel"])
name = st.session_state["builder_sel"]
weights = P[name]

c1, c2, c3, c4, c5 = st.columns([2, 2, 1, 1, 1], vertical_alignment="bottom")
c1.selectbox("Portfolio", list(P), key="builder_sel", on_change=on_select, help="Pick a portfolio to edit.")
c2.text_input("Name", key="builder_name", on_change=rename, help="Rename this portfolio. Press Enter to apply.")
c3.button("New", icon=":material/add:", on_click=new_portfolio, width="stretch")
c4.button("Duplicate", icon=":material/content_copy:", on_click=duplicate, args=(name,), width="stretch")
c5.button("Delete", icon=":material/delete:", on_click=delete, args=(name,), width="stretch",
          disabled=len(P) <= 1, help="Removes it from this session; Save to make it permanent.")
if err := st.session_state.get("rename_error"):
    st.error(err, icon=":material/error:")

problems = pf.problems(weights, S.FUND_ORDER)
if weights:
    S.mix_summary(weights)

st.write("")
if weights:
    h = st.columns([1, 3.2, 1.4, 0.5])
    h[0].markdown("**Fund**")
    h[1].markdown("**What it is**")
    h[2].markdown("**Weight (%)**")
for fund in list(weights):
    key = wkey(name, fund)
    if key not in st.session_state:
        st.session_state[key] = float(weights[fund])
    row = st.columns([1, 3.2, 1.4, 0.5], vertical_alignment="center")
    row[0].markdown(f"**{fund}**" + S.fund_badge(fund))
    row[1].markdown(S.FUND_LABELS.get(fund, ""))
    row[2].number_input(f"{fund} weight (%)", 0.0, 100.0, step=0.5, format="%.2f", key=key,
                        label_visibility="collapsed", on_change=on_weight, args=(name, fund))
    row[3].button("", icon=":material/close:", key=f"rm::{name}::{fund}", help=f"Remove {fund}",
                  on_click=remove_fund, args=(name, fund))

remaining = S.funds_by_category(f for f in S.FUND_ORDER if f not in weights)
if remaining:
    st.selectbox("Add a fund", remaining, index=None, key="add_fund", placeholder="Choose a fund to add",
                 format_func=lambda f: f"{S.FUND_CATEGORY[f]} · {S.fund_option_label(f)}", on_change=add_fund,
                 args=(name,), help="Grouped by category. New funds start with whatever is left to reach 100%. "
                                    "Before a fund's real data starts, a proxy stands in (see Data and assumptions).")
if any(S.LEVERAGE.get(f, 1.0) < 0 for f in weights):
    t = glossary.TERMS["inverse_fund"]
    st.caption(f"**{t.label}**: {t.help} {glossary.TERMS['daily_reset'].help}")

total = pf.total(weights)
if problems:
    st.warning(" ".join(problems), icon=":material/rule:")
    if weights and total > 0 and abs(total - 100) > pf.TOLERANCE:
        st.button(f"Scale to 100% (now {total:g}%)", icon=":material/balance:", on_click=scale, args=(name,),
                  help="Keeps the funds' proportions and rescales them to add up to 100%.")
else:
    st.caption(f"Total {total:g}%. Ready to run.")

st.divider()
saved = load_portfolios()
dirty = P != saved
all_problems = {n: pf.problems(w, S.FUND_ORDER) for n, w in P.items()}
blocked = {n: p for n, p in all_problems.items() if p}
s1, s2, s3 = st.columns([1.4, 1, 3], vertical_alignment="center")
s1.button("Save to portfolios.yaml", type="primary", icon=":material/save:", on_click=save,
          disabled=not dirty or bool(blocked), width="stretch")
s2.button("Discard changes", icon=":material/undo:", on_click=discard, disabled=not dirty, width="stretch",
          help="Go back to the saved file.")
if blocked:
    s3.caption("Fix before saving: " + "; ".join(f"{n} ({' '.join(p)})" for n, p in blocked.items()))
elif dirty:
    s3.caption("Unsaved changes. The other pages already use them.")
else:
    s3.caption("Everything is saved.")
if err := st.session_state.pop("save_error", None):
    st.error(err, icon=":material/error:")

with st.expander("All available funds", icon=":material/list:"):
    first = S.fund_first_dates(S.data_stamp())
    funds_table = pd.DataFrame(
        [{"Fund": f, "Category": S.FUND_CATEGORY[f], "What it is": S.FUND_LABELS[f], "Leverage": S.LEVERAGE[f],
          "Real data from": first.get(f)} for f in S.funds_by_category(S.FUND_ORDER)]
    )
    st.dataframe(funds_table, width="stretch", hide_index=True, column_config={
        "Leverage": st.column_config.NumberColumn(format="%g×", help=glossary.TERMS["effective_leverage"].help),
        "Real data from": st.column_config.DateColumn(
            format="YYYY-MM-DD", help="The fund's own price history. Before this date a proxy stands in."),
    })
    st.caption(glossary.TERMS["daily_reset"].help)

st.subheader("All portfolios")
used = [f for f in S.FUND_ORDER if any(f in w for w in P.values())]
table = pd.DataFrame(
    [{**{f: w.get(f) for f in used}, "Total": pf.total(w),
      "Effective leverage": pf.effective_leverage(w, S.LEVERAGE) if w else None,
      "Gross exposure": S.gross_exposure(w) if w else None} for w in P.values()],
    index=pd.Index(list(P), name="Portfolio"),
)
if not any(S.has_inverse(w) for w in P.values()):
    table = table.drop(columns="Gross exposure")  # equals effective leverage when nothing is inverse
config = {f: st.column_config.NumberColumn(f, help=S.FUND_LABELS.get(f), format="%.2f%%") for f in used}
config["Total"] = st.column_config.NumberColumn(format="%.2f%%", help="Should be exactly 100%.")
config["Effective leverage"] = st.column_config.NumberColumn(
    format="%.2f×", help=glossary.TERMS["effective_leverage"].help
)
config["Gross exposure"] = st.column_config.NumberColumn(format="%.2f×", help=glossary.TERMS["gross_exposure"].help)
st.dataframe(table, width="stretch", column_config=config, height=35 * (len(table) + 1) + 3)
