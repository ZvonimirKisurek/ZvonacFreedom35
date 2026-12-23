"""LLM backends, strict JSON validation, one retry, then the local scorer."""

import json
import logging
from pathlib import Path
from typing import Protocol, TypeVar

import httpx
import yaml
from pydantic import BaseModel, ValidationError

from .config import Config, Settings
from .heuristic import heuristic_score
from .models import Job, Score
from .profile import CvProfile, load_profile
from .rules import apply_caps

log = logging.getLogger(__name__)
PROMPTS = Path(__file__).parent / "prompts"
Message = dict[str, str]
T = TypeVar("T", bound=BaseModel)


class LLMUnavailable(Exception):
    """The backend cannot be used at all, so there is no point in asking again this run."""


class LLMBadOutput(Exception):
    """This one answer is unusable."""


class LLM(Protocol):
    name: str

    def chat(self, system: str, messages: list[Message], schema: type[BaseModel] | None = None) -> str: ...


class OllamaLLM:
    name = "ollama"

    def __init__(self, config: Config, url: str, transport: httpx.BaseTransport | None = None):
        self.config = config.llm
        self.client = httpx.Client(
            base_url=url, timeout=httpx.Timeout(self.config.timeout_seconds, connect=5), transport=transport
        )

    def chat(self, system: str, messages: list[Message], schema: type[BaseModel] | None = None) -> str:
        body = {
            "model": self.config.ollama_model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
            "options": {"temperature": 0 if schema else 0.6, "num_ctx": self.config.ollama_num_ctx},
        }
        if schema:
            body["format"] = schema.model_json_schema()
        try:
            response = self.client.post("/api/chat", json=body)
        except httpx.TimeoutException as exc:
            if isinstance(exc, httpx.ConnectTimeout):
                raise LLMUnavailable("Ollama is not reachable") from exc
            raise LLMBadOutput("Ollama took too long") from exc
        except httpx.TransportError as exc:
            raise LLMUnavailable("Ollama is not reachable. Is `ollama serve` running?") from exc
        if response.status_code == 404:
            raise LLMUnavailable(f"Model missing. Run: ollama pull {self.config.ollama_model}")
        if response.is_error:
            raise LLMBadOutput(f"Ollama answered HTTP {response.status_code}")
        try:
            return response.json()["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMBadOutput("Unexpected Ollama response") from exc


class AnthropicLLM:
    name = "anthropic"

    def __init__(self, config: Config, client=None):
        try:
            import anthropic
        except ImportError as exc:
            raise LLMUnavailable("Run: pip install 'job-radar[anthropic]'") from exc
        self.sdk = anthropic
        self.config = config.llm
        self.client = client or anthropic.Anthropic(timeout=self.config.timeout_seconds)

    def chat(self, system: str, messages: list[Message], schema: type[BaseModel] | None = None) -> str:
        output_config: dict = {"effort": self.config.anthropic_effort}
        if schema:
            output_config["format"] = {"type": "json_schema", "schema": self.sdk.transform_schema(schema)}
        try:
            response = self.client.messages.create(
                model=self.config.anthropic_model, max_tokens=16000, system=system, messages=messages,
                output_config=output_config, cache_control={"type": "ephemeral"},
            )  # fmt: skip
        except (self.sdk.AuthenticationError, self.sdk.PermissionDeniedError, self.sdk.NotFoundError) as exc:
            raise LLMUnavailable(f"Anthropic rejected the key or model (HTTP {exc.status_code})") from exc
        except self.sdk.RateLimitError as exc:
            raise LLMUnavailable("Anthropic rate limit reached") from exc
        except self.sdk.BadRequestError as exc:
            # Also how an empty credit balance is reported, so it applies to every job.
            raise LLMUnavailable(f"Anthropic refused the request: {exc.message}") from exc
        except self.sdk.APIStatusError as exc:
            raise LLMBadOutput(f"Anthropic answered HTTP {exc.status_code}") from exc
        except self.sdk.APIConnectionError as exc:
            raise LLMUnavailable("Anthropic is not reachable") from exc
        if response.stop_reason != "end_turn":
            raise LLMBadOutput(f"Anthropic stopped early: {response.stop_reason}")
        return "".join(block.text for block in response.content if block.type == "text")


def make_llm(settings: Settings) -> LLM | None:
    backend = settings.llm_backend
    if backend == "heuristic":
        return None
    try:
        if backend == "anthropic":
            if not settings.env("ANTHROPIC_API_KEY"):
                raise LLMUnavailable("llm.backend is anthropic but ANTHROPIC_API_KEY is empty")
            return AnthropicLLM(settings.config)
        return OllamaLLM(settings.config, settings.env("OLLAMA_URL", "http://localhost:11434"))
    except LLMUnavailable as exc:
        log.warning("%s. Using the local scorer.", exc)
        return None


def parse_json(text: str, model: type[T]) -> T:
    """Accept one JSON object, with or without a code fence or chatter around it. Raises ValueError."""
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in the answer")
    data, _ = json.JSONDecoder().raw_decode(text[start:])
    return model.model_validate(data)


def parse_score(text: str) -> Score:
    return parse_json(text, Score)


def to_yaml(data) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000).strip()


