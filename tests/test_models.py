from google.adk.models.anthropic_llm import AnthropicLlm, Claude

from fleet.builder import resolve_model


def test_anthropic_prefix_uses_anthropic_api():
    model = resolve_model("anthropic/claude-sonnet-5-5")
    assert type(model) is AnthropicLlm
    assert model.model == "claude-sonnet-5-5"


def test_other_models_pass_through_to_adk():
    assert resolve_model("gemini-3.5-flash") == "gemini-3.5-flash"
    assert resolve_model("claude-sonnet-5-5") == "claude-sonnet-5-5"  # Model Garden (Claude)
    assert issubclass(Claude, AnthropicLlm)
