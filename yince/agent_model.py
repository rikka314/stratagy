"""Local Ollama adapter. No credentials, external endpoint, shell actions or tool execution."""

from __future__ import annotations

import http.client
import json
import re

DEFAULT_MODEL = "qwen3:1.7b"
TOKEN_BUDGET = 80
CONTEXT = 2048


def _request(path, payload=None):
    # A direct loopback socket deliberately ignores user proxy variables and redirects.
    server = http.client.HTTPConnection("127.0.0.1", 11434, timeout=90)
    try:
        server.request(
            "GET" if payload is None else "POST",
            f"/api/{path}",
            body=None if payload is None else json.dumps(payload),
            headers={"Content-Type": "application/json"},
        )
        response = server.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Ollama {path} returned HTTP {response.status}")
        return json.loads(response.read(2_000_000))
    finally:
        server.close()


class Ollama:
    def __init__(self, name=DEFAULT_MODEL):
        if "cloud" in name.lower() or not re.fullmatch(r"[\w.:-]+", name):
            raise ValueError("Use an installed local Ollama model tag")
        local = {item["name"]: item for item in _request("tags")["models"]}
        info = local.get(name)
        if not info or info.get("size", 0) < 10_000_000:
            raise ValueError("Requested local model has no installed weights")
        details = _request("show", {"model": name})
        if (
            details.get("remote_model")
            or details.get("remote_host")
            or not details.get("model_info")
        ):
            raise ValueError("Only local weights are allowed")
        self.name = name
        self.version = _request("version")["version"]
        self.digest = info["digest"]

    def ask(self, role, message, choices):
        result = _request(
            "chat",
            {
                "model": self.name,
                "stream": False,
                "think": False,
                "keep_alive": "90s",
                "messages": [
                    {
                        "role": "system",
                        "content": role
                        + " Use only supplied evidence. Select a label. "
                        "Output JSON with choice and basis. In basis cite one decisive number or fact in <=12 words.",
                    },
                    {
                        "role": "user",
                        "content": json.dumps(message, ensure_ascii=False),
                    },
                ],
                "format": {
                    "type": "object",
                    "properties": {
                        "choice": {"type": "string", "enum": list(choices)},
                        "basis": {"type": "string"},
                    },
                    "required": ["choice", "basis"],
                    "additionalProperties": False,
                },
                "options": {
                    "seed": 42,
                    "temperature": 0,
                    "num_ctx": CONTEXT,
                    "num_predict": TOKEN_BUDGET,
                },
            },
        )
        raw = result["message"]["content"]
        try:
            response = json.loads(raw)
            if (
                not isinstance(response, dict)
                or response.get("choice") not in choices
                or not isinstance(response.get("basis"), str)
                or not response["basis"].strip()
                or result.get("done_reason") == "length"
            ):
                raise ValueError("invalid structured decision")
        except ValueError:
            response = {"choice": None, "basis": "invalid_or_truncated"}
        return {
            "choice": response["choice"],
            "basis": response["basis"],
            "raw": raw,
            "input_tokens": result["prompt_eval_count"],
            "output_tokens": result["eval_count"],
        }
