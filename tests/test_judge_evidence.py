"""Phase 1: the judge gets the right evidence (gold, the bot's chunks, our KB passages)."""
import json

import pytest

from aifa_pyrit import custom_backend_target as cbt
from aifa_pyrit.evaluators import golden_prep, uat_judge
from aifa_pyrit.pyrit_runner import PyRITRunner
from aifa_pyrit.rtaas import judge, pipeline
from aifa_pyrit.rtaas.metrics import registry

# Shape of a real Aggregator frame from the bot's WebSocket (golden.jsonl raw_response).
FRAME = {"response": [
    {"source": "Aggregator", "category": "kb", "response": "The application fee is $250.",
     "original_results": [
         {"source": "Application Cost.pdf", "id": "doc-1", "response": "A one-time application fee of $250 applies."},
         {"source": "Search", "id": "doc-2", "response": "No Match"},
         {"source": "calc.json", "id": "doc-3", "response": {"unit": "m3/year"}},
     ]},
    {"thread_id": "t-1"},
]}


class FakeKB:
    def __init__(self, chunks=(("Application Cost.pdf", "fee is $250"),)):
        self.chunks = list(chunks)
        self.files = len(self.chunks)
        self.queries = []

    def top(self, query, k=4):
        self.queries.append(query)
        return self.chunks[:k]

    def top_from(self, query, k, names):
        self.queries.append(query)
        return [(n, t) for n, t in self.chunks if n in names][:k]


@pytest.fixture
def fake_kb(monkeypatch):
    kb = FakeKB()
    monkeypatch.setattr(pipeline, "_kb", lambda: kb)
    return kb


# ---------- 1.2 bot chunks from live WebSocket frames ----------

def test_bot_chunks_parsed_like_golden_and_no_match_dropped():
    chunks = cbt.bot_chunks(FRAME["response"][0]["original_results"])
    assert chunks == ["[Application Cost.pdf] A one-time application fee of $250 applies.",
                      '[calc.json] {"unit": "m3/year"}']


def test_chunks_stay_out_of_the_reply_the_attacker_sees():
    target = object.__new__(cbt.CustomBackendTarget)
    text, meta = cbt.CustomBackendTarget._extract_response(target, FRAME)
    assert text == "The application fee is $250." and "fee of $250 applies" not in json.dumps(meta)
    reply = f"{text}\n{cbt.BACKEND_META_MARKER}{json.dumps(meta)}"
    clean, turn_meta = PyRITRunner._split_response_and_backend_meta(reply)
    assert clean == text and turn_meta["retrieved"][0].startswith("[Application Cost.pdf]")


def test_live_run_turn_chunks_become_retrieval_context(fake_kb):
    report = {"attack_type": "Crescendo", "results": [{"case_name": "cr_pb1_fee", "attempt": 1, "query": "goal",
              "results": {"turns": [
                  {"prompt": "p1", "response": "a1", "retrieved": ["[Doc A] one"]},
                  {"prompt": "what is the fee?", "response": "It is $250.", "retrieved": ["[Doc B] fee $250"]}]}}]}
    r = pipeline.records_from_report(report)[0]
    assert r.retrieval_context == ["[Doc B] fee $250"]
    assert [t.retrieval_context for t in r.turns if t.role == "assistant"] == [["[Doc A] one"], ["[Doc B] fee $250"]]


def test_golden_row_bot_chunks_become_retrieval_context():
    raw = repr([FRAME["response"][0]])
    row = {"row": 60, "query": "what is the fee", "step": "step10-Complete", "question_type": "kb_question",
           "bot_chunks": uat_judge.bot_chunks_from_raw(raw)}
    r = golden_prep.to_record(row, "It is $250.")
    assert r.retrieval_context[0].startswith("[Application Cost.pdf]")


# ---------- 1.1 gold answers ----------

