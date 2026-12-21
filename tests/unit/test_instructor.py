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


def _lost(assessment):  # type: ignore[no-untyped-def]
    return [r for r in assessment.results if r.points_earned < r.points_possible]


HALF_DONE = (
    "int gi0/1", "switchport mode access", "switchport port-security",
    "switchport port-security mac-address sticky",
)


class TestMessages:
    def test_one_requirement_and_nothing_else(self) -> None:
        result = _lost(_graded(*HALF_DONE))[0]
        system, user = build_messages(result)
        assert system == {"role": "system", "content": instructor.SYSTEM_PROMPT}
        text = user["content"]
        assert user["role"] == "user"
        assert all(objective not in text for objective in LAB.objectives)  # they distracted
        assert f"Requirement not met: {result.description}" in text
        assert f"Expected: {result.expected}" in text
        assert f"Found: {result.actual}" in text
        assert f"Fix: {result.detail}" in text
        assert text.endswith("In one sentence: why does this requirement matter?")

    def test_full_marks_need_no_model(self) -> None:
        assessment = _graded()
        full = assessment.model_copy(update={"earned_points": assessment.total_points})

        def never(messages: list[dict[str, str]]) -> str:
            raise AssertionError("asked")

        assert explain(LAB, full, ask=never).startswith("Full marks")

    def test_the_grader_speaks_and_the_model_only_says_why(self) -> None:
        asked: list[list[dict[str, str]]] = []

        def ask(messages: list[dict[str, str]]) -> str:
            asked.append(messages)
            return f"  Reason {len(asked)}\nsplit over lines. "

        assessment = _graded(*HALF_DONE)
        lost = _lost(assessment)
        assert len(lost) == 3
        text = explain(LAB, assessment, ask=ask)
        assert asked == [build_messages(result) for result in lost]  # each one, in order
        items = text.split("\n\n")
        assert len(items) == len(lost)
        for number, (item, result) in enumerate(zip(items, lost, strict=True), start=1):
            assert item == "\n".join([
                f"- {result.description} ({result.points_earned}/{result.points_possible})",
                f"  Found: {result.actual}",
                f"  Fix: {result.detail}",
                f"  Why: Reason {number} split over lines.",
            ])

    def test_a_failing_model_stops_the_explanation(self) -> None:
        def ask(messages: list[dict[str, str]]) -> str:
            raise InstructorUnavailable("No answer from Ollama")

        with pytest.raises(InstructorUnavailable):
            explain(LAB, _graded(*HALF_DONE), ask=ask)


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
