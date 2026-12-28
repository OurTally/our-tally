"""Calls to OpenRouter, and what a written number means."""
import os
import re
import subprocess
import sys
from dataclasses import replace
from typing import Any

import httpx
import pytest
from worker_kit import Models, models

from app.config import settings
from app.workers import openrouter, prompts
from app.workers.openrouter import Paused, PermanentError, TryAgain, Unusable

__all__ = ["models"]

QWEN = openrouter.QWEN.name


def call(model: openrouter.Model = openrouter.QWEN) -> openrouter.Reply:
    return openrouter.call(model, "p", [("", b"x")], prompts.TURN_SHAPE, think=True, max_tokens=10)


@pytest.mark.parametrize(("code", "error"), [(401, Paused), (402, Paused), (429, TryAgain), (500, TryAgain), (400, PermanentError)])
def test_errors_have_clear_types_and_never_show_the_key(models: Models, code: int, error: type[Exception]) -> None:
    for reply in (httpx.Response(code), httpx.Response(200, json={"error": {"code": code, "message": "secret-key"}})):
        models.answers = {QWEN: [reply]}
        with pytest.raises(error) as e:
            call()
        assert "secret-key" not in str(e.value)


def answer(usage: Any, provider: str | None = "Wafer") -> httpx.Response:
    return httpx.Response(200, json={"model": QWEN, "provider": provider, "choices": [{"message": {"content": '{"turn": 0}'}}],
                                     "usage": usage | {"prompt_tokens": 1_000_000, "completion_tokens": 100_000}})


@pytest.mark.parametrize(("usage", "usd"), [
    ({"cost": 0.001, "is_byok": True, "cost_details": {"upstream_inference_cost": 0.02}}, 0.021),
    ({"cost": 0, "is_byok": True, "cost_details": {"upstream_inference_cost": 0.02}}, 0.02),
    ({"cost": 0.001, "is_byok": True}, 0.001 + 0.11), ({"cost": 0, "is_byok": True, "cost_details": None}, 0.11),  # nobody says: list price
    ({"cost": 0.02, "cost_details": {"upstream_inference_cost": 0.02}}, 0.02),  # not our key, so it is not added twice
    ({}, 0.11),
])  # fmt: skip
def test_a_call_is_never_free_when_our_own_key_pays(models: Models, usage: Any, usd: float) -> None:
    models.answers = {QWEN: [answer(usage)]}
    seen = call().usage
    assert seen.usd == pytest.approx(usd) and (seen.billed_to == "own provider key") == bool(usage.get("is_byok"))


@pytest.mark.parametrize("provider", ["Amazon Bedrock", "Google", "Azure", "", None])
def test_an_answer_from_another_host_is_refused_but_its_cost_counts(models: Models, provider: str | None) -> None:
    models.answers = {QWEN: [answer({"cost": 0.02}, provider)]}
    with pytest.raises(Unusable, match="a host we do not allow") as e:
        call()
    assert e.value.usage and e.value.usage.usd == 0.02


@pytest.mark.parametrize("model", openrouter.TESTED)
def test_every_host_we_ask_is_known_by_the_name_in_its_reply(models: Models, model: openrouter.Model) -> None:
    said = {"io-net": "Io Net", "pareto-inference": "Pareto Inference", "openai": "OpenAI", "anthropic": "Anthropic",
            "inference-net": "InferenceNet", "siliconflow": "SiliconFlow", "primeintellect": "PrimeIntellect"}
    for host in {h.split("/")[0] for h in model.hosts}:
        models.answers = {model.name: [httpx.Response(200, json={"model": model.name, "provider": said.get(host, host.title()),
                                                                 "choices": [{"message": {"content": '{"turn": 0}'}}]})]}
        assert call(model).data == {"turn": 0}


def test_no_key_means_no_call(models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "openrouter_api_key", "")
    with pytest.raises(Paused):
        call()
    assert not models.asked


@pytest.mark.parametrize(("seen", "number", "mark"), [
    ("045", 45, "written"), ("———045", 45, "written"), ("1 352", 1352, "written"), ("000", 0, "written"), ("", None, "blank"),
    (" — ", None, "dash_only"), ("?", None, "unreadable"), (None, None, "unreadable"), ("4?5", None, "unreadable"),
    ("45 46", None, "unreadable"), ("1 35 2", None, "unreadable"), ("1,352", 1352, "written"),
    ("12345678901", None, "unreadable")])  # fmt: skip
