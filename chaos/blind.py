"""Provider-only replay. All diagnostic tools stay on the offline fixture client."""
import json
import time
from typing import Literal

from pydantic import BaseModel, ValidationError

from app.llm.router import Router


class Prediction(BaseModel):
    category: Literal["code_jvm", "network_config", "cache_mq", "db", "cascading", "unknown"]
    reason: str


class ReplayStop(RuntimeError):
    """Stop sending requests if metering or budget enforcement is uncertain."""


class BlindRouter(Router):
    schemas = {**Router.schemas, "baseline": Prediction}
    prompts = {**Router.prompts, "baseline":
               "Classify the incident from the observations. Return unknown if insufficient."}

    def __init__(self, settings, remaining, deadline):
        super().__init__(settings)
        self.remaining = remaining
        self.deadline = deadline
        self.calls = 0

    def _request(self, model, messages, schema, metrics):
        # Conservative reservation for a byte-based tokenizer plus chat framing.
        reserve = len(json.dumps(messages, ensure_ascii=False).encode()) + 256
        maximum = min(1024, self.remaining - reserve)
        seconds = self.deadline - time.monotonic()
        if maximum < 64 or seconds <= 0 or self.calls >= self.settings.max_steps * 4 + 4:
            raise ReplayStop("request blocked by token, time or call limit")
        self.calls += 1
        result = None
        req_messages = list(messages)
        acc_prompt = 0
        acc_comp = 0
        for attempt in range(3):
            reserve = len(json.dumps(req_messages, ensure_ascii=False).encode()) + 256
            maximum = min(1024, self.remaining - reserve)
            seconds = self.deadline - time.monotonic()
            if maximum < 64 or seconds <= 0:
                raise ReplayStop("request blocked by token, time or call limit")
            try:
                result = super()._request(model, req_messages, schema, metrics,
                                          timeout=min(seconds, 90), max_tokens=maximum)
                if (metrics["usage_source"] != "provider" or
                        not all(type(metrics[k]) is int and metrics[k] >= 0
                                for k in ("prompt_tokens", "completion_tokens")) or metrics["tokens"] <= 0):
                    raise ReplayStop("provider did not supply reliable prompt/completion usage")
                acc_prompt += metrics["prompt_tokens"]
                acc_comp += metrics["completion_tokens"]
                self.remaining -= metrics["tokens"]
                break
            except ReplayStop:
                raise
            except ValidationError as exc:
                if (metrics.get("usage_source") != "provider" or
                        not all(type(metrics.get(k)) is int and metrics[k] >= 0
                                for k in ("prompt_tokens", "completion_tokens")) or metrics.get("tokens", 0) <= 0):
                    raise ReplayStop("provider did not supply reliable prompt/completion usage")
                acc_prompt += metrics["prompt_tokens"]
                acc_comp += metrics["completion_tokens"]
                self.remaining -= metrics["tokens"]
                if attempt == 2 or self.remaining < 256:
                    raise ReplayStop(f"provider or schema failure ({type(exc).__name__})") from None
                err_hint = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:4])
                req_messages.append({
                    "role": "user",
                    "content": f"Your previous JSON failed schema validation ({err_hint}). Return ONLY valid JSON strictly matching the schema.",
                })
            except Exception as exc:
                if attempt < 2 and type(exc).__name__ in ("ReadTimeout", "ConnectTimeout", "RemoteProtocolError"):
                    continue
                raise ReplayStop(f"provider or schema failure ({type(exc).__name__})") from None
        metrics.update(prompt_tokens=acc_prompt, completion_tokens=acc_comp,
                       tokens=acc_prompt + acc_comp, usage_source="provider")
        if time.monotonic() >= self.deadline:
            raise ReplayStop("time budget exhausted")
        if self.remaining < 0:
            raise ReplayStop("provider exceeded the reserved budget")
        return result


def baseline_live(alert, client, router, react):
    observations = {"alert": alert.model_dump()}
    raw = client.fixture["logs"][alert.service]
    observations["logs"] = "\n".join(line for _, line in raw[-(24 if react else 10):])[-(4096 if react else 1200):]
    result = router.ask("baseline", observations)
    if react and result.category == "unknown":
        observations["traces"] = client.query_otel_traces(alert.service, limit=2)
        result = router.ask("baseline", observations)
        return result.category, 2
    return result.category, 1


def usage(tracer, thread, settings):
    trace = tracer.read(thread)
    generations = [s for s in trace["spans"] if s["kind"] == "llm_generation"]
    if not generations or any(s["usage_source"] != "provider" for s in generations):
        raise ReplayStop("incomplete local usage trace")
    priced = all(getattr(settings, s["model_tier"] + "_model_cost_per_1k") > 0 for s in generations)
    return dict(trace_id=trace["trace_id"], calls=len(generations),
                prompt_tokens=sum(s["prompt_tokens"] for s in generations),
                completion_tokens=sum(s["completion_tokens"] for s in generations),
                fast_tokens=trace["fast_tokens"], reasoning_tokens=trace["reasoning_tokens"],
                estimated_cost_usd=trace["total_cost_usd"] if priced else None)

