"""Gemini client with API-key rotation and model fallback (text and page images). Needs only `requests`.

Secrets: GEMINI_API_KEYS (comma separated; keys only add quota when they belong to different Google projects).
Settings (job/settings.env): GEMINI_MODEL, GEMINI_FALLBACK_MODELS, GEMINI_RPM (per key), GEMINI_TIMEOUT, OVERLOAD_WAIT_MINUTES.
A key or model that is over its quota / overloaded is left alone for a while and the next one takes over; when everything is
unavailable for longer than OVERLOAD_WAIT_MINUTES the run ends (`Exhausted`) and the next scheduled run continues.
"""
import base64
import json
import re
import time

import requests

from koshalaya import E, log


class Exhausted(Exception):
    pass


class _KeyDead(Exception):
    pass


class _Rest(Exception):
    def __init__(self, seconds, why):
        super().__init__(why)
        self.seconds, self.why = seconds, why


def parse_json(text):
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    try:
        return json.loads(t)
    except ValueError:
        i, j = t.find("{"), t.rfind("}")
        if i >= 0 and j > i:
            return json.loads(t[i:j + 1])
        raise


class Pool:
    def __init__(self, models=None):
        self.keys = [k.strip() for k in (E("GEMINI_API_KEYS") or E("GEMINI_API_KEY")).split(",") if k.strip()]
        if not self.keys:
            raise SystemExit("Set the GitHub secret GEMINI_API_KEYS (several keys separated by commas).")
        chain = models or ([E("GEMINI_MODEL")] + [m.strip() for m in E("GEMINI_FALLBACK_MODELS").split(",") if m.strip()])
        self.models = [m for i, m in enumerate(chain) if m and m not in chain[:i]]
        if not self.models:
            raise SystemExit("Set GEMINI_MODEL in job/settings.env.")
        self.rpm = max(0.5, float(E("GEMINI_RPM", "5")))
        self.timeout = int(E("GEMINI_TIMEOUT", "120"))
        self.max_wait = float(E("OVERLOAD_WAIT_MINUTES", "10")) * 60
        self.dead, self.rest, self.last, self.rr, self.calls = set(), {}, {}, 0, 0

    def _pace(self, key):
        wait = self.last.get(key, 0) + 60.0 / self.rpm - time.time()
        if wait > 0:
            time.sleep(wait)
        self.last[key] = time.time()

    def _post(self, key, model, system, user, image, mime):
        parts = []
        if image is not None:
            parts.append({"inlineData": {"mimeType": mime, "data": base64.b64encode(image).decode("ascii")}})
        parts.append({"text": user})
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"}}
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              headers={"x-goog-api-key": key}, json=body, timeout=self.timeout + (60 if image is not None else 0))
        except requests.RequestException as e:
            raise _Rest(60, f"network: {str(e)[:80]}")
        self.calls += 1
        if r.status_code != 200:
            msg = " ".join(r.text.split())[:200]
            low, c = msg.lower(), r.status_code
            if c in (401, 403) or "api key not valid" in low:
                raise _KeyDead(msg)
            if c == 429:
                raise _Rest(6 * 3600 if ("perday" in low or "per day" in low) else 65, "rate limit")
            if c in (500, 502, 503, 504):
                raise _Rest(60, f"overloaded ({c})")
            if c == 404:
                raise _Rest(86400, "model not found")
            raise _Rest(300, f"HTTP {c}: {msg}")
        cands = r.json().get("candidates") or []
        if not cands:
            raise ValueError("no candidates (blocked?)")
        text = "".join(p.get("text", "") for p in (cands[0].get("content") or {}).get("parts") or [] if not p.get("thought"))
        if not text.strip():
            raise ValueError(f"empty answer ({cands[0].get('finishReason')})")
        return text

    def ask(self, system, user, image=None, mime="image/jpeg", validate=None):
        """Returns the parsed (and validated) JSON answer. `validate(obj)` may raise ValueError and returns the object to use."""
        deadline, bad = time.time() + self.max_wait, 0
        while True:
            live = [k for k in self.keys if k not in self.dead]
            if not live:
                raise Exhausted("no working API key")
            s = self.rr % len(live)
            self.rr += 1
            for key in live[s:] + live[:s]:
                for model in self.models:
                    if self.rest.get((key, model), 0) > time.time():
                        continue
                    self._pace(key)
                    label = f"key {self.keys.index(key) + 1}/{len(self.keys)} / {model}"
                    try:
                        obj = parse_json(self._post(key, model, system, user, image, mime))
                        return validate(obj) if validate else obj
                    except _KeyDead as e:
                        log(f"XX  {label} retired for this run: {e}")
                        self.dead.add(key)
                        break
                    except _Rest as e:
                        log(f"--  {label} skipped for {e.seconds // 60 if e.seconds >= 120 else e.seconds}{' min' if e.seconds >= 120 else ' s'}: {e.why}")
                        self.rest[(key, model)] = time.time() + e.seconds
                    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as e:
                        bad += 1
                        log(f"??  {label} unusable answer ({' '.join(str(e).split())[:90]}); trying elsewhere ({bad}/4)")
                        if bad >= 4:
                            raise RuntimeError("the AI gave unusable output 4 times for one request")
            now = time.time()
            waits = [u for (k, _m), u in self.rest.items() if k not in self.dead and u > now]
            if not waits:
                continue
            wait = min(waits) - now
            if now + wait > deadline:
                raise Exhausted("every key/model is overloaded or out of quota")
            time.sleep(min(wait, 60))
