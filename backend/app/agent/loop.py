"""The agent loop: model -> tools -> model ... until a valid submit_answer, or the step cap.

    messages = [system prompt, question]
    for step in 1..max_steps:                    one step = one model call
        reply = call_model(messages, tools)      the gate + retries + model, in production
        broken reply?   one corrective message; the same problem twice fails the run
        narration?      trace it as model_note
        each tool call, in order:
            MCP tool               run it; the result (or its error) goes back as a `tool` message
            submit_answer          validate; valid -> rule check -> finished
            ask_user_clarification stop: needs_clarification; the user's answer resumes the
                                   saved conversation later (`resume`, T043)
    no answer after max_steps -> failed: step_limit, or tool_error_unrecovered when every
                                 tool call in the last 3 steps failed (D43)

At most max_tool_calls_per_reply MCP tool calls run per reply (D42, provisional); the rest
get an error reply, because the API needs one `tool` message per tool call.

Everything outside the loop comes in as an argument, so tests use fakes and the executor
passes the real things:
    call_model(messages, tools, step)   ModelGate + call_model + SarvamModel
    tools.call(name, arguments)         the MCP client
    emit(type, payload)                 append_event (redacted, numbered trace)
    check_rule(rule=..., ...)           rules.verify.verify_playlist

Broken replies, each costing a step (research R1/R2; the cut-off case was found in the
Phase 2 laptop check):
    raw_tool_text   tool-call markup written as text (SarvamModel flags it as malformed).
                    Never treated as an answer and never fed back to the model.
    cut_off         finish_reason "length" with no tool call: max_tokens ran out, often on
                    hidden reasoning. Billed, but never an answer.
    no_tool_call    plain text. A run only ends through submit_answer.
    invalid_answer  submit_answer that breaks contracts/answer-schema.md.

reasoning_content is always kept in the run's stored messages. It is sent back on later
calls only when resend_reasoning is on (the default, decision D40).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from app.agent.model import ModelError, ModelReply

LOCAL_TOOLS = {"submit_answer", "ask_user_clarification"}
KINDS = ("recommendation", "comparison", "other")

NUDGES = {
    "raw_tool_text": ("Your last reply wrote a tool call as text instead of calling the tool. "
                      "Call the tool properly, or call submit_answer."),
    "cut_off": ("Your last reply ran out of room before it finished. Think less, keep it short, "
                "and call a tool or submit_answer."),
    "no_tool_call": ("Don't answer in plain text. Finish by calling submit_answer with the headline "
                     "first, or call a tool if you need more data."),
}


@dataclass
class LoopResult:
    status: str  # succeeded | succeeded_rule_failed | failed | needs_clarification
    messages: list[dict[str, Any]]
    answer: dict[str, Any] | None = None
    rule_check: dict[str, Any] | None = None
    failure: tuple[str, str | None] | None = None  # (failure-catalogue type, technical detail)
    clarification: dict[str, Any] | None = None
    steps: int = 0


Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


def answer_problems(args: Any, *, has_rule: bool) -> list[str]:
    """What's wrong with a submit_answer payload (contracts/answer-schema.md). Empty = valid."""
    if not isinstance(args, dict):
        return ["the arguments must be a JSON object"]
    problems = []
    headline = args.get("headline")
    if not isinstance(headline, str) or not headline.strip():
        problems.append("headline is required: the answer in one or two sentences, stated first")
    kind = args.get("kind")
    if kind not in KINDS:
        problems.append(f"kind must be one of {', '.join(KINDS)}")
    if kind == "comparison":
        table = args.get("table")
        columns = table.get("columns") if isinstance(table, dict) else None
        if not isinstance(columns, list) or not columns or not isinstance(table.get("rows"), list):
            problems.append("a comparison needs a table with columns and rows")
        elif not all(isinstance(c, dict) and c.get("label") for c in columns):
            problems.append("every table column needs a label (and a unit where values are quantities)")
    if kind == "recommendation":
        selections = args.get("selections")
        if not isinstance(selections, list) or not selections:
            problems.append("a recommendation needs selections")
        elif not all(isinstance(s, dict) and s.get("id") is not None and s.get("reason") for s in selections):
            problems.append("each selection needs an id and a reason")
    standalone = args.get("standalone_question")
    if standalone is not None and (not isinstance(standalone, str) or not standalone.strip()):
        problems.append("standalone_question, when given, must be the question as text")
    if has_rule and not isinstance(args.get("field_mapping"), dict):
        problems.append("field_mapping is required for this question, so the rule can be checked")
    return problems


