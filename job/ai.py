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


# not usable here: they speak, draw, make music or video, or stream live audio instead of answering in text
SKIP_MODELS = ("tts", "image", "audio", "live", "embedding", "imagen", "veo", "lyria")


def usable_models(listing):
    """Names from a models.list answer that can read text / page images; flash before pro before lite, newest first."""
    names = []
    for m in listing:
        n = str(m.get("name", "")).split("/")[-1]
        if (n and "generateContent" in (m.get("supportedGenerationMethods") or [])
                and not any(s in n for s in SKIP_MODELS)):
            names.append(n)

    def rank(n):
        v = re.match(r"gemini-(\d+(?:\.\d+)?)", n)
        return (2 if "lite" in n else 1 if "pro" in n else 0, -float(v.group(1)) if v else 0, n)

    return sorted(set(names), key=rank)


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
        raw = E("GEMINI_API_KEYS") or E("GEMINI_API_KEY")          # commas, semicolons, spaces or one key per line
        self.keys = list(dict.fromkeys(k for k in (x.strip("\"'") for x in re.split(r"[\s,;]+", raw)) if k))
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
        self.use_all = E("GEMINI_USE_ALL_MODELS", "1").strip() not in ("0", "no", "false")
        self.per_key, self.denied, self.turn = {}, {}, {}
        self.checked = False

    def check_keys(self):
        """Once per run: count the keys, ask each one for its models, drop the rejected ones."""
        self.checked = True
        log(f"keys found: {len(self.keys)}")
        for key in self.keys:
            try:
                self._models_for(key)
            except _KeyDead as e:
                log(f"XX  key {self.keys.index(key) + 1}/{len(self.keys)} rejected: {e}")
                self.dead.add(key)
        log(f"keys accepted: {len(self.keys) - len(self.dead)} of {len(self.keys)}")

    def _list(self, key):
        found, token = [], ""
        while True:
            r = requests.get("https://generativelanguage.googleapis.com/v1beta/models", headers={"x-goog-api-key": key},
                             params={"pageSize": 1000, "pageToken": token}, timeout=60)
            if r.status_code != 200:
                msg = " ".join(r.text.split())[:200]
                if r.status_code == 401 or "api key not valid" in msg.lower():
                    raise _KeyDead(msg)
                raise requests.RequestException(f"HTTP {r.status_code}: {msg}")
            found += r.json().get("models") or []
            token = r.json().get("nextPageToken") or ""
            if not token:
                return found

    def _models_for(self, key):
        """The preferred models (settings.env) first, then every other model this key offers. Asked once per key per run."""
        if key not in self.per_key:
            models = list(self.models)
            label = f"key {self.keys.index(key) + 1}/{len(self.keys)}"
            if self.use_all:
                try:
                    found = usable_models(self._list(key))
                    if found:
                        models = [m for m in self.models if m in found] + [m for m in found if m not in self.models]
                        log(f"OK  {label}: {len(models)} models: {', '.join(models)}")
                except (requests.RequestException, ValueError) as e:
                    log(f"??  {label}: could not list models ({str(e)[:120]}); using the names in settings.env")
            self.per_key[key] = models
        return self.per_key[key]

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
        if model.startswith("gemma"):              # these may refuse a system instruction and JSON mode
            parts[-1] = {"text": system + "\n\n" + user}
            body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": {"temperature": 0.1}}
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              headers={"x-goog-api-key": key}, json=body, timeout=self.timeout + (60 if image is not None else 0))
        except requests.RequestException as e:
            raise _Rest(60, f"network: {str(e)[:80]}")
        self.calls += 1
        if r.status_code != 200:
            msg = " ".join(r.text.split())[:200]
            low, c = msg.lower(), r.status_code
            if c == 401 or "api key not valid" in low:
                raise _KeyDead(msg)
            if c == 403:                      # may concern only this model; three different models refused = the key
                self.denied.setdefault(key, set()).add(model)
                if len(self.denied[key]) >= 3:
                    raise _KeyDead(msg)
                raise _Rest(86400, f"not allowed: {msg}")
            if c == 429:
                daily = "perday" in low or "per day" in low or re.search(r"limit: 0\b", " ".join(r.text.split()))
                raise _Rest(6 * 3600 if daily else 65, "rate limit")
            if c in (500, 502, 503, 504):
                raise _Rest(60, f"overloaded ({c})")
            if c == 404:
                raise _Rest(86400, "model not found")
            raise _Rest(86400 if c == 400 else 300, f"HTTP {c}: {msg}")
        cands = r.json().get("candidates") or []
        if not cands:
            raise ValueError("no candidates (blocked?)")
        text = "".join(p.get("text", "") for p in (cands[0].get("content") or {}).get("parts") or [] if not p.get("thought"))
        if not text.strip():
            raise ValueError(f"empty answer ({cands[0].get('finishReason')})")
        return text

    def ask(self, system, user, image=None, mime="image/jpeg", validate=None):
        """Returns the parsed (and validated) JSON answer. `validate(obj)` may raise ValueError and returns the object to use."""
        if not self.checked:
            self.check_keys()
        deadline, bad = time.time() + self.max_wait, 0
        while True:
            live = [k for k in self.keys if k not in self.dead]
            if not live:
                raise Exhausted("no working API key")
            s = self.rr % len(live)
            self.rr += 1
            for key in live[s:] + live[:s]:
                try:
                    models = self._models_for(key)
                except _KeyDead as e:
                    log(f"XX  key {self.keys.index(key) + 1}/{len(self.keys)} retired for this run: {e}")
                    self.dead.add(key)
                    continue
                i = self.turn.get(key, 0) % len(models)          # one by one: each request starts at the next model
                for model in models[i:] + models[:i]:
                    if self.rest.get((key, model), 0) > time.time():
                        continue
                    self.turn[key] = models.index(model) + 1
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
                        log(f"??  {label} unusable answer ({' '.join(str(e).split())[:90]}); trying elsewhere ({bad}/8)")
                        if bad >= 8:
                            raise RuntimeError("the AI gave unusable output 8 times for one request")
            now = time.time()
            waits = [u for (k, _m), u in self.rest.items() if k not in self.dead and u > now]
            if not waits:
                continue
            wait = min(waits) - now
            if now + wait > deadline:
                raise Exhausted("every key/model is overloaded or out of quota")
            time.sleep(min(wait, 60))
