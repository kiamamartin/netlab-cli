"""The instructor: what it is told, and how it talks to Ollama."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from netlab import instructor
from netlab.grading import grade
from netlab.instructor import InstructorUnavailable, ask_ollama, build_messages, explain
from netlab.ios.machine import CliSession
from netlab.scenarios import build_initial_state, load_scenario_file

LAB = load_scenario_file(
    Path(__file__).parents[2] / "scenarios" / "switching" / "ccna-portsec-001.yaml"
)


def _graded(*commands: str):  # type: ignore[no-untyped-def]
    state = build_initial_state(LAB)
    session = CliSession(state, "SW1")
    for command in ("enable", "conf t", *commands):
        session.execute(command)
    return grade(LAB, state)


class TestMessages:
    def test_objectives_and_only_what_was_lost(self) -> None:
        assessment = _graded(
            "int gi0/1", "switchport mode access", "switchport port-security",
            "switchport port-security mac-address sticky",
        )
        system, user = build_messages(LAB, assessment)
        assert system == {"role": "system", "content": instructor.SYSTEM_PROMPT}
        text = user["content"]
        assert user["role"] == "user"
        assert f"Score: {assessment.earned_points} of 100" in text
        assert all(objective in text for objective in LAB.objectives)
        lost = [r for r in assessment.results if r.points_earned < r.points_possible]
        kept = [r for r in assessment.results if r not in lost]
        assert lost and kept
        for number, result in enumerate(lost, start=1):
            assert f"{number}. {result.description} (" in text
            assert f"expected: {result.expected}" in text
            assert f"hint: {result.detail}" in text
        assert all(result.description not in text for result in kept)
        last = f"Explain all {len(lost)} requirements above, one item each, in this order."
        assert text.endswith(last)

    def test_full_marks_need_no_model(self) -> None:
        assessment = _graded()
        full = assessment.model_copy(update={"earned_points": assessment.total_points})

        def never(messages: list[dict[str, str]]) -> str:
            raise AssertionError("asked")

        assert explain(LAB, full, ask=never).startswith("Full marks")

    def test_the_answer_is_passed_on(self) -> None:
        asked: list[list[dict[str, str]]] = []

        def ask(messages: list[dict[str, str]]) -> str:
            asked.append(messages)
            return "Port security is off on Gi0/1."

        assessment = _graded()
        assert explain(LAB, assessment, ask=ask) == "Port security is off on Gi0/1."
        assert asked == [build_messages(LAB, assessment)]


class _Ollama(BaseHTTPRequestHandler):
    """Answers like Ollama's /api/chat; the status and reply are set per test."""

    status = 200
    reply: object = {"message": {"role": "assistant", "content": "  Look at Gi0/1.  "}}
    received: list[dict[str, object]] = []

    def do_POST(self) -> None:  # noqa: N802 - the name http.server calls
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).received.append({"path": self.path, **json.loads(body)})
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(self.reply).encode())

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[_Ollama]]:
    handler = type("Handler", (_Ollama,), {"received": []})
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("OLLAMA_HOST", f"127.0.0.1:{server.server_port}")
    monkeypatch.delenv(instructor.MODEL_ENV, raising=False)
    yield handler
    server.shutdown()
    server.server_close()


class TestOllama:
    def test_asks_the_chat_api_and_returns_the_answer(self, ollama: type[_Ollama]) -> None:
        messages = [{"role": "user", "content": "Why?"}]
        assert ask_ollama(messages) == "Look at Gi0/1."
        assert ollama.received == [{
            "path": "/api/chat", "model": instructor.DEFAULT_MODEL,
            "messages": messages, "stream": False,
        }]

    def test_the_model_can_be_chosen(
        self, ollama: type[_Ollama], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(instructor.MODEL_ENV, "qwen2.5:7b")
        ask_ollama([{"role": "user", "content": "Why?"}])
        assert ollama.received[0]["model"] == "qwen2.5:7b"

    def test_a_missing_model_says_how_to_get_it(self, ollama: type[_Ollama]) -> None:
        ollama.status, ollama.reply = 404, {"error": "model 'llama3.2' not found"}
        with pytest.raises(InstructorUnavailable, match="ollama pull llama3.2"):
            ask_ollama([{"role": "user", "content": "Why?"}])

    def test_an_empty_answer_is_an_error(self, ollama: type[_Ollama]) -> None:
        ollama.reply = {"message": {"role": "assistant", "content": " "}}
        with pytest.raises(InstructorUnavailable, match="empty"):
            ask_ollama([{"role": "user", "content": "Why?"}])

    def test_no_server_says_how_to_start_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        with HTTPServer(("127.0.0.1", 0), _Ollama) as unused:
            port = unused.server_port  # closed again, so nothing listens there
        monkeypatch.setenv("OLLAMA_HOST", f"http://127.0.0.1:{port}")
        with pytest.raises(InstructorUnavailable, match="ollama serve"):
            ask_ollama([{"role": "user", "content": "Why?"}])


@pytest.mark.parametrize(
    ("value", "host"),
    [
        ("", "http://127.0.0.1:11434"),
        ("0.0.0.0", "http://0.0.0.0:11434"),
        ("lab-pc:8080", "http://lab-pc:8080"),
        ("https://ollama.example/", "https://ollama.example:11434"),
        ("http://10.0.0.5:11434", "http://10.0.0.5:11434"),
    ],
)
def test_ollama_host_as_ollama_reads_it(
    value: str, host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", value)
    assert instructor._host() == host
