"""Stands in for the AI provider: a small HTTP server that is shown the same pictures as the real one.

It finds out which form and row each picture is by looking the exact bytes up in storage, so a form, row or caption
that was mixed up on the way gives a wrong answer here too. It then answers with what is on that paper, unless told
to misread it."""
import base64
import hashlib
import json
import random
import re
import threading
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import cv2
import numpy as np

from tests.e2e.paper import Paper

ROW = re.compile(r"\b[Rr]ow (candidate_\d+|total|registered|rejected|objected|disputed|valid)\b")
WHO = {"openai/gpt-6.1-terra": "one", "openai/gpt-6.1-sol": "two", "openai/gpt-6.3-astra": "strong"}


class Eyes:
    """Turns picture bytes back into the paper and the part of it they show."""

    def __init__(self, s3: Any, bucket: str) -> None:
        self.s3, self.bucket, self.papers = s3, bucket, dict[str, Paper]()
        self.keys: dict[str, set[str]] = defaultdict(set)
        self.lock = threading.Lock()

    def add(self, paper: Paper) -> Paper:
        self.papers[paper.sha] = paper
        return paper

    def common(self, pictures: list[bytes]) -> str:
        """The one paper all of these show. A picture seen before may meanwhile also belong to a newer form, which has a
        row that looks the same, so storage is listed again before saying that pictures of two forms were mixed up."""
        for _ in range(2):
            both = set.intersection(*({sha for sha, _ in self.find(p)} for p in pictures))
            if both:
                return min(both)
            with self.lock:
                self.keys.clear()
        raise AssertionError("pictures of different forms in one question")

    def find(self, picture: bytes) -> set[tuple[str, str]]:
        """Every (paper, part) that looks exactly like this. Two boxes with the same label and number can."""
        sha = hashlib.sha256(picture).hexdigest()
        if sha in self.papers:
            return {(sha, "page")}
        end = picture[-42:]
        tag = end[10:].decode() if end.startswith(b"made from ") else hashlib.md5(picture).hexdigest()
        with self.lock:
            if tag not in self.keys:
                for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix="derived/"):
                    for item in page.get("Contents", []):
                        self.keys[item["ETag"].strip('"')].add(item["Key"])
            keys = self.keys.get(tag, set())
        assert keys, "a picture that is not in storage"
        return {(k.split("/")[1], k.rsplit("/", 1)[1].removesuffix(".jpg")) for k in keys}


    def same(self, shown: bytes, key: str) -> bool:
        """Is this the stored picture? Helpers get it in new bytes, with a small edge around it."""
        stored = self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        a, b = (cv2.imdecode(np.frombuffer(x, np.uint8), cv2.IMREAD_GRAYSCALE) for x in (shown, stored))
        edge = (a.shape[0] - b.shape[0]) // 2
        inside = a[edge: edge + b.shape[0], edge: edge + b.shape[1]]
        return inside.shape == b.shape and float(cv2.absdiff(inside, b).mean()) < 4


class FakeAI:
    def __init__(self, eyes: Eyes, port: int, seed: int = 1) -> None:
        self.eyes, self.rng, self.lock = eyes, random.Random(seed), threading.Lock()
        self.misread: dict[tuple[str, str], dict[str, str]] = {}  # (sha, who) -> {field: what it says instead}
        self.busy: set[tuple[str, str]] = set()  # answers 429 once
        self.trouble_share = 0.0  # share of calls that fail in some way
        self.mistakes: list[str] = []  # questions that made no sense: always our bug, or the app's
        self.calls = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                try:
                    status, reply = fake.reply(body)
                except Exception as e:  # noqa: BLE001 - reported at the end of the test
                    fake.mistakes.append(repr(e))
                    status, reply = 400, {"error": {"code": 400, "message": "bad question"}}
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reply(self, body: dict[str, Any]) -> tuple[int, Any]:
        who = WHO[body["model"]]
        asked = body["response_format"]["json_schema"]["schema"]["properties"]
        parts, caption, shown = body["messages"][0]["content"], "", []
        for part in parts[1:]:
            if part["type"] == "text":
                caption = part["text"]
                continue
            if "the number in" in caption:  # cut out just now, so not in storage. The other pictures say which form it is
                caption = ""
                continue
            if "turn" in asked:  # which way up? Asked before the page is in storage
                return 200, {"provider": "openai", "model": body["model"], "choices": [{"message": {"content": '{"turn": 0}'}}],
                             "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0}}
            picture = base64.b64decode(part["image_url"]["url"].split(",", 1)[1])
            found = self.eyes.find(picture)
            row = ROW.search(caption)
            assert not row or row[1] in {name for _, name in found}, f"{caption} shows {found}"
            shown.append(picture)
            caption = ""
        sha = self.eyes.common(shown)
        with self.lock:
            self.calls += 1
            trouble = self.rng.random() < self.trouble_share
            kind = self.rng.choice(("busy", "down", "nonsense"))
            busy = (sha, who) in self.busy
            self.busy.discard((sha, who))
        if busy or (trouble and kind == "busy"):
            return 429, {"error": {"code": 429}}
        if trouble and kind == "down":
            return 502, {"error": {"code": 502}}
        text = "I cannot help with that." if trouble else json.dumps(self.answer(sha, who, asked))
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0}
        return 200, {"provider": "openai", "model": body["model"], "choices": [{"message": {"content": text}}], "usage": usage}

    def answer(self, sha: str, who: str, asked: dict[str, Any]) -> dict[str, Any]:
        if set(asked) == {"mark", "text"}:  # the officer's remarks: this paper has none
            return {"mark": "blank", "text": ""}
        paper = self.eyes.papers[sha]
        if "rows" in asked:
            def row(cells: dict[str, str]) -> dict[str, Any]:
                votes = [v for f, v in cells.items() if f.startswith("candidate_")]
                return {"votes": votes, **{f: cells[f] for f in ("registered", "valid", "rejected")}}
            return {"rows": [{"code": code, **row(c)} for code, c in paper.rows[:-1]], "total": row(paper.rows[-1][1])}
        whole = {"candidate_1", "total"} <= set(asked)  # a closer look at single rows, after a mark, sees what is there
        seen = paper.cells | (self.misread.get((sha, who), {}) if whole else {}) | {"station": paper.code}
        return {f: seen[f] for f in asked}
