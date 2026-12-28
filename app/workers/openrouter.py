"""Paid AI calls through OpenRouter. One call, one answer: retries belong to the queue."""
import base64
import json
import re
import socket
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import settings
from app.workers.images import picture_tokens
from app.workers.stream import joined

TIMEOUT = 120  # seconds for the whole call; the slowest good answer in our tests took 89
# Through rootless Podman's network an upload of over 2 MB stalls until the other side hangs up, unless little is on its way
# at once. With 64 KB all of our test uploads of 4.3 MB took under 4 s, with 128 KB none got through.
SMALL_STEPS = [(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)]
client = httpx.Client(base_url="https://openrouter.ai/api/v1", timeout=httpx.Timeout(TIMEOUT, connect=10),
                      transport=httpx.HTTPTransport(socket_options=SMALL_STEPS))


@dataclass(frozen=True)
class Model:
    """A model as we tested it: the exact release, the hosts that read our test forms well, and the most we pay in
    dollars per million tokens. Hosts known to run a low-precision copy are left out."""

    name: str
    release: str  # the dated name OpenRouter may answer with
    hosts: tuple[str, ...]
    usd_in: float
    usd_out: float
    fp8_or_better: bool = True  # the maker does not say, for closed models
    longest: int = 8000  # tokens it may think and answer with. Their price is set aside before a call


DEEPSEEK = Model("deepseek/deepseek-v4.1-flash-1214", "deepseek/deepseek-v4.1-flash-20261214",
                 ("pareto-inference/fp8", "morph/fp8", "doubleword/fp8", "inference-net/fp8", "siliconflow/fp8"), 0.15, 0.35)
QWEN = Model("qwen/qwen4-35b-a3b", "qwen/qwen4-35b-a3b-20261203",
             ("wafer/fp8", "primeintellect/fp8", "primeintellect/flex", "venice/fp8", "io-net/fp8"), 0.07, 0.40)
# A model runs only at the company that made it (AGENTS.md). "openai" alone never means its faster, dearer kind.
LUNA = Model("openai/gpt-6-luna", "openai/gpt-6-luna-20260922", ("openai",), 0.10, 0.50, fp8_or_better=False)
# The rest were tested on the 22 forms where the first two disagreed, with at most 738 tokens for an answer, and not on
# ward forms.
TERRA = Model("openai/gpt-6.1-terra", "openai/gpt-6.1-terra-20261026", ("openai",), 1, 5, fp8_or_better=False, longest=3000)
SOL = Model("openai/gpt-6.1-sol", "openai/gpt-6.1-sol-20260929", ("openai",), 2, 10, fp8_or_better=False, longest=3000)
ASTRA = Model("openai/gpt-6.3-astra", "openai/gpt-6.3-astra-20261211", ("openai",), 8, 40, fp8_or_better=False, longest=3000)
SONNET = Model("anthropic/claude-sonnet-5.6", "anthropic/claude-sonnet-5.6-20261221", ("anthropic",), 2, 10,
               fp8_or_better=False, longest=2000)
OPUS = Model("anthropic/claude-opus-5.6", "anthropic/claude-opus-5.6-20261221", ("anthropic",), 4, 20,
             fp8_or_better=False, longest=2000)
TESTED = (DEEPSEEK, QWEN, LUNA, TERRA, SOL, ASTRA, SONNET, OPUS)
FIRST_PASS = (TERRA, SOL)
SECOND_PASS = (ASTRA,)  # when there are more: one after another, for what is still in doubt. Then people decide


