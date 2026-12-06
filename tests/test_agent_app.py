from inventory_agent.agent_app import (
    _tool_error_message,
    run_inline_graph_self_test,
    thread_id_for_run,
    validate_session_pooler_uri,
)


def test_tool_error_message_includes_detail_and_redacts_secrets(monkeypatch):
    secret = "test-secret-value-that-must-not-appear"
    monkeypatch.setenv("SUPABASE_KEY", secret)
    message = _tool_error_message(TypeError(f"serialization failed; key={secret}"))
    assert "TypeError: serialization failed" in message
    assert "[REDACTED]" in message
    assert secret not in message
    assert "the write may already have completed" in message


def test_scripted_graph_routes_tools_and_blocks_analysis_write():
    result = run_inline_graph_self_test()
    assert result == {
        "model_calls": 3,
        "tool_count": 14,
        "tool_results": 2,
        "analysis_write_blocked": True,
        "external_api_calls": 0,
    }


def test_thread_id_is_stable_per_run_and_changes_after_reset():
    first = {"scenario": "disruption", "run_id": "run-a"}
    same_run = {"scenario": "disruption", "run_id": "run-a"}
    next_run = {"scenario": "disruption", "run_id": "run-b"}
    assert thread_id_for_run(first) == thread_id_for_run(same_run)
    assert thread_id_for_run(first) != thread_id_for_run(next_run)


def test_session_pooler_uri_requires_ssl_port_5432():
    validate_session_pooler_uri("postgresql://example@aws-1-ap-northeast-1.pooler.supabase.com:5432/postgres?sslmode=require")
    for invalid in (
        "postgresql://example@db.example.com:5432/postgres?sslmode=require",
        "postgresql://example@aws-0-us-east-1.pooler.supabase.com:6543/postgres?sslmode=require",
        "postgresql://example@aws-0-us-east-1.pooler.supabase.com:5432/postgres",
    ):
        try:
            validate_session_pooler_uri(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid session-pooler URI was accepted")
