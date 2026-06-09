from pathlib import Path
from unittest.mock import MagicMock
from datalayer.sql_generation.planner import LLMPlanner
from datalayer.sql_generation.agent import QuestionAgent

def test_question_agent_flow():
    # Mock dependencies
    mock_llm_client = MagicMock()
    mock_llm_client.side_effect = [
        "RELATED", # Relevance Check
        "SELECT count(*) FROM maintenance WHERE service_type = 'oil_change';" # Planner
    ]
    
    # Mock Sensor/Gateway
    mock_sensor = MagicMock()
    mock_result = MagicMock()
    mock_result.rows = [(53,)]
    mock_sensor.execute_aggregate.return_value = mock_result
    
    # Mock Planner
    planner = LLMPlanner(Path("out"), mock_llm_client)
    
    # Integrated Agent
    agent = QuestionAgent(planner, mock_sensor, Path("out_llm"))
    
    # Test Question
    answer = agent.ask("How many oil changes were performed in 2026?", None)
    
    assert "53" in answer
    
    # Verify logging
    import json
    session_dirs = list(Path("out_llm").glob("session_*"))
    assert len(session_dirs) >= 1
    latest_session = max(session_dirs, key=lambda p: p.name)
    query_file = latest_session / "query_1.json"
    assert query_file.exists()
    
    logged_data = json.loads(query_file.read_text())
    assert "metadata_used" in logged_data
    assert logged_data["question"] == "How many oil changes were performed in 2026?"
    print(f"\nHistory logged to: {query_file}")


def test_question_agent_pii_blocking_integrated():
    # Mock LLM client returns RELATED for relevance, then projects customer email
    mock_llm_client = MagicMock()
    mock_llm_client.side_effect = [
        "RELATED",
        "SELECT email FROM customers;"
    ]
    
    mock_sensor = MagicMock()
    planner = LLMPlanner(Path("out"), mock_llm_client)
    
    agent = QuestionAgent(planner, mock_sensor, Path("out_llm"))
    
    # The agent should validate and block this query from executing
    answer = agent.ask("Show all customer email addresses", None)
    
    assert "blocked by the privacy policy" in answer
    assert "email" in answer
    
    # The sensor should NEVER have been called to execute the SQL
    mock_sensor.execute_aggregate.assert_not_called()


def test_question_agent_refusal_on_ambiguous():
    # Mock LLM client returns RELATED for relevance, then ambiguous refusal for planner
    mock_llm_client = MagicMock()
    mock_llm_client.side_effect = [
        "RELATED",
        "REFUSE: AMBIGUOUS (possibilities: customers, dealerships)"
    ]
    
    mock_sensor = MagicMock()
    planner = LLMPlanner(Path("out"), mock_llm_client)
    
    agent = QuestionAgent(planner, mock_sensor, Path("out_llm"))
    
    # The agent should gracefully handle the REFUSE message and show the possibilities
    answer = agent.ask("how many are from japan", None)
    
    assert "ambiguous" in answer.lower()
    assert "possibilities: customers, dealerships" in answer.lower()
    
    # The sensor should NEVER have been called to execute SQL
    mock_sensor.execute_aggregate.assert_not_called()