def test_what_is_written_becomes_a_number_and_a_mark(seen: Any, number: int | None, mark: str) -> None:
    v = prompts.value(seen)
    assert (v.value, v.mark) == (number, mark)


D, Q, L, T, S = (m.name for m in openrouter.TESTED[:5])
KNOWN = ", ".join(m.name for m in openrouter.TESTED)


def test_the_models_come_from_the_settings() -> None:
    first, second = openrouter.chosen(f" {Q}, {D} ", L)
    assert [m.name for m in first] == [Q, D] and [m.name for m in second] == [L]
    assert openrouter.chosen("", " ") == (openrouter.FIRST_PASS, openrouter.SECOND_PASS)
    assert openrouter.chosen(f"{Q},{D}", "") == ((openrouter.QWEN, openrouter.DEEPSEEK), openrouter.SECOND_PASS), "each falls back on its own"


@pytest.mark.parametrize(("first", "second", "why"), [
    (f"{D},made/up", L, f"not a tested AI model: made/up. Tested: {KNOWN}"), (D, L, "exactly two"), (f"{D},{Q},{L}", L, "exactly two"),
    (",", L, "exactly two"), (f"{D},{D}", L, "only once"), (f"{D},{Q}", Q, "only once"), ("", S, "only once"), (f"{D},{Q}", ",", "needs a model"),
])  # fmt: skip
def test_a_choice_that_makes_agreement_worth_less_is_refused(first: str, second: str, why: str) -> None:
    with pytest.raises(ValueError, match=re.escape(why)):
        openrouter.chosen(first, second)


def test_two_first_models_that_share_a_host_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    copy = replace(openrouter.LUNA, name="a/b", hosts=("morph/bf16",))
    monkeypatch.setattr(openrouter, "TESTED", (*openrouter.TESTED, copy))
    with pytest.raises(ValueError, match="share a host: morph"):
        openrouter.chosen(f"{D},a/b", L)
    monkeypatch.setattr(openrouter, "TESTED", (*openrouter.TESTED, replace(openrouter.LUNA, name="a/c", hosts=("a", "morph"))))
    with pytest.raises(ValueError, match="share a host: morph"):
        openrouter.chosen("a/b,a/c", L)


def test_two_first_models_may_share_the_host_that_made_both() -> None:
    first, second = openrouter.chosen("", "")
    assert [m.name for m in first] == [T, S] and [m.name for m in second] == ["openai/gpt-6.3-astra"]
    assert {m.hosts for m in (*first, *second)} == {("openai",)}


def test_a_worker_with_an_unknown_model_does_not_start() -> None:
    done = subprocess.run([sys.executable, "-m", "app.workers.run", "first_pass"], check=False,
                          env=os.environ | {"FIRST_PASS_MODELS": "made/up"}, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and done.stderr.strip().splitlines()[-1].startswith("Wrong setting in .env: not a tested AI model")
    assert "Traceback" not in done.stderr


def test_only_the_tested_hosts_are_asked(models: Models) -> None:
    models.answers = {QWEN: [{"turn": 0}]}
    call()
    sent = models.asked[0]["provider"]
    assert sent["only"] == list(openrouter.QWEN.hosts) and sent["allow_fallbacks"] and sent["max_price"] == {"prompt": 0.07, "completion": 0.40}
    assert not {"fp4", "int4", "mxfp4", "unknown"} & set(sent["quantizations"])


@pytest.mark.parametrize("model", openrouter.TESTED[2:])
def test_a_strong_model_is_never_sent_what_its_host_refuses(models: Models, model: openrouter.Model) -> None:
    models.answers = {model.name: [{"turn": 0}]}  # we require every parameter, so one it does not know means no host at all
    call(model)
    sent = models.asked[0]
    assert "temperature" not in sent and "quantizations" not in sent["provider"]
    assert sent["provider"]["only"] == [model.name.split("/")[0]] and not sent["provider"]["allow_fallbacks"], "only its maker"
