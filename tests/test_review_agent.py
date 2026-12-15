"""Offline tests of the review agent (no network, no AI):   python tests/test_review_agent.py"""
import copy, json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "job"))
os.environ.setdefault("GEMINI_API_KEYS", "k")
import ai
import review_agent as ra

silent = lambda *a, **k: None


def D(i, lemma, entry, **kw):
    return {"_id": f"gdraft-{i:016x}", "_rev": "r1", "status": "pending", "kind": kw.pop("kind", "new"), "lemma": lemma, "entry": entry,
            "rawText": kw.pop("rawText", []), "source": kw.pop("source", "S"), "timesUsed": kw.pop("timesUsed", 0), **kw}


# ---------------------------------------------------------------- checks that need no AI
j, f = ra.precheck(D(1, "Hello", {"translations": {"en": ["x"]}}))
assert "bad-lemma" in j
j, f = ra.precheck(D(1, "पारदः", {}))
assert j == ["empty"]
j, f = ra.precheck(D(1, "पारदः", {"translations": {"hi": ["mercury"]}}))
assert j == [] and "script:hi" in f                                              # a Hindi box with Latin letters
j, f = ra.precheck(D(1, "पारदः", {"translations": {"en": ["mercury 12|"]}}))
assert "noise:en" in f
j, f = ra.precheck(D(1, "गम्", {"pos": "verb", "linga": "masculine", "translations": {"en": ["go"]}}))
assert "gender-on-verb" in f
j, f = ra.precheck(D(1, "पारदः", {"translations": {"en": ["mercury"], "hi": ["पारा"], "mr": ["पारा"]}}))
assert j == [] and f == []
assert ra.precheck(D(1, "पारदः", {"translations": {"en": ["m"]}}), dup_of="gdraft-x")[0] == ["duplicate:gdraft-x"]

see = {"vyakhya": [{"text": "see कलोड्यम् ॥"}]}
assert ra.find_refs(see) == ["कलोड्यम्"] and ra.find_refs({"vyakhya": [{"text": "foresee कलोड्यम्"}]}) == []
assert ra.precheck(D(2, "अंगलोड्यम्", see), xref={})[1] == ["xref-open:कलोड्यम्"]
assert ra.precheck(D(2, "अंगलोड्यम्", see), xref={"कलोड्यम्": {"translations": {"en": ["a"]}}})[1] == ["xref-known:कलोड्यम्"]

a = D(3, "पारदः", {"translations": {"en": ["mercury"]}}); b = D(4, "पारदः", {"translations": {"en": ["Mercury"]}}, source="other")
assert ra.fingerprint(a) != ra.fingerprint(b) or True                            # case differs: not asserted either way
assert ra.fingerprint(a) == ra.fingerprint(copy.deepcopy(a))

# ---------------------------------------------------------------- the AI answer
for bad in ({"verdict": "maybe", "confidence": 1}, {"verdict": "ok"}, "x", {"verdict": "ok", "confidence": "high"}):
    try:
        ra.validate_answer(bad); raise SystemExit(f"accepted {bad}")
    except ValueError:
        pass
v = ra.validate_answer({"verdict": "fix", "confidence": 7, "reasons": ["a", "b", "c", "d"], "evidence": " x  y ",
                        "fixed": {"pos": "noun", "linga": "neuter", "translations": {"en": ["a plant"], "xx!": ["z"], "hi": []}}})
assert v["confidence"] == 1.0 and len(v["reasons"]) == 3 and v["evidence"] == "x y" and v["fixed"] == {"translations": {"en": ["a plant"]}, "pos": "noun", "linga": "neuter"}
printed = [{"page": 1, "text": "पारदः — mercury, quicksilver; a metal"}]
d = D(5, "पारदः", {"translations": {"en": ["mercury"]}}, rawText=printed)
ok = {"verdict": "ok", "confidence": 0.96, "reasons": [], "evidence": "mercury, quicksilver", "fixed": None}
assert ra.grounded(ok, d, 0.85)["confidence"] == 0.96                             # the quoted line is really there
assert ra.grounded(dict(ok, evidence="invented line"), d, 0.85)["confidence"] == round(0.96 * 0.6, 3)
assert ra.grounded(ok, D(5, "पारदः", {}), 0.85)["confidence"] == 0.85           # no printed text: capped

