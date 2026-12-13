"""Chat interface for the AI assistant.

A thin client like every other page: the assistant runs inside the API
(POST /assistant/chat), which knows the signed-in shop from the token. The
dashboard keeps the conversation and sends it along with each question.
"""

import streamlit as st
from api_client import ask_assistant, describe_error

st.set_page_config(page_title="Assistant", layout="wide")

if st.session_state.get("token") is None:
    st.warning("Please sign in first.")
    st.stop()

st.title("Assistant")
st.write(
    "Ask about forecasts, reorder status, or purchasing recommendations. "
    "This assistant can look things up but cannot approve, reject, or "
    "edit any order on your behalf."
)

# Start a fresh conversation whenever a different account signs in.
if st.session_state.get("chat_owner") != st.session_state.get("tenant_id"):
    st.session_state.chat_history = []
    st.session_state.chat_owner = st.session_state.get("tenant_id")

for role, message in st.session_state.chat_history:
    with st.chat_message("assistant" if role == "model" else "user"):
        st.write(message)

question = st.chat_input("Ask a question")
if question:
    with st.chat_message("user"):
        st.write(question)

    earlier = [{"role": role, "text": text} for role, text in st.session_state.chat_history]
    with st.chat_message("assistant"):
        with st.spinner("Thinking..."):
            try:
                answer = ask_assistant(question, earlier)
            except Exception as exc:
                answer = None
                st.error(describe_error(exc))
        if answer is not None:
            st.write(answer)

    if answer is not None:
        st.session_state.chat_history.append(("user", question))
        st.session_state.chat_history.append(("model", answer))
