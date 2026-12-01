"""Redact a recorded run before it is committed or rendered.

The raw evidence/run.json keeps the seller's public URL (the deployment's
host name). That URL is already published in the agent's ERC-8004 record, so
the committed copy points there instead of repeating it. Local paths are
redacted too. Hashes, blocks, amounts and response bodies are left alone.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlparse

SELLER_PLACEHOLDER = "https://<tab-api endpoint in ERC-8004 agent 10081>"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

_IPISH_URL = re.compile(r"https?://[^\s\"'/]*\d{1,3}[-.]\d{1,3}[-.]\d{1,3}[-.]\d{1,3}[^\s\"'/]*")
_HOME = re.compile(r"/home/[^/\s\"']+")


def sanitize_run(run: dict) -> dict:
    text = json.dumps(run)
    seller = run.get("seller") or ""
    host = urlparse(seller).hostname or ""
    if seller and host not in LOCAL_HOSTS:
        text = text.replace(seller.rstrip("/"), SELLER_PLACEHOLDER)
    text = _IPISH_URL.sub(lambda m: m.group(0) if urlparse(m.group(0)).hostname in LOCAL_HOSTS
                          else SELLER_PLACEHOLDER, text)
    text = _HOME.sub("~", text)
    return json.loads(text)