# ---------------------------------------------------------------- the decision
cfg = ra.settings(); cfg.update(mode="auto", min_conf=0.9, audit_percent=0)
rec = ra.judge(d, [], [], ra.grounded(ok, d, 0.85), cfg)
assert rec["verdict"] == "ok" and rec["flags"] == []
assert ra.judge(d, [], [], dict(ok, confidence=0.7), cfg)["verdict"] == "check"
assert ra.judge(d, [], [], dict(ok, verdict="fix", fixed=None), cfg)["verdict"] == "check"                       # a fix without a fix
fx = ra.judge(d, [], [], dict(ok, fixed={"translations": {"en": ["quicksilver"]}}), cfg)
assert fx["verdict"] == "fix" and fx["fixed"]["translations"]["en"] == ["quicksilver"]
same = ra.judge(d, [], [], dict(ok, fixed={"translations": {"en": ["Mercury"]}}), cfg)
assert same["verdict"] == "ok" and "fixed" not in same                           # "fixed" equal to the draft is just ok
assert ra.judge(d, ["empty"], [], None, cfg)["verdict"] == "reject"
assert ra.judge(d, [], ["script:hi"], None, cfg)["verdict"] == "check"
xr = ra.judge(D(2, "अंगलोड्यम्", see), [], ["xref-known:कलोड्यम्"], None, cfg, {"कलोड्यम्": {"translations": {"en": ["a"]}, "from": "the glossary", "checked": True}})
assert xr["verdict"] == "fix" and xr["fixed"] == {"translations": {"en": ["a"]}}
assert ra.judge(D(2, "अंगलोड्यम्", see), [], ["xref-open:कलोड्यम्"], None, cfg)["verdict"] == "check"

# who may decide alone
d_k = dict(d, kosha="k1")
A = lambda dd, r, lic="", ag=True, **c: ra.auto_action(dd, r, dict(cfg, **c), lic, ag)
assert A(d, rec) == "approve"
assert A(d, rec, ag=False) is None                                               # the agreement gate
assert A(d, rec, mode="shadow") is None
assert A(d_k, rec, lic="verify") is None and A(d_k, rec, lic="") is None and A(d_k, rec, lic="public-domain") == "approve"
assert A(dict(d, rawText=[]), rec) is None                                       # no printed text, no auto approval
assert A(dict(d, kind="add"), rec, auto_kinds=["new"]) is None
assert A(d, dict(rec, flags=["script:hi"])) is None and A(d, dict(rec, confidence=0.8)) is None
assert A(d, {"verdict": "reject", "flags": ["empty"], "confidence": 0.95}) == "reject"
assert A(d, {"verdict": "reject", "flags": ["duplicate:x"], "confidence": 0.95}) == "reject"
assert A(d, {"verdict": "reject", "flags": [], "confidence": 0.99}) is None      # an AI-only reject is never carried out alone
assert ra.audit_sample("gdraft-1", 0) is False and ra.audit_sample("gdraft-1", 100) is True
share = sum(ra.audit_sample(f"gdraft-{i:016x}", 10) for i in range(2000)) / 2000
assert 0.06 < share < 0.14, share


# ---------------------------------------------------------------- a whole run against a fake Koshalaya
class Fake:
    def __init__(self, docs):
        self.docs = {x["_id"]: copy.deepcopy(x) for x in docs}
        self.glossary = {}
        self.fail_rev = set()

    def query(self, q, p=None):
        p = p or {}
        ds = list(self.docs.values())
        if "agent.version != $v" in q:
            rows = [x for x in ds if x["status"] == "pending" and x.get("agent", {}).get("version") != p["v"]]
            return sorted(rows, key=lambda x: (-x.get("timesUsed", 0), x["lemma"]))
        if "autoDecided != true" in q:
            return [{"status": x["status"], "v": x["agent"]["verdict"]} for x in ds if x.get("agent", {}).get("verdict") and x["status"] != "pending" and not x.get("autoDecided")]
        if 'status in ["approved", "exported"]]{lemma, entry}' in q:
            return [{"lemma": x["lemma"], "entry": x["entry"]} for x in ds if x["lemma"] in p["l"] and x["status"] in ("approved", "exported")]
        if "glossaryPage" in q:
            return [{"e": [{"lemma": k, "translations": v} for k, v in self.glossary.items() if k in p["l"]]}]
        if "lemma in $l" in q:
            return [x for x in ds if x["lemma"] in p["l"]]
        if "defined(agent)]._id" in q:
            return [x["_id"] for x in ds if x["status"] == "pending" and "agent" in x]
        if q.startswith("count("):
            return sum(1 for x in ds if x.get("agent", {}).get("verdict"))
        raise AssertionError("unexpected query: " + q[:80])

    def mutate(self, muts):
        for m in muts:
            pt = m["patch"]; x = self.docs[pt["id"]]
            if pt.get("ifRevisionID") and (pt["ifRevisionID"] != x["_rev"] or pt["id"] in self.fail_rev):
                raise RuntimeError("409 revision mismatch")
            x.update(pt.get("set") or {})
            for k in pt.get("unset") or []:
                x.pop(k, None)
            x["_rev"] += "+"


