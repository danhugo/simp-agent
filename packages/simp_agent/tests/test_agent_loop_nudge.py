from simp_agent.agent import unfinished
from simp_agent.ai import AssistantMessage, TextContent


def m(text, stop="stop"):
    return AssistantMessage(content=[TextContent(text)], stop_reason=stop)


def test_unfinished_detects_announced_work():
    assert unfinished(m("I have the source and the skill. Let me plan the arc of the deck."))
    assert unfinished(m("Theme: signal. Now I'll write the slides:"))
    assert unfinished(m("partial", stop="length"))


def test_unfinished_leaves_real_answers():
    assert not unfinished(m("Done: /work/deck.pptx (30 slides). Tell me what to change."))
    assert not unfinished(m("Here is the summary you asked for. The plan has three parts."))


def test_unfinished_promise_before_last_sentence():
    assert unfinished(m("I have a clear picture.\n\nNow let me plan the deck. Theme: **slate** (engineering)."))
    assert not unfinished(m("Built /work/x.pptx (30 slides). Let me know what to change."))
    assert not unfinished(m("I can make it 30 or 40 slides. Which would you like?"))
