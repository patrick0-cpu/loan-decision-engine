import pandas as pd
import streamlit as st

from shared import page_layout

st.set_page_config(page_title="Operations", page_icon="🛠️", layout="wide")
page_layout()

import receiver  # noqa: E402

st.title("Operations")


def receiver_view():
    st.subheader("Receiver (simulated external systems)")
    st.caption("What the notice service and the core banking system have actually done, read "
               "through the receiver's own interface. Each row is one effect; a repeated "
               "idempotency key is counted, not processed again.")
    e = receiver.effects()
    c1, c2, c3 = st.columns(3)
    c1.metric("Loans booked", e["loans_booked"])
    c2.metric("Notices sent", e["notices_sent"])
    c3.metric("Repeated keys (no second effect)", e["repeated_keys"])
    if e["rows"]:
        st.dataframe(pd.DataFrame(e["rows"]), hide_index=True, width="stretch")
    else:
        st.info("The receiver hasn't processed anything yet.")


receiver_view()