class Pool:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def ask(self, system, user, validate=None):
        self.asked.append(user)
        for lemma, ans in self.answers.items():
            if f"word {lemma}\n" in user:
                if isinstance(ans, Exception):
                    raise ans
                return validate(ans)
        raise AssertionError("no canned answer")


TXT = [{"page": 3, "text": "पारदः — mercury, quicksilver. शुद्धः — the purified one"}]
docs = [
    D(1, "पारदः", {"translations": {"en": ["mercury"]}}, rawText=TXT, timesUsed=9),                                        # good, no kosha
    D(2, "शुद्धः", {"translations": {"en": ["purified"]}}, rawText=TXT, kosha="vaidya"),                                     # good, source "verify"
    D(3, "रसः", {"translations": {"en": ["juice"]}}, rawText=TXT),                                                           # AI invents its evidence
    D(4, "कलोड्यम्", {"translations": {"en": ["a plant"], "hi": ["एक पौधा"]}}, status="approved"),                          # target of the cross-reference
    D(5, "अंगलोड्यम्", {"vyakhya": [{"text": "see कलोड्यम् ॥"}]}, source="S1"),
    D(6, "धातुः", {"translations": {"en": ["metal"]}}, source="S1", rawText=TXT),                                            # two identical drafts of one word
    D(7, "धातुः", {"translations": {"en": ["metal"]}}, source="S2", rawText=TXT + [{"page": 4, "text": "more"}]),
    D(8, "लोहम्", {}),                                                                                                       # empty
    D(9, "सूतः", {"translations": {"en": ["mercury"]}}, rawText=TXT),                                                        # the AI is unsure
]
ANS = {
    "पारदः": {"verdict": "ok", "confidence": 0.97, "reasons": [], "evidence": "mercury, quicksilver", "fixed": None},
    "शुद्धः": {"verdict": "ok", "confidence": 0.95, "reasons": [], "evidence": "the purified one", "fixed": None},
    "रसः": {"verdict": "ok", "confidence": 0.99, "reasons": [], "evidence": "juice of plants", "fixed": None},
    "धातुः": {"verdict": "ok", "confidence": 0.95, "reasons": [], "evidence": "more", "fixed": None},
    "सूतः": {"verdict": "check", "confidence": 0.4, "reasons": ["the page does not say mercury"], "evidence": "", "fixed": None},
}
lic = {"vaidya": "verify"}

# shadow: opinions only, nothing changes status
kz1 = Fake(docs); pool = Pool(ANS)
st = ra.run(kz1, pool, dict(cfg, audit_percent=0), "shadow", 100, lic, silent)
assert all(x["status"] == ("approved" if x["_id"].endswith("4") else "pending") for x in kz1.docs.values())
g = lambda i: kz1.docs[f"gdraft-{i:016x}"].get("agent")
assert g(1)["verdict"] == "ok" and g(2)["verdict"] == "ok" and g(2)["mode"] == "shadow" and g(1)["version"] == ra.AGENT_VERSION
assert g(3)["verdict"] == "check" and "evidence" in " ".join(g(3)["reasons"])                       # the made-up quote is caught
assert g(5)["verdict"] == "fix" and g(5)["fixed"]["translations"]["hi"] == ["एक पौधा"]              # "see X": copy from X
assert g(6)["verdict"] in ("ok", "check") and g(7)["verdict"] == "reject" or g(6)["verdict"] == "reject"
dup = [i for i in (6, 7) if g(i)["verdict"] == "reject"]
assert len(dup) == 1 and any(f.startswith("duplicate:") for f in g(dup[0])["flags"])                # one of the twins is the duplicate, the richer stays
assert g(7)["verdict"] != "reject"                                                                  # the one with more printed text is kept
assert g(8)["verdict"] == "reject" and g(8)["flags"] == ["empty"] and g(9)["verdict"] == "check"
assert len(pool.asked) == 5                                                                         # one AI call each for पारदः शुद्धः रसः धातुः(the kept one) सूतः; none for the empty, the duplicate, the cross-reference
st2 = ra.run(kz1, pool, cfg, "shadow", 100, lic, silent)                                            # a second run has nothing new
assert st2 == {"checked": 0}