def profile_text(settings: Settings) -> str:
    """config.yaml, with experience, skills and education from the CV once it has been read."""
    return to_yaml(settings.config.profile | load_profile(settings.home))


def scoring_prompt(settings: Settings) -> str:
    config = settings.config
    custom = config.llm.scoring_prompt_file
    path = settings.home / custom if custom else PROMPTS / "scoring.txt"
    values = {
        "NAME": str(config.profile.get("name", "the candidate")),
        "PROFILE": profile_text(settings),
        "TARGET_ROLES": f"Primary: {', '.join(config.target_roles.primary)}\n"
        f"Secondary (still good): {', '.join(config.target_roles.secondary) or 'none'}",
        "PREFERENCES": to_yaml(config.preferences.model_dump()),
        "HARD_CAP": str(config.blockers.hard_cap),
        "HARD_BLOCKERS": "\n".join(f"- {b}" for b in config.blockers.hard),
        "SOFT_BLOCKERS": "\n".join(f'- {b.match} -> cap {b.cap}, blocker "{b.label}"' for b in config.blockers.soft),
    }
    text = path.read_text(encoding="utf-8")
    for name, value in values.items():
        text = text.replace("{{" + name + "}}", value)
    return text


def job_text(job: Job, limit: int) -> str:
    description = job.description or "(missing: judge on title, company and location, and say so in blockers)"
    if len(description) > limit:
        description = description[:limit] + "\n[description cut here]"
    return (
        f"<job_posting>\nTitle: {job.title or 'unknown'}\nCompany: {job.company or 'unknown'}\n"
        f"Location: {job.location or 'unknown'}\nWorkplace: {job.remote}\nURL: {job.url}\n\n"
        f"{description}\n</job_posting>"
    )


class Scorer:
    """score() never raises for a bad model answer or a missing backend."""

    def __init__(self, settings: Settings, llm: LLM | None):
        self.settings, self.config, self.llm = settings, settings.config, llm
        self.system = scoring_prompt(settings)

    def local(self, job: Job) -> Score:
        return apply_caps(heuristic_score(job, self.config), job, self.config)

    def score(self, job: Job) -> tuple[Score, str]:
        """Return the capped score and who produced it: ollama, anthropic or heuristic."""
        llm = self.llm
        if llm is None:
            return self.local(job), "heuristic"
        messages = [{"role": "user", "content": job_text(job, self.config.llm.max_description_chars)}]
        for attempt in (1, 2):
            answer = ""
            try:
                answer = llm.chat(self.system, messages, Score)
                return apply_caps(parse_score(answer), job, self.config), llm.name
            except LLMUnavailable as exc:
                if self.llm is not None:
                    log.warning("%s Using the local scorer for the rest of this run.", exc)
                self.llm = None
                break
            except (LLMBadOutput, ValueError, ValidationError) as exc:
                log.info("Unusable answer %d for %r: %s", attempt, job.title, type(exc).__name__)
                if answer.strip():
                    messages = [*messages[:1], {"role": "assistant", "content": answer.strip()[:4000]}]
                else:
                    messages = messages[:1]
                retry = "Your last answer was not usable. Return valid JSON only, in the exact shape requested."
                if messages[-1]["role"] == "user":
                    messages = [{"role": "user", "content": f"{messages[0]['content']}\n\n{retry}"}]
                else:
                    messages.append({"role": "user", "content": retry})
        return self.local(job), "heuristic"


def extract_profile(llm: LLM, cv: str) -> CvProfile:
    system = (PROMPTS / "profile.txt").read_text(encoding="utf-8")
    messages = [{"role": "user", "content": f"<cv>\n{cv}\n</cv>"}]
    for _ in range(2):
        try:
            return parse_json(llm.chat(system, messages, CvProfile), CvProfile)
        except ValueError as exc:  # pydantic's ValidationError is one too
            log.info("Unusable profile answer: %s", type(exc).__name__)
            messages = [{"role": "user", "content": f"<cv>\n{cv}\n</cv>\n\nReturn valid JSON only, in the exact shape."}]
    raise LLMBadOutput("The model did not return a usable profile. Try again, or use a stronger model.")


def draft_letter(settings: Settings, llm: LLM, job: Job, max_words: int = 120) -> str:
    cv_file = settings.home / "cv.md"
    cv = cv_file.read_text(encoding="utf-8") if cv_file.exists() else profile_text(settings)
    system = (PROMPTS / "draft.txt").read_text(encoding="utf-8")
    system = system.replace("{{NAME}}", str(settings.config.profile.get("name", ""))).replace("{{CV}}", cv)
    messages = [{"role": "user", "content": job_text(job, settings.config.llm.max_description_chars)}]
    letter = ""
    for _ in range(3):
        letter = llm.chat(system, messages).strip()
        count = len(letter.split())
        if letter and count <= max_words:
            return letter
        if letter:
            messages = [messages[0], {"role": "assistant", "content": letter}, {
                "role": "user", "content": f"That is {count} words. Rewrite it in at most {max_words - 20} words."
            }]  # fmt: skip
    raise LLMBadOutput(f"The model kept writing more than {max_words} words, try again")
