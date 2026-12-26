import builtins
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from tradingagents.observability import (
    LocalJSONLTracer,
    NoOpTracer,
    collect_evidence_ids,
    create_tracer,
)


def _config(tmp_path, **overrides):
    config = {
        "local_tracing_enabled": True,
        "external_tracing_enabled": False,
        "trace_output_path": str(tmp_path / "trace.jsonl"),
        "trace_max_bytes": 1_000_000,
        "trace_capture_content": False,
        "llm_provider": "test-provider",
        "quick_think_llm": "test-model",
        "observability_pricing": {},
        "api_key": "should-not-be-logged",
    }
    config.update(overrides)
    return config


def test_disabled_tracer_is_noop(tmp_path):
    tracer = create_tracer(
        _config(tmp_path, local_tracing_enabled=False, external_tracing_enabled=False)
    )
    assert isinstance(tracer, NoOpTracer)
    assert tracer.start_run(ticker="TEST", analysis_date="2024-01-01") is None
    tracer.record("anything", api_key="secret")
    assert not (tmp_path / "trace.jsonl").exists()


def test_evidence_id_collection_handles_none_and_malformed_entries():
    assert collect_evidence_ids(None) == []
    assert collect_evidence_ids("not-a-list") == []
    assert collect_evidence_ids(
        [None, "bad", {"other": "value"}, {"evidence_id": "EVID-VALID"}]
    ) == ["EVID-VALID"]


def test_local_tracer_emits_json_and_redacts_secrets(tmp_path):
    tracer = LocalJSONLTracer(tmp_path / "trace.jsonl", config=_config(tmp_path))
    tracer.start_run(ticker="TEST", analysis_date="2024-01-01")
    tracer.record(
        "custom",
        api_key="secret",
        authorization="Bearer abcdefghijklmnop",
        nested={"password": "hidden"},
    )
    tracer.end_run(status="completed")
    records = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    assert [record["event_type"] for record in records] == [
        "graph_start",
        "custom",
        "graph_end",
    ]
    assert records[1]["api_key"] == "[REDACTED]"
    assert records[1]["authorization"] == "[REDACTED]"
    assert records[1]["nested"]["password"] == "[REDACTED]"


def test_node_failure_and_missing_token_metadata_are_recorded(tmp_path):
    tracer = LocalJSONLTracer(tmp_path / "trace.jsonl", config=_config(tmp_path))
    tracer.start_run(ticker="TEST", analysis_date="2024-01-01")
    callback = tracer.callback
    callback.on_chain_start({}, {}, run_id="node-1", name="Operational Signals Analyst")
    callback.on_chain_error(RuntimeError("boom"), run_id="node-1")
    callback.on_llm_start({}, ["prompt"], run_id="llm-1")
    callback.on_llm_end(SimpleNamespace(generations=[]), run_id="llm-1")
    records = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    error = next(record for record in records if record["event_type"] == "node_error")
    llm_end = next(record for record in records if record["event_type"] == "llm_end")
    assert error["exception_type"] == "RuntimeError"
    assert llm_end["token_metadata_available"] is False
    assert llm_end["estimated_cost"] is None


def test_external_dependency_is_optional(monkeypatch, tmp_path):
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "langsmith":
            raise ImportError("missing")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    with pytest.raises(RuntimeError, match="observability"):
        create_tracer(
            _config(
                tmp_path,
                local_tracing_enabled=False,
                external_tracing_enabled=True,
            )
        )


@pytest.mark.parametrize(
    "text",
    [
        "500 Server Error for url: https://api.stlouisfed.org/fred/series?series_id=GDP&api_key=SECRET12345&file_type=json",
        "Max retries exceeded with url: /query?function=OVERVIEW&symbol=IBM&apikey=SECRET12345",
        "400 for url: https://generativelanguage.googleapis.com/v1beta/models/m:generateContent?key=SECRET12345",
        "headers={'x-api-key': 'SECRET12345', 'accept': '*/*'}",
        '{"access_token": "SECRET12345"}',
        "Authorization: Bearer SECRET12345",
        "Incorrect API key provided: sk-proj-SECRET12345",
        "API key not valid: AIzaSySECRET12345SECRET12345SECRET12345",
    ],
)
def test_keys_inside_error_messages_are_redacted(tmp_path, text):
    tracer = LocalJSONLTracer(tmp_path / "trace.jsonl", config=_config(tmp_path))
    tracer.callback.on_tool_error(RuntimeError(text), run_id="tool-1")
    written = (tmp_path / "trace.jsonl").read_text()
    assert "SECRET12345" not in written
    assert "[REDACTED]" in written


def test_redaction_keeps_what_is_not_a_secret(tmp_path):
    tracer = LocalJSONLTracer(tmp_path / "trace.jsonl", config=_config(tmp_path))
    message = "404 for url: https://api.example.com/v1?symbol=IBM&keyword=backlog (max_tokens=500)"
    tracer.callback.on_tool_error(RuntimeError(message), run_id="tool-1")
    assert json.loads((tmp_path / "trace.jsonl").read_text())["error_message"] == message


@pytest.mark.parametrize("name_field", ["model_name", "model"])
def test_calls_are_recorded_and_priced_under_the_model_that_ran(tmp_path, name_field):
    pricing = {
        "test-model": {"input_per_million": 1, "output_per_million": 1},
        "deep-model": {"input_per_million": 10, "output_per_million": 10},
    }
    tracer = LocalJSONLTracer(
        tmp_path / "trace.jsonl", config=_config(tmp_path, observability_pricing=pricing)
    )
    message = AIMessage(
        "", usage_metadata={"input_tokens": 500_000, "output_tokens": 500_000, "total_tokens": 1_000_000}
    )
    response = SimpleNamespace(generations=[[SimpleNamespace(message=message)]])
    tracer.callback.on_llm_start({}, ["p"], run_id="1", invocation_params={name_field: "deep-model"})
    tracer.callback.on_llm_start({}, ["p"], run_id="2")
    tracer.callback.on_llm_end(response, run_id="1")
    tracer.callback.on_llm_end(response, run_id="2")
    records = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    assert [r["model_identifier"] for r in records[:2]] == ["deep-model", "test-model"]
    assert [r["estimated_cost"] for r in records[2:]] == [10, 1]