# auto switched on but the agent has no track record yet: it behaves as shadow
kz2 = Fake(docs); ra.run(kz2, Pool(ANS), dict(cfg, audit_percent=0, min_sample=100), "auto", 100, lic, silent)
assert [x["status"] for x in kz2.docs.values()].count("approved") == 1 and kz2.docs["gdraft-%016x" % 1]["agent"]["mode"] == "shadow"

# with a track record (reviewers agreed on 3 of 3): clear cases are decided by the agent, never a "verify" source, a made-up quote or an AI-only reject
hist = [D(100 + i, f"क{i}x", {"translations": {"en": ["x"]}}, status="approved", agent={"verdict": "ok", "version": 1}, reviewedBy="asha") for i in range(3)]
kz3 = Fake(docs + hist); pool3 = Pool(ANS)
st3 = ra.run(kz3, pool3, dict(cfg, audit_percent=0, min_sample=3, min_agreement=0.95), "auto", 100, lic, silent)
s3 = lambda i: kz3.docs[f"gdraft-{i:016x}"]
assert s3(1)["status"] == "approved" and s3(1)["reviewedBy"].startswith("agent:") and s3(1)["autoDecided"] is True
assert s3(2)["status"] == "pending"                                                                  # source status "verify"
assert s3(3)["status"] == "pending" and s3(9)["status"] == "pending" and s3(5)["status"] == "pending"
assert s3(8)["status"] == "rejected" and s3(8)["rejectReason"].endswith("(agent)")                  # empty junk
assert sum(1 for i in (6, 7) if s3(i)["status"] == "rejected") == 1                                  # the duplicate twin
assert s3(1)["agent"]["mode"] == "auto"

# the spot-check sample stays with a person
kz4 = Fake(docs + hist); ra.run(kz4, Pool(ANS), dict(cfg, audit_percent=100, min_sample=3), "auto", 100, lic, silent)
assert kz4.docs["gdraft-%016x" % 1]["status"] == "pending" and kz4.docs["gdraft-%016x" % 1]["agent"]["audit"] is True

# someone edited the draft while the agent was thinking: nothing is overwritten, the run goes on
kz5 = Fake(docs); kz5.fail_rev = {"gdraft-%016x" % 1}
st5 = ra.run(kz5, Pool(ANS), dict(cfg, audit_percent=0), "shadow", 100, lic, silent)
assert "agent" not in kz5.docs["gdraft-%016x" % 1] and st5["checked"] >= 6

# the AI runs out of quota: what was done is kept, the rest waits for the next run
kz6 = Fake(docs); ra.run(kz6, Pool(dict(ANS, **{"पारदः": ai.Exhausted("no quota")})), cfg, "shadow", 100, lic, silent)
assert "agent" not in kz6.docs["gdraft-%016x" % 1]
# an AI answer that is broken is skipped, the others go on
kz7 = Fake(docs); st7 = ra.run(kz7, Pool(dict(ANS, **{"पारदः": RuntimeError("boom")})), cfg, "shadow", 100, lic, silent)
assert st7["failed"] == 1 and "agent" in kz7.docs["gdraft-%016x" % 2]

# agreement and reset
agree, decided = ra.agreement(Fake(docs + hist + [D(200, "अ1x", {}, status="rejected", agent={"verdict": "ok", "version": 1})]))
assert (agree, decided) == (3, 4)
ra.reset(kz1)
assert not any("agent" in x for x in kz1.docs.values() if x["status"] == "pending")
assert "agreed on 3 of 4 decisions (75%)" in ra.stats_text(Fake(docs + hist + [D(200, "अ1x", {}, status="rejected", agent={"verdict": "ok", "version": 1})]))
print("review agent tests ok")