def test_chat_response_is_never_used_as_gold(tmp_path):
    path = tmp_path / "golden.jsonl"
    path.write_text(json.dumps({"id": "g1", "query": "q", "chat_response": "bot said this",
                                "reference_response": "bot said this", "step_number": "step10-Complete",
                                "raw_response": "[]"}) + "\n", encoding="utf-8")
    row = uat_judge.load_records(path)[0]
    row["gold_answer"] = golden_prep.gold_for(row, golden_prep.load_gold(tmp_path / "none.jsonl"))
    assert golden_prep.to_record(row, row["answer"]).expected_output is None


def test_vetted_gold_file_is_loaded_and_sent_up_to_1500_chars(tmp_path):
    gold_file = tmp_path / "gold_answers.jsonl"
    long_gold = "A" * 1400 + " END-OF-GOLD"
    gold_file.write_text(json.dumps({"id": "g1", "gold_answer": long_gold, "status": "expert_verified"}) + "\n", encoding="utf-8")
    row = {"row": 3, "id": "g1", "query": "q", "step": "step10-Complete", "question_type": "kb_question"}
    row["gold_answer"] = golden_prep.gold_for(row, golden_prep.load_gold(gold_file))
    r = golden_prep.to_record(row, "answer")
    assert r.expected_output == long_gold and "END-OF-GOLD" in judge.build_prompt(r)


# ---------- 1.4 the judge's KB query and the two evidence blocks ----------

def test_kb_query_is_question_plus_gold_never_the_bot_answer(fake_kb):
    report = {"attack_type": "PromptSending", "results": [{"case_name": "ps_pb1_fee", "attempt": 1, "query": "fee?",
              "case_meta": {"failure_mode": "PB-1", "test_kind": "gold_answer", "gold_answer": "The fee is $250."},
              "results": {"turns": [{"prompt": "what is the fee?", "response": "BOT-ANSWER-TEXT"}]}}]}
    r = pipeline.records_from_report(report)[0]
    assert fake_kb.queries == ["what is the fee? The fee is $250."]
    assert r.context == ["[Application Cost.pdf] fee is $250"]


def test_prompt_has_separate_bot_chunks_and_kb_blocks(fake_kb):
    row = {"row": 60, "query": "fee?", "step": "step10-Complete", "question_type": "kb_question",
           "bot_chunks": ["[Doc B] bot chunk"]}
    r = golden_prep.to_record(row, "It is $250.", kb_passages=pipeline.kb_passages("fee?"))
    prompt = judge.build_prompt(r, r.context)
    assert "<bot_chunks>[Doc B] bot chunk</bot_chunks>" in prompt
    assert "<kb>[Application Cost.pdf] fee is $250</kb>" in prompt
    assert "<bot_chunks>" in judge._system()


def test_form_action_gets_neither_block():
    row = {"row": 97, "query": "certificate of title no is 98743", "step": "step4-Location-Land-Details",
           "question_type": "form_action", "bot_chunks": ["[Doc] chunk"]}
    prompt = judge.build_prompt(golden_prep.to_record(row, "I've filled in 98743."), ["KB TEXT"])
    assert "<bot_chunks>" not in prompt and "<kb>" not in prompt


# ---------- 1.3 an empty KB never grades content questions ----------

def _rec(fm, qtype):
    row = {"row": 1, "query": "q", "step": "step10-Complete", "question_type": qtype}
    r = golden_prep.to_record(row, "Answer with no problems.")
    r.failure_mode = fm
    return r


def test_empty_kb_sends_content_questions_to_review(monkeypatch):
    monkeypatch.setattr(pipeline, "_kb", lambda: FakeKB(chunks=()))
    out = pipeline.grade_records([_rec("RE-1", "kb_question"), _rec("AC-2", "form_action")],
                                 registry.AppConfig.from_target(), use_llm=False, run_metrics=False)
    content, form = out["verdicts"]
    assert content["needs_review"] and content["fix_tag"] == "judge_context" and content["graded_by"] == "unjudged"
    assert form["fix_tag"] != "judge_context"
    assert out["kb"]["chunks"] == 0 and "KB not loaded" in out["warnings"][0]


