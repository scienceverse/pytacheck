"""Test doubles for the power-module tests."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any


class FakeChat:
    """Stands in for the model (the R tests mock ``ellmer::chat()``)."""

    def __init__(
        self,
        chat_structured: Callable[[str, Any], Any] | None = None,
        chat: Callable[[str], str] | None = None,
    ) -> None:
        self._structured = chat_structured
        self._chat = chat

    def chat_structured(self, text: str, type: Any) -> Any:
        if self._structured is None:
            raise RuntimeError("attempt to apply non-function")
        return self._structured(text, type)

    def chat(self, text: str) -> str:
        if self._chat is None:
            raise RuntimeError("attempt to apply non-function")
        return self._chat(text)

    def complete(
        self,
        model: str,
        system: str,
        user: str,
        type: Any = None,
        params: Any = None,
        api_args: Any = None,
    ) -> Any:
        """The seam :func:`metacheck.llm._backend.complete`: the reply, as the model's JSON."""
        return self.chat(user) if type is None else self.chat_structured(user, type)


def structured_lookup(lookup: Mapping[str, list[dict[str, Any]]]) -> FakeChat:
    """R ``.mock_structured_chat(lookup)``: the power analyses of the first key found in the text."""

    def reply(text: str, type: Any) -> Any:
        found = next((value for key, value in lookup.items() if key in text), [])
        return {"power_analyses": found}

    return FakeChat(chat_structured=reply)


def has(mo: Any, text: str) -> bool:
    """Whether *text* is in the prose of the report."""
    return any(text in b for b in mo.report if isinstance(b, str))


def _class(whose_study: str, role: str) -> dict[str, str]:
    return {"quote": "", "whose_study": whose_study, "role": role, "explanation": ""}


#: the answers to the first question of the module: whose study a paragraph is about, and its role
SET_OUT = _class("own_study", "set_out")
REFERS_BACK = _class("own_study", "refers_back")
REMARK = _class("own_study", "remark")
OTHER_STUDIES = _class("other_studies", "set_out")
TEACHING = _class("methods_or_example", "set_out")
NO_POWER = _class("none", "none")


def is_classification(system: str) -> bool:
    """Whether a request is the first question (R ``.is_classification()``)."""
    return "whose_study" in system


class Classified(FakeChat):
    """R ``.classified(constructor, answer)``: *answer* (or ``answer(text)``) for the first
    question of each paragraph, and the values from *fake*."""

    def __init__(
        self, fake: FakeChat, answer: dict[str, str] | Callable[[str], Any] = SET_OUT
    ) -> None:
        self._fake = fake
        self._answer = answer

    def complete(self, model: str, system: str, user: str, *args: Any, **kwargs: Any) -> Any:
        if is_classification(system):
            return self._answer(user) if callable(self._answer) else self._answer
        return self._fake.complete(model, system, user, *args, **kwargs)


class PromptOnly(FakeChat):
    """A provider that refuses structured output and answers the same questions in text."""

    def __init__(
        self,
        chat: Callable[[str], str],
        answer: dict[str, str] | Callable[[str], Any] = SET_OUT,
    ) -> None:
        super().__init__(chat=chat)
        self._answer = answer
        #: the system prompts of the text requests
        self.prompts: list[str] = []

    def complete(
        self, model: str, system: str, user: str, type: Any = None, *args: Any, **kwargs: Any
    ) -> Any:
        if type is not None:
            raise RuntimeError("HTTP 400: json_validate_failed")
        self.prompts.append(system)
        if is_classification(system):
            answer = self._answer(user) if callable(self._answer) else self._answer
            return f"```json\n{json.dumps(answer)}\n```"
        return self.chat(user)
