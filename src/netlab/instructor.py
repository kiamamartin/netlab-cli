"""An optional instructor that explains a graded result in plain words.

It reads only the structured :class:`~netlab.grading.Assessment` and the
objectives of the lab, never the network itself, and its answer is shown next
to the score without changing it: grading stays deterministic.

What was lost, what was found and how to fix it come from the grader, word for
word, so they are always complete and right. A language model adds only one
sentence to each: why it matters. It sees one requirement at a time, which even
a small model does well. The model runs locally under Ollama, over its HTTP
API, so nothing leaves the machine. ``OLLAMA_HOST`` points to the server as for
Ollama itself, and ``NETLAB_INSTRUCTOR_MODEL`` picks the model.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable

from netlab.core.errors import NetLabError
from netlab.grading import Assessment, RequirementResult
from netlab.scenarios.schema import Scenario

DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_MODEL = "llama3.2"
MODEL_ENV = "NETLAB_INSTRUCTOR_MODEL"
TIMEOUT = 180.0  # seconds; a local model on a laptop can be slow

Message = dict[str, str]
Ask = Callable[[list[Message]], str]

SYSTEM_PROMPT = """\
You help students of NetLab, a simulator where they practise Cisco IOS for the \
CCNA. You receive one requirement of a lab that the grader marked as not met, \
with what was expected, what was found and the grader's fix.

Answer with one sentence of at most 30 words that explains what this setting or \
check does in general, the way a CCNA textbook would, and why a network needs \
it. Do not repeat the fix or give commands, do not mention points, and do not \
name devices, addresses or settings that are not in the data. Plain text, no \
introduction."""


class InstructorUnavailable(NetLabError):
    """The local model could not be reached or did not answer."""


def build_messages(result: RequirementResult) -> list[Message]:
    """The request about one requirement: only what the grader found.

    The objectives of the whole lab are left out: small models mixed them in.
    """
    lines = [
        f"Requirement not met: {result.description or result.requirement_id}",
        f"Expected: {result.expected}",
        f"Found: {result.actual}",
    ]
    if result.detail:
        lines.append(f"Fix: {result.detail}")
    lines += ["", "In one sentence: why does this requirement matter?"]
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(lines)},
    ]


def _host() -> str:
    host = os.environ.get("OLLAMA_HOST", "").strip().rstrip("/") or DEFAULT_HOST
    if "://" not in host:
        host = f"http://{host}"
    if host.count(":") == 1:  # no port given
        host += ":11434"
    return host


def model_name() -> str:
    return os.environ.get(MODEL_ENV, "").strip() or DEFAULT_MODEL


def ask_ollama(messages: list[Message]) -> str:
    """Send the request to the local Ollama server and return its answer."""
    host, model = _host(), model_name()
    request = urllib.request.Request(
        f"{host}/api/chat",
        data=json.dumps({"model": model, "messages": messages, "stream": False}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise InstructorUnavailable(
                f"The model {model} is not installed. Run: ollama pull {model}"
            ) from exc
        raise InstructorUnavailable(f"Ollama answered with HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise InstructorUnavailable(
            f"No answer from Ollama at {host}. Start it with: ollama serve"
        ) from exc
    except ValueError as exc:
        raise InstructorUnavailable("Ollama sent an answer that is not JSON") from exc
    content = (answer.get("message") or {}).get("content", "").strip()
    if not content:
        raise InstructorUnavailable("Ollama sent an empty answer")
    return content


def explain(scenario: Scenario, assessment: Assessment, ask: Ask = ask_ollama) -> str:
    """Each lost requirement as the grader sees it, with why it matters."""
    if assessment.earned_points >= assessment.total_points:
        return "Full marks: every requirement is met, so there is nothing to explain."
    items = []
    for result in assessment.results:
        if result.points_earned >= result.points_possible:
            continue
        why = " ".join(ask(build_messages(result)).split())  # one line
        lines = [
            f"- {result.description or result.requirement_id} "
            f"({result.points_earned}/{result.points_possible})",
            f"  Found: {result.actual}",
        ]
        if result.detail:
            lines.append(f"  Fix: {result.detail}")
        lines.append(f"  Why: {why}")
        items.append("\n".join(lines))
    return "\n\n".join(items)


__all__ = [
    "DEFAULT_MODEL",
    "InstructorUnavailable",
    "MODEL_ENV",
    "SYSTEM_PROMPT",
    "ask_ollama",
    "build_messages",
    "explain",
    "model_name",
]