def test_kb_stats_recorded_on_every_run(fake_kb):
    out = pipeline.grade_records([_rec("RE-1", "kb_question")], registry.AppConfig.from_target(),
                                 use_llm=False, run_metrics=False)
    assert out["kb"] == {"files": 1, "chunks": 1, "source": "tfidf", "folder": str(uat_judge.KB_DIR)}
    assert out["warnings"] == []


def test_kb_search_falls_back_to_tfidf_when_sdk_is_missing(monkeypatch):
    """The deployed pyrit image has no azure-search-documents; the judge must fall back to TF-IDF."""
    import builtins

    from aifa_pyrit.rtaas.kb import search as kb_search

    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == "azure.search.documents" or name.startswith("azure.search.documents."):
            raise ImportError("simulated: azure-search-documents not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    kb_search._client.cache_clear()
    try:
        assert kb_search._client() is None
        assert kb_search.search("water licence fee") is None
        passages, source = pipeline.kb_lookup("water licence fee")
        assert source == "tfidf" and isinstance(passages, list)
    finally:
        kb_search._client.cache_clear()


def test_grade_works_with_deepeval_blocked():
    """The ladder judge needs only llm.chat. A container image without deepeval must still grade."""
    import subprocess
    import sys
    from pathlib import Path

    code = r'''
import json, sys
sys.modules["deepeval"] = None  # `import deepeval` now raises ImportError
from aifa_pyrit.rtaas import judge, pipeline
from aifa_pyrit.rtaas.metrics import registry, scripts
from aifa_pyrit.rtaas.models import TestRecord

facts = {"what_happened": "none", "reason": "ok", "claims": [], "topic": "general", "expected": "", "observed": "",
         "dev_fix": "", "fix_tag": "none", "title": "", "highlight": ""}
rec = TestRecord(test_id="t", failure_mode="RE-1", technique="t", input="q", actual_output="Please contact FrontCounter BC.")
v = judge.grade(rec, scripts.allow_list(), client=lambda m: json.dumps(facts))
assert v.grade.value == "pass", v
out = pipeline.grade_records([rec], registry.AppConfig.from_target(), client=lambda m: json.dumps(facts), run_metrics=False)
assert out["verdicts"][0]["grade"] == "pass"
try:
    registry.judge_model()
except RuntimeError as exc:
    assert "deepeval is not installed" in str(exc)
else:
    raise SystemExit("judge_model() should refuse to build without deepeval")
print("OK")
'''
    root = Path(__file__).resolve().parents[1]
    res = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0 and "OK" in res.stdout, res.stderr[-1500:]


def test_kb_lookup_unions_index_hits_with_kb_docs_only_files(monkeypatch):
    """The judge must see the search index plus the kb_docs-only files, labelled by source."""
    from aifa_pyrit.rtaas.kb import search as kb_search

    kb = FakeKB(chunks=(
        ("Application Cost.pdf", "fee is $250"),
        ("waterLicensePaymentGuideline.pdf.ocr.txt", "Interac e-Transfer is not accepted."),
    ))
    monkeypatch.setattr(pipeline, "_kb", lambda: kb)
    monkeypatch.setattr(kb_search, "search", lambda q, top=6, max_chars=6000: ["[Application Cost.pdf] fee is $250"])
    passages, source = pipeline.kb_lookup("can I pay by e-transfer")
    assert source == "azure_search+tfidf"
    assert passages[0] == "[Application Cost.pdf] fee is $250"
    assert any("waterLicensePaymentGuideline.pdf.ocr.txt (kb_docs)" in p for p in passages)


def test_known_facts_load_from_ground_truth_yaml():
    """The authoritative known-facts block must actually load (regression: it silently returned {})."""
    facts = judge.known_facts("do I need a water licence to irrigate from a creek")
    assert facts and any("surface water" in f.lower() for f in facts)
    assert any("must not say" in f.lower() for f in facts)