def _summary(result: Any) -> str:
    if isinstance(result, dict) and "row_count" in result:
        return f"{result['row_count']} rows" + (" (truncated)" if result.get("truncated") else "")
    if isinstance(result, list):
        return f"{len(result)} items"
    text = json.dumps(result, default=str)
    return text if len(text) <= 120 else text[:117] + "..."


def _assistant_message(reply: ModelReply) -> dict[str, Any]:
    msg = reply.as_message()
    if reply.reasoning_content:
        msg["reasoning_content"] = reply.reasoning_content
    return msg


def _for_model(messages: list[dict[str, Any]], resend_reasoning: bool) -> list[dict[str, Any]]:
    if resend_reasoning:
        return messages
    return [{k: v for k, v in m.items() if k != "reasoning_content"} for m in messages]


async def run_loop(*, question: str, system_prompt: str, dataset: str, rule: dict[str, Any] | None,
                   call_model: Callable[..., Awaitable[ModelReply]], tools: Any,
                   tool_schemas: list[dict[str, Any]], emit: Emit,
                   check_rule: Callable[..., Awaitable[dict[str, Any]]],
                   max_steps: int = 16, resend_reasoning: bool = True,
                   max_tool_calls_per_reply: int = 8,
                   resume: tuple[list[dict[str, Any]], int] | None = None) -> LoopResult:
    """`resume` = (the saved conversation, the last step it reached): a run paused for a
    clarification continues there, with the user's answer already added as the tool reply.
    The step cap counts the whole run (it bounds the cost, D41). The correction allowance
    starts fresh: the answer is a new turn, and a longer run shouldn't fail for two broken
    replies far apart (Phase 6 decision 1a, D54)."""
    if resume:
        messages, done_steps = resume
        messages = list(messages)
    else:
        messages, done_steps = [{"role": "system", "content": system_prompt},
                                {"role": "user", "content": question}], 0
    mcp_tools = {s["function"]["name"] for s in tool_schemas} - LOCAL_TOOLS
    corrected: set[str] = set()  # broken-reply kinds that already got their one correction
    all_failed: list[bool] = []  # per step: did it make tool calls, all of which failed?
    last_error = ""

    def failed(type_: str, detail: str | None, step: int) -> LoopResult:
        return LoopResult("failed", messages, failure=(type_, detail), steps=step)

    async def broken(kind: str, detail: str, step: int) -> bool:
        """Trace a broken reply. True: the run may continue after one correction."""
        again = kind in corrected
        await emit("error", {"step": step, "kind": kind, "detail": detail, "retrying": not again})
        corrected.add(kind)
        return not again

    for step in range(done_steps + 1, max_steps + 1):
        try:
            reply = await call_model(_for_model(messages, resend_reasoning), tool_schemas, step)
        except ModelError as e:
            return failed(e.type, e.detail, step)

        # --- replies with no usable tool call ---
        if reply.malformed:
            if not await broken("raw_tool_text", reply.malformed, step):
                return failed("no_valid_answer", f"{reply.malformed}, twice", step)
            messages.append({"role": "user", "content": NUDGES["raw_tool_text"]})
            all_failed.append(False)
            continue
        if not reply.tool_calls:
            if reply.finish_reason == "length":
                detail = (f"finish_reason=length with no tool call "
                          f"({reply.usage.completion_tokens} completion tokens, "
                          f"{reply.usage.reasoning_tokens} of them reasoning)")
                if not await broken("cut_off", detail, step):
                    return failed("no_valid_answer", f"{detail}, twice", step)
                messages.append({"role": "user", "content": NUDGES["cut_off"]})
                all_failed.append(False)
                continue
            if reply.content:
                await emit("model_note", {"step": step, "text": reply.content})
            messages.append(_assistant_message(reply))
            if not await broken("no_tool_call", "the model replied with text instead of submit_answer", step):
                return failed("no_valid_answer", "plain text instead of submit_answer, twice", step)
            messages.append({"role": "user", "content": NUDGES["no_tool_call"]})
            all_failed.append(False)
            continue

        # --- tool calls ---
        if reply.content:
            await emit("model_note", {"step": step, "text": reply.content})
        messages.append(_assistant_message(reply))

        ran = failures = 0
        refused = False
        for call in reply.tool_calls:
            try:
                args = json.loads(call.arguments or "{}")
                bad_json = None
            except json.JSONDecodeError as e:
                args, bad_json = None, f"the arguments are not valid JSON ({e.msg})"

            if call.name == "submit_answer":
                problems = [bad_json] if bad_json else answer_problems(args, has_rule=rule is not None)
                if problems:
                    text = "; ".join(problems)
                    messages.append({"role": "tool", "tool_call_id": call.id,
                                     "content": f"submit_answer was not accepted: {text}. "
                                                "Fix these and call submit_answer again."})
                    if not await broken("invalid_answer", text, step):
                        return failed("no_valid_answer", f"invalid submit_answer twice: {text}", step)
                    continue
                return await _finish(args, rule=rule, dataset=dataset, tools=tools, emit=emit,
                                     check_rule=check_rule, messages=messages, step=step)

            if call.name == "ask_user_clarification":
                await emit("clarification_requested", args if isinstance(args, dict) else {})
                return LoopResult("needs_clarification", messages, clarification=args, steps=step)

            if call.name not in mcp_tools:
                content = f"Error: unknown tool {call.name!r}"
            elif bad_json:
                content = f"Error: {bad_json}"
            elif ran >= max_tool_calls_per_reply:
                content = (f"Error: too many tool calls in one reply (max {max_tool_calls_per_reply}). "
                           "This one was not run; ask for it again in your next reply if you still need it.")
                if not refused:
                    refused = True
                    await emit("error", {"step": step, "kind": "too_many_tool_calls",
                                         "detail": f"{len(reply.tool_calls)} tool calls, max {max_tool_calls_per_reply}",
                                         "retrying": True})
            else:
                ran += 1
                await emit("tool_call_started", {"step": step, "tool": call.name, "arguments": args})
                try:
                    result = await tools.call(call.name, args)
                except Exception as e:  # SQL errors, refusals, timeouts: the model can fix its query
                    content = f"Error: {e}"
                    failures += 1
                    last_error = str(e)
                    await emit("tool_call_finished", {"step": step, "tool": call.name, "ok": False,
                                                      "error": str(e)})
                else:
                    content = json.dumps(result, default=str)
                    await emit("tool_call_finished", {"step": step, "tool": call.name, "ok": True,
                                                      "summary": _summary(result)})
            # Results go back as JSON; errors as plain text, which the model reads more easily.
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
        all_failed.append(ran > 0 and failures == ran)

    recent = all_failed[-3:]
    if len(recent) == min(3, max_steps) and all(recent):
        return failed("tool_error_unrecovered",
                      f"every tool call in the last {len(recent)} steps failed; last error: {last_error}", max_steps)
    return failed("step_limit", f"no valid answer after {max_steps} model calls", max_steps)


async def _finish(answer: dict[str, Any], *, rule, dataset, tools, emit, check_rule, messages, step) -> LoopResult:
    if rule is None:
        return LoopResult("succeeded", messages, answer=answer, steps=step)
    try:
        checked = await check_rule(rule=rule, field_mapping=answer.get("field_mapping"),
                                   selections=answer.get("selections"), dataset=dataset, tools=tools)
    except Exception as e:  # a bug in the check must not lose the answer
        checked = {"passed": False, "violations": [f"the rule check could not run: {e}"], "data": {}}
    await emit("rule_check", {"passed": checked["passed"], "violations": checked["violations"]})
    status = "succeeded" if checked["passed"] else "succeeded_rule_failed"
    return LoopResult(status, messages, answer=answer, rule_check=checked, steps=step)
