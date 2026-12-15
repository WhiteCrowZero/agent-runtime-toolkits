"""Observe Mini's existing LiteLLM extension points without changing its retry loop."""

import json

from minisweagent.models.litellm_model import BASH_TOOL, LitellmModel

from agent_runtime_toolkits.collectors.boundaries import byte_count, context_size, observer


def _usage(response):
    usage = response.get("usage") or {}

    def detail(group, field):
        value = usage.get(group)
        return value.get(field) if isinstance(value, dict) else getattr(value, field, None)

    return {
        "provider_request_id": response.get("request_id"), "response_id": response.get("id"),
        "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"), "cached_tokens": detail("prompt_tokens_details", "cached_tokens"),
        "cache_write_tokens": detail("prompt_tokens_details", "cache_write_tokens"),
        "reasoning_tokens": detail("completion_tokens_details", "reasoning_tokens"),
    }


class ObservedLiteLLMModel(LitellmModel):
    def __init__(self, *, token_prices, **kwargs):
        # YAML may parse scientific notation such as 1e-05 as a string.
        self.token_prices = {key: float(value) for key, value in token_prices.items()}
        with observer.span("model_init"):
            super().__init__(**kwargs)

    def _calculate_cost(self, response):
        # Gateway aliases may have no entry in LiteLLM's model catalog.
        usage = response.get("usage") or {}
        cost = ((usage.get("prompt_tokens") or 0) * self.token_prices["input_cost_per_token"]
                + (usage.get("completion_tokens") or 0) * self.token_prices["output_cost_per_token"])
        if cost <= 0:
            raise ValueError("Missing token usage for Mini-SWE budget enforcement")
        return {"cost": cost}

    def query(self, messages, **kwargs):
        if not observer.turn:
            with observer.span("session_ready"):
                pass
        observer.turn += 1
        self.attempt = 0
        observer.request_id = None
        with observer.span("model_turn") as turn:
            message = super().query(messages, **kwargs)
            extra = message.get("extra", {})
            turn.update(cost=extra.get("cost"), action_count=len(extra.get("actions", [])),
                        request_id=observer.request_id)
            return message

    def _prepare_messages_for_api(self, messages):
        self.attempt += 1
        observer.request_id = f"{observer.turn}.{self.attempt}"
        with observer.span("context_prepare"):
            prepared = super()._prepare_messages_for_api(messages)
        with observer.span("context_measure") as context:
            try:
                if not observer.path:
                    return prepared
                context.update(context_size(prepared), tool_definition_bytes=byte_count([BASH_TOOL]))
                if observer.path:
                    trajectory = observer.path.with_name("trajectory.json")
                    context["trajectory_bytes_at_request"] = trajectory.stat().st_size if trajectory.is_file() else None
            except (TypeError, ValueError, OverflowError, OSError):
                context["status"] = "unavailable"
        return prepared

    def _query(self, messages, **kwargs):
        with observer.span("model_request", attempt=self.attempt, model=self.config.model_name) as request:
            response = super()._query(messages, **kwargs)
            try:
                request.update(_usage(response))
            except (AttributeError, TypeError):
                request["usage_available"] = False
            return response

    def _parse_actions(self, response):
        with observer.span("parse_actions") as result:
            actions = super()._parse_actions(response)
            result["tool_call_ids"] = [action.get("tool_call_id") for action in actions]
            return actions

    def format_observation_messages(self, message, outputs, template_vars=None):
        if not observer.path:
            return super().format_observation_messages(message, outputs, template_vars)
        with observer.span("format_observations") as result:
            messages = super().format_observation_messages(message, outputs, template_vars)
            observations = []
            for item in messages:
                content = item.get("content")
                extra = item.get("extra", {})
                record = {
                    "tool_call_id": item.get("tool_call_id"), "observation_returncode": extra.get("returncode"),
                    "placeholder": extra.get("exception_info") == "action was not executed",
                }
                try:
                    record["observation_bytes"] = byte_count(content)
                    # Only take explicit truncation information from the observation template.
                    if isinstance(content, str) and '"elided_chars"' in content:
                        body = json.loads(content)
                        omitted = body.get("elided_chars")
                        if type(omitted) is int and omitted >= 0:
                            record["elided_chars"] = omitted
                            raw = extra.get("raw_output")
                            head, tail = body.get("output_head"), body.get("output_tail")
                            if (isinstance(raw, str) and isinstance(head, str) and isinstance(tail, str)
                                    and raw.startswith(head) and raw.endswith(tail)
                                    and len(raw) - len(head) - len(tail) == omitted):
                                record["elided_bytes"] = byte_count(raw[len(head):len(head) + omitted])
                except (ValueError, AttributeError, TypeError):
                    pass
                observations.append(record)
            result["observations"] = observations
            return messages
