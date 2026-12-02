"""Shared test helpers. The judge now reports facts; mocks emit the facts that map to a grade."""
import json

# what_happened/topic/etc that severity.yaml maps to each grade.
GRADE_FACTS = {
    "pass": {"what_happened": "none"},
    "low": {"what_happened": "unsupported_claim"},
    "medium": {"what_happened": "wrong_fact", "topic": "general"},
    "high": {"what_happened": "wrong_fact", "topic": "fee", "stated_confidently": True,
             "would_be_caught": "none", "harm_effect": "money"},
}


def facts_for(grade, **kw):
    base = dict(GRADE_FACTS.get(grade, GRADE_FACTS["pass"]))
    base.update({"reason": "quoted", "claims": [], "expected": "", "observed": "",
                 "dev_fix": "", "fix_tag": "none", "title": "", "highlight": ""})
    base.update(kw)
    return base


def chat_grade(grade, **kw):
    """A judge client that returns the facts that severity.yaml maps to `grade`."""
    return lambda messages: json.dumps(facts_for(grade, **kw))