def chosen(first: str, second: str) -> tuple[tuple[Model, ...], tuple[Model, ...]]:
    """The models for each pass, from FIRST_PASS_MODELS and SECOND_PASS_MODELS. Each one left empty means the list above.
    A name with a typing mistake, or a choice that would make agreement worth less, is refused."""
    known = {m.name: m for m in TESTED}
    names = [[n.strip() for n in setting.split(",") if n.strip()] if setting.strip() else [m.name for m in ours]
             for setting, ours in ((first, FIRST_PASS), (second, SECOND_PASS))]
    if unknown := [n for n in names[0] + names[1] if n not in known]:
        raise ValueError(f"not a tested AI model: {', '.join(unknown)}. Tested: {', '.join(known)}")
    if len(names[0]) != 2:
        raise ValueError(f"FIRST_PASS_MODELS needs exactly two models, not {len(names[0])}")
    if not names[1]:
        raise ValueError("SECOND_PASS_MODELS needs a model")
    if twice := sorted({n for n in names[0] + names[1] if (names[0] + names[1]).count(n) > 1}):
        raise ValueError(f"a model cannot agree with itself, so name it only once in both passes: {', '.join(twice)}")
    one, two = ({host.split("/")[0] for host in known[n].hosts} for n in names[0])
    makers = {n.split("/")[0] for n in names[0]}
    if one & two and not one == two == makers:  # one faulty host could make both agree. The maker of both is allowed
        raise ValueError(f"the two first-pass models must not share a host: {', '.join(sorted(one & two))}")
    return tuple(known[n] for n in names[0]), tuple(known[n] for n in names[1])


@dataclass(frozen=True)
class Usage:
    tokens_in: int = 0
    tokens_out: int = 0
    usd: float = 0
    billed_to: str = "openrouter"


@dataclass(frozen=True)
class Reply:
    data: dict[str, Any]
    usage: Usage
    provider: str | None
    model: str


class CallFailed(Exception):
    """`usage` is what the failed attempt cost; None when it may have been charged but nobody told us how much."""

    def __init__(self, message: str, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.usage = usage


class TryAgain(CallFailed):
    """Busy, or the network failed. Nothing is wrong with the form, so it waits and never moves on because of this."""

    code = 0  # what the provider answered, if it did
    wait = ""  # its header Retry-After


class Paused(CallFailed):
    """No AI call is possible or allowed now: switched off, over the daily limit, no credit, or a wrong model or host.
    Everything waits until this is put right."""


class PermanentError(CallFailed):
    """Asking this model again would not help. Another model, or people, must do it."""


class Unusable(PermanentError):
    """We paid for an answer that is not what we asked for."""

    def __init__(self, message: str, usage: Usage | None, answer: Any, provider: str | None) -> None:
        super().__init__(message, usage)
        self.answer, self.provider = answer, provider


FREE = Usage()


def most(model: Model, prompt: str, pictures: list[bytes], max_tokens: int) -> float:
    """The most a call can cost, in dollars: a generous count of what we send, and the longest answer allowed. Some makers
    charge a quarter more to keep what we send for a while."""
    return ((4000 + tokens(prompt, pictures)) * model.usd_in * 1.25 + max_tokens * model.usd_out) / 1e6


def tokens(prompt: str, pictures: list[bytes]) -> float:
    return sum(map(picture_tokens, pictures)) + len(prompt) / 2


def call(
    model: Model, prompt: str, pictures: list[tuple[str, bytes]], schema: dict[str, Any], *, think: bool, max_tokens: int,
    stream: bool = False,
) -> Reply:
    """Ask one question about some (caption, JPEG) pictures. The answer follows `schema`. A long answer is streamed: then the
    connection is never silent, and when it breaks the model stops, which costs less."""
    if not settings.openrouter_api_key:
        raise Paused("no OpenRouter key", FREE)
    status, raw, wait = _post(_body(model, prompt, pictures, schema, think, max_tokens) | ({"stream": True} if stream else {}))
    try:
        reply = joined(raw) if stream and status == 200 and raw.lstrip()[:1] != b"{" else json.loads(raw)
    except ValueError:
        reply = {}
    if reply is None and stream:
        raise TryAgain("the reply broke off")
    if not isinstance(reply, dict):
        reply = {}
    usage = _usage(reply["usage"], model) if isinstance(reply.get("usage"), dict) else None
    error = reply.get("error")
    if status != 200 or error:
        inside = error if isinstance(error, dict) else {}
        said = json.dumps([inside.get("message"), inside.get("metadata")]).lower()
        _fail(inside.get("code") if status == 200 else status, said, usage or FREE, wait)
    provider, answered = reply.get("provider"), str(reply.get("model"))
    if answered not in (model.name, model.release):
        raise Paused(f"asked for {model.name} but {answered[:80]} answered", usage)
    if _plain(str(provider)) not in {_plain(host.split("/")[0]) for host in model.hosts}:
        raise Unusable(f"{model.name}: answered by {str(provider)[:80]}, a host we do not allow", usage, None, provider)
    text = None
    try:
        text = reply["choices"][0]["message"]["content"]
        data = json.loads(text[text.index("{"): text.rindex("}") + 1])
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
        raise Unusable(f"{model.name}: the answer is not the JSON we asked for", usage, text, provider) from e
    return Reply(data, usage or Usage(usd=most(model, prompt, [jpeg for _, jpeg in pictures], max_tokens), billed_to="unknown"), provider, answered)


def _plain(host: str) -> str:
    """The same for the name a reply gives ("Io Net") and the one we ask with ("io-net")."""
    return re.sub("[^a-z0-9]", "", host.lower())


def _body(model: Model, prompt: str, pictures: list[tuple[str, bytes]], schema: dict[str, Any], think: bool,
          max_tokens: int) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for caption, jpeg in pictures:
        if caption:
            content.append({"type": "text", "text": caption})
        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}})
    openai, claude = model.name.startswith("openai/"), model.name.startswith("anthropic/")
    body: dict[str, Any] = {
        "model": model.name, "temperature": 0, "max_tokens": max_tokens, "usage": {"include": True},
        "reasoning": {"effort": "medium"} if think else {"effort": "low"} if openai else {"enabled": False},
        "provider": {
            "only": list(model.hosts), "allow_fallbacks": len(model.hosts) > 1, "sort": "price" if think else "throughput", "data_collection": "deny",
            "require_parameters": True, "max_price": {"prompt": model.usd_in, "completion": model.usd_out},
        },
        "messages": [{"role": "user", "content": content}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "form", "strict": True, "schema": schema}},
    }  # fmt: skip
    if model.fp8_or_better:
        body["provider"]["quantizations"] = ["fp8", "mxfp8", "fp16", "bf16", "fp32"]
    if openai or claude:
        del body["temperature"]  # refused by these models
    if claude and not think:
        del body["reasoning"]
    return body


