#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Small engine for predictive verification and retrospective checks.

A case is a set of competing hardware hypotheses. Each hypothesis is executed
through the same executable models (the candidate implementation, the original
firmware or driver, and the existing verification fixture). The engine then
answers the predictive-verification questions in data, not prose:

* Under which plausible hypotheses does the candidate fail?
* Does the original implementation survive the same hypotheses?
* Would the existing fixture notice the failure (oracle sensitivity)?
* Which hypotheses remain consistent with a physical observation?
* Which observation, at which cost, separates the remaining hypotheses?

Hindsight guard: every hypothesis records the stage at which it was written,
``pre-test`` (derivable from evidence available before the trial) or
``post-observation`` (introduced only after seeing the result). Only pre-test
hypotheses count as predictions. A post-observation hypothesis can explain a
result, but the report labels it as fitted.
"""
from dataclasses import dataclass, field
import hashlib
import json

STAGES = ("pre-test", "post-observation")
# Cost tiers for observations, cheapest first. Existing evidence includes
# transcribing an already-taken photograph or re-reading saved logs.
COSTS = ("existing-evidence", "offline-computation", "read-only-session", "new-physical-trial")


@dataclass
class Hypothesis:
    id: str
    description: str
    stage: str
    basis: list = field(default_factory=list)

    def __post_init__(self):
        if self.stage not in STAGES:
            raise ValueError(f"{self.id}: unknown stage {self.stage!r}")


@dataclass
class Case:
    """Predictions of each executable model under each hypothesis."""
    name: str
    hypotheses: dict = field(default_factory=dict)
    predictions: dict = field(default_factory=dict)

    def add(self, hypothesis, **outcomes):
        if hypothesis.id in self.hypotheses:
            raise ValueError(f"duplicate hypothesis {hypothesis.id}")
        self.hypotheses[hypothesis.id] = hypothesis
        self.predictions[hypothesis.id] = outcomes

    def outcome(self, hid, key):
        return self.predictions[hid].get(key)

    def risk_report(self, candidate="candidate", original="original", fixture="fixture", ok=True):
        """Pre-test hypotheses where the candidate fails, with differential and oracle checks."""
        rows = []
        for hid, hyp in self.hypotheses.items():
            if hyp.stage != "pre-test":
                continue
            cand = self.outcome(hid, candidate)
            if cand is None or cand == ok:
                continue
            rows.append({
                "hypothesis": hid,
                "candidate": cand,
                "original": self.outcome(hid, original),
                "fixture_detects": self.outcome(hid, fixture),
                "differential": self.outcome(hid, original) == ok,
            })
        return rows

    def consistent(self, observation, key="observable"):
        """Hypotheses whose predicted observable matches the physical observation."""
        result = {"consistent": [], "refuted": []}
        for hid, hyp in self.hypotheses.items():
            predicted = self.outcome(hid, key)
            if predicted is None:
                continue
            target = "consistent" if _matches(predicted, observation) else "refuted"
            result[target].append({"hypothesis": hid, "stage": hyp.stage})
        return result

    def discriminators(self, candidates, among):
        """Rank observations by cost tier, then by expected remaining hypotheses."""
        ranked = []
        for name, (cost, key) in candidates.items():
            if cost not in COSTS:
                raise ValueError(f"{name}: unknown cost {cost!r}")
            classes = {}
            for hid in among:
                value = json.dumps(self.outcome(hid, key), sort_keys=True)
                classes.setdefault(value, []).append(hid)
            size = len(among) or 1
            expected = sum(len(group) ** 2 for group in classes.values()) / size
            ranked.append({"observation": name, "cost": cost, "classes": len(classes),
                           "expected_remaining": round(expected, 3),
                           "partition": sorted(classes.values())})
        ranked.sort(key=lambda r: (r["expected_remaining"] > 1, COSTS.index(r["cost"]),
                                   r["expected_remaining"]))
        return ranked

    def summary(self, observation=None, key="observable", **risk):
        stages = {s: sorted(h for h, x in self.hypotheses.items() if x.stage == s) for s in STAGES}
        out = {"case": self.name, "hypotheses": stages, "pre_test_risks": self.risk_report(**risk)}
        if observation is not None:
            out["observation"] = observation
            out["after_observation"] = self.consistent(observation, key)
            fitted = [r["hypothesis"] for r in out["after_observation"]["consistent"]
                      if r["stage"] == "post-observation"]
            out["fitted_explanations"] = fitted
            out["predicted_before_test"] = sorted(r["hypothesis"] for r in
                                                  out["after_observation"]["consistent"]
                                                  if r["stage"] == "pre-test")
        return out


def _matches(predicted, observed):
    if isinstance(observed, dict):
        return all(_matches(predicted.get(k) if isinstance(predicted, dict) else None, v)
                   for k, v in observed.items())
    return predicted == observed


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, payload):
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if path:
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(text)
    return text
