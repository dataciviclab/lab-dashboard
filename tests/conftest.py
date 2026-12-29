"""
Fixture e setup condivisi per i test di lab-dashboard.

Neutralizza st.cache_data e st.error prima che sources.py venga importato,
cosi' i decoratori @st.cache_data non interferiscono con i test.
"""

# Neutralizza streamlit PRIMA che qualsiasi test file importi sources.py
# (st.cache_data viene usato come decoratore a tempo di importazione)
import streamlit as st

st.cache_data = lambda **kwargs: lambda f: f  # type: ignore[method-assign]
st.error = lambda msg: None  # type: ignore[method-assign]
