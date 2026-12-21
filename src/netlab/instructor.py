"""An optional instructor that explains a graded result in plain words.

It reads only the structured :class:`~netlab.grading.Assessment` and the
objectives of the lab, never the network itself, and its answer is shown next
to the score without changing it: grading stays deterministic.

The explanation comes from a language model that runs locally under Ollama,
over its HTTP API, so nothing leaves the machine. ``OLLAMA_HOST`` points to
the server as for Ollama itself, and ``NETLAB_INSTRUCTOR_MODEL`` picks the model.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable

from netlab.core.errors import NetLabError
from netlab.grading import Assessment
from netlab.scenarios.schema import Scenario

DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_MODEL = "llama3.2"
MODEL_ENV = "NETLAB_INSTRUCTOR_MODEL"
TIMEOUT = 180.0  # seconds; a local model on a laptop can be slow

Message = dict[str, str]
Ask = Callable[[list[Message]], str]

SYSTEM_PROMPT = """\
You are the instructor of NetLab, a simulator where students practise Cisco IOS \
for the CCNA. A student has submitted a lab. You receive its objectives and a \
numbered list of the requirements the grader marked as not met, each with what \
was expected, what was found and the grader's hint.

Write one item for every numbered requirement, in the same order, and skip none. \
Each item starts with "- " and the device and interface, then says in two or \
three sentences: what is wrong, taken from "found"; why the objective needs it; \
and what to check or change, taken from the hint, with the `show` command that \
shows it. If one fault explains several requirements, say so in each of them.

Base every fact on the data. Explain how a feature works in at most one \
sentence, and only with what you are sure of; never claim what happens when a \
setting is missing. Do not write out the whole configuration: the student should \
do the work. The grader is always right about what is met and about the points: \
never contradict it, give points, or promise a score. Do not invent devices, \
addresses or faults.

Plain text for a terminal: no introduction, no summary at the end, no headings, \
no tables, no Markdown emphasis."""


class InstructorUnavailable(NetLabError):
    """The local model could not be reached or did not answer."""


def build_messages(scenario: Scenario, assessment: Assessment) -> list[Message]:
    """The request: the objectives and every requirement not fully met."""
    lines = [
        f"Lab: {scenario.id} - {scenario.title}",
        f"Score: {assessment.earned_points} of {assessment.total_points}",
        "",
        "Objectives:",
        *(f"- {objective}" for objective in scenario.objectives),
        "",
        "Requirements not met:",
    ]
    lost = [r for r in assessment.results if r.points_earned < r.points_possible]
    for number, result in enumerate(lost, start=1):
        lines += [
            f"{number}. {result.description or result.requirement_id} "
            f"({result.category}, {result.points_earned} of {result.points_possible} points)",
            f"  expected: {result.expected}",
            f"  found: {result.actual}",
        ]
        if result.detail:
            lines.append(f"  hint: {result.detail}")
    # Small models follow the last line best: name the count, so none is skipped.
    lines += ["", f"Explain all {len(lost)} requirements above, one item each, in this order."]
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
    """Plain words about what the last submit lost, or why nothing was lost."""
    if assessment.earned_points >= assessment.total_points:
        return "Full marks: every requirement is met, so there is nothing to explain."
    return ask(build_messages(scenario, assessment))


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