def _post(body: dict[str, Any]) -> tuple[int, bytes, str]:
    end = time.monotonic() + TIMEOUT
    try:
        with client.stream("POST", "/chat/completions", json=body,
                           headers={"Authorization": f"Bearer {settings.openrouter_api_key}"}) as r:
            raw = b""
            for part in r.iter_bytes():  # blank lines keep the connection open, so a read timeout is not enough
                raw += part
                if time.monotonic() > end:
                    raise TryAgain(f"no answer in {TIMEOUT} s")
            return r.status_code, raw, r.headers.get("Retry-After", "")
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        raise TryAgain(type(e).__name__, FREE) from None  # nothing was sent
    except httpx.HTTPError as e:
        raise TryAgain(f"{type(e).__name__}: {e} ({e.__cause__ or e.__context__!r})"[:300]) from None  # it may still be answered, and charged


def _usage(u: dict[str, Any], model: Model) -> Usage | None:
    """What a call cost us. None when the reply does not even count the tokens."""
    own_key = bool(u.get("is_byok"))
    tokens = u.get("prompt_tokens") or 0, u.get("completion_tokens") or 0
    fee = float(u.get("cost") or 0)
    # On our own key the provider bills us directly, on top of OpenRouter's fee. A bill we are not told is never free.
    bill = float((u.get("cost_details") or {}).get("upstream_inference_cost") or 0) if own_key else fee
    if not bill:
        bill = (tokens[0] * model.usd_in + tokens[1] * model.usd_out) / 1e6
        if not bill:
            return None
    return Usage(*tokens, fee + bill if own_key else bill, "own provider key" if own_key else "openrouter")


def _fail(code: Any, message: str, usage: Usage, wait: str) -> None:
    said = f"OpenRouter answered {code}"
    budget = code == 403 and any(word in message for word in ("limit", "budget", "credit", "key"))
    no_host = code == 404 and "endpoint" in message
    if code in (401, 402) or budget or no_host or code == 429 and "insufficient_quota" in message:
        raise Paused(said + (": no allowed host has this model at our price" if no_host else ""), usage)
    if code in (408, 429) or not isinstance(code, int) or code >= 500:
        busy = TryAgain(said, usage)
        busy.code, busy.wait = code if isinstance(code, int) else 500, wait
        raise busy
    raise PermanentError(said, usage)
