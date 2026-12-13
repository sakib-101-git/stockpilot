"""Thin wrapper around the Stockpilot API, carrying the JWT from Streamlit's
session state. No business logic lives here — every call maps directly to
an existing, tested endpoint.

Every request has a timeout. On a free hosting plan the API sleeps when idle
and takes a minute or two to wake, and without a timeout a page would hang
with no message at all.
"""

import os

import requests
import streamlit as st

API_BASE = os.environ.get("STOCKPILOT_API_URL", "http://localhost:8000").rstrip("/")
TIMEOUT_SECONDS = 60
SLOW_TIMEOUT_SECONDS = 180  # model training / LLM calls

API_UNREACHABLE = (
    "The Stockpilot API isn't answering yet. If it has been idle it may take a "
    "minute or two to wake up; please try again shortly."
)


def describe_error(exc: Exception) -> str:
    """A short, readable message for a failed API call."""
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return API_UNREACHABLE
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        try:
            detail = exc.response.json().get("detail")
        except ValueError:
            detail = None
        reason = detail or exc.response.reason
        return f"The API returned an error ({exc.response.status_code}): {reason}"
    return f"Something went wrong: {exc}"


def _headers() -> dict:
    token = st.session_state.get("token")
    return {"Authorization": f"Bearer {token}"} if token else {}


def login(email: str, password: str) -> dict | None:
    response = requests.post(
        f"{API_BASE}/auth/login",
        data={"username": email, "password": password},
        timeout=TIMEOUT_SECONDS,
    )
    if response.status_code != 200:
        return None
    return response.json()


def get_forecast_summary() -> list[dict]:
    response = requests.get(
        f"{API_BASE}/forecasts/summary", headers=_headers(), timeout=TIMEOUT_SECONDS
    )
    response.raise_for_status()
    return response.json()


def get_product_forecast(product_id: str) -> list[dict]:
    response = requests.get(
        f"{API_BASE}/products/{product_id}/forecast", headers=_headers(), timeout=TIMEOUT_SECONDS
    )
    response.raise_for_status()
    return response.json()


def explain_forecast(product_id: str, target_date: str) -> list[dict]:
    response = requests.get(
        f"{API_BASE}/products/{product_id}/forecast/{target_date}/explain",
        headers=_headers(),
        timeout=SLOW_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()


def get_pending_recommendations() -> list[dict]:
    response = requests.get(
        f"{API_BASE}/recommendations/pending", headers=_headers(), timeout=TIMEOUT_SECONDS
    )
    response.raise_for_status()
    return response.json()


def generate_recommendations(budget: float) -> list[dict]:
    response = requests.post(
        f"{API_BASE}/recommendations/generate",
        json={"budget": budget},
        headers=_headers(),
        timeout=TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()


def approve_recommendation(rec_id: str) -> dict:
    response = requests.post(
        f"{API_BASE}/recommendations/{rec_id}/approve", headers=_headers(), timeout=TIMEOUT_SECONDS
    )
    response.raise_for_status()
    return response.json()


def edit_recommendation(rec_id: str, new_quantity: int) -> dict:
    response = requests.post(
        f"{API_BASE}/recommendations/{rec_id}/edit",
        json={"new_quantity": new_quantity},
        headers=_headers(),
        timeout=TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()


def reject_recommendation(rec_id: str) -> dict:
    response = requests.post(
        f"{API_BASE}/recommendations/{rec_id}/reject", headers=_headers(), timeout=TIMEOUT_SECONDS
    )
    response.raise_for_status()
    return response.json()


def get_current_user() -> dict:
    response = requests.get(f"{API_BASE}/auth/me", headers=_headers(), timeout=TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()


def ask_assistant(message: str, history: list[dict]) -> str:
    """history: earlier turns as {"role": "user" | "model", "text": ...}."""
    response = requests.post(
        f"{API_BASE}/assistant/chat",
        json={"message": message, "history": history},
        headers=_headers(),
        timeout=SLOW_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()["answer"]
