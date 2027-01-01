"""Snapshot katalogu modeli trzech dostawców — sprawdzony 2027-01-01.

Katalog jest ręcznie utrzymywaną listą, więc łatwo o ciche rozjechanie się z tym, co
dostawca faktycznie serwuje. Te asercje pilnują ustaleń z ostatniej weryfikacji:

* xAI — `docs.grok.com/developers/models` i `docs.grok.com/developers/grok-5-beta`
  (8 modeli czatu, 2 obrazu, 3 wideo). `grok-5-beta` to ograniczona beta enterprise
  (576k kontekstu, Responses API, `reasoning.effort` do `max`), więc domyślnym
  modelem czatu i kodu pozostaje `grok-4.7`. `grok-build-0.1` osiągnął EOL 2026-11-19
  (nie jest już serwowany przez API) — usunięty z katalogu i przepisywany przez
  `config.normalize_chat_model`. Slugi wycofane 2026-05-15 (`grok-4-0709`/
  `grok-4`, `grok-3`, `grok-code-fast-1`, `grok-imagine-image-pro`, rodziny
  `*-fast-*`) NADAL się rozwiązują, ale milcząco przekierowują na `grok-4.3` i są
  po jego cenach — nie mogą wrócić do menu. `grok-imagine-image-quality` jest
  wycofany 2026-11-02 (przekierowanie na 2.0 z `quality: "low"`), więc też zniknął
  z menu; jego id przepisujemy jawnie.
* Google — `ai.google.dev/gemini-api/docs/models` + `deprecations` (2027-01-01).
  Rodzina Gemini 4 (`gemini-helium`, `gemini-4-carbon`, `gemini-4-neon`,
  `gemini-4-hydrogen`), Nano Banana 3 / 2.1 oraz `gemini-omni-1.2-flash`. Wycofane
  i przekierowywane slugi (`gemini-4-argon`, `gemini-3.7-flash`, `gemini-3.5-flash`,
  `gemini-2.5-pro`, `gemini-2.5-flash`, `gemini-omni-1.1-flash`) usunięte z menu.
  `gemini-2.5-flash-image` ma wyłączenie 2027-03-15, `gemini-3.1-flash-lite` 2027-05-07.
* OpenAI — `developers.openai.com/api/docs/models` + `pricing` + `deprecations`
  (2027-01-01). Featured GPT-6 (`gpt-6.3-astra`, `gpt-6.2-sol` jako domyślny,
  `gpt-6.1-terra`, `gpt-6-luna`) oraz GPT Image 2.6 (`sunburst`/`flare`).
  `gpt-image-2` ma wyłączenie 2027-02-10. Modele za zgodą (`gpt-*-cyber`,
  `gpt-daybreak-*`, `gpt-rosalind-research`) celowo pominięte.
"""

from __future__ import annotations

import config  # type: ignore

from caelo_core.models.registry import get_model_registry


CATALOG_VERIFIED = "2027-01-01"
XAI_CATALOG_VERIFIED = "2027-01-01"

# Wycofane u dostawcy — pozycja w menu kłamałaby, który model faktycznie liczy.
RETIRED_XAI_SLUGS = {
    "grok-4", "grok-4-0709", "grok-3", "grok-3-mini", "grok-code-fast-1",
    "grok-build-0.1",
    "grok-4-fast-reasoning", "grok-4-fast-non-reasoning",
    "grok-4-1-fast-reasoning", "grok-4-1-fast-non-reasoning",
    "grok-imagine-image-pro", "grok-imagine-image-quality",
}
# Dostępne wyłącznie po osobnej zgodzie (programy cyber / life-sciences) — nie dla zwykłego klucza.
GATED_OPENAI_MODELS = {
    "gpt-6.2-cyber", "gpt-6-cyber", "gpt-5.6-cyber",
    "gpt-daybreak-red-latest", "gpt-daybreak-blue-latest",
    "gpt-rosalind-research",
}


def ids(provider: str, media_type: str) -> list[str]:
    return [m.id for m in get_model_registry().models(provider=provider, media_type=media_type)]


def test_xai_catalog_matches_published_models() -> None:
    assert ids("xai", "chat") == [
        "grok-5-beta", "grok-4.7", "grok-4.6", "grok-4.5", "grok-4.3",
        "grok-4.20-0309-non-reasoning", "grok-4.20-0309-reasoning",
        "grok-4.20-multi-agent-0309",
    ]
    assert ids("xai", "image") == ["grok-imagine-image", "grok-imagine-image-2.0"]
    assert ids("xai", "video") == [
        "grok-imagine-video-1.5", "grok-imagine-video-1.5-lite", "grok-imagine-video",
    ]


def test_retired_grok_build_is_normalized_to_default_code_model() -> None:
    assert config.DEFAULT_CODE_MODEL == "grok-4.7"
    assert config.normalize_chat_model("grok-build-0.1", config.DEFAULT_CODE_MODEL) == "grok-4.7"
    assert config.normalize_chat_model("", config.DEFAULT_CODE_MODEL) == "grok-4.7"
    assert config.normalize_chat_model("grok-5-beta") == "grok-5-beta"


def test_grok_5_beta_metadata_and_defaults() -> None:
    from caelo_core import validation as V
    from caelo_core.routes.chat import _is_grok4

    registry = get_model_registry()
    grok5 = registry.find("xai", "grok-5-beta")
    assert grok5 is not None
    assert grok5.status == "beta"
    assert grok5.tier == "pro"
    assert grok5.is_default is False
    assert config.DEFAULT_CHAT_MODEL == "grok-4.7"
    assert grok5.capabilities.thinking is True
    assert grok5.capabilities.thinking_levels == ("low", "medium", "high", "max")
    assert {"text", "image", "document"} <= set(grok5.capabilities.input_modalities)
    assert V.normalize_effort("max") == "max"
    assert _is_grok4("grok-5-beta") is True


def test_grok_5_agent_uses_responses_api_and_replays_encrypted_reasoning(monkeypatch) -> None:
    import json
    import types
    from caelo_core.providers.xai import tools as xai_tools

    captured: list[tuple[str, dict]] = []

    class _FakeResp:
        def __init__(self, status: int, lines: list[bytes]) -> None:
            self.status_code = status
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def iter_lines(self, decode_unicode: bool = False):
            return iter(self._lines)

        def close(self) -> None:
            pass

    output_turn1 = [
        {"type": "reasoning", "id": "rs_1", "encrypted_content": "ENC_BLOB_1"},
        {"type": "function_call", "call_id": "call_1", "name": "read_file",
         "arguments": '{"path":"README.md"}'},
    ]
    sse_turn1 = [
        b'data: ' + json.dumps({
            "type": "response.completed",
            "response": {
                "output": output_turn1,
                "usage": {"input_tokens": 100, "output_tokens": 50, "cost_in_usd_ticks": 250_000},
            },
        }).encode("utf-8"),
        b"data: [DONE]",
    ]
    sse_turn2 = [
        b'data: {"type":"response.output_text.delta","delta":"Done."}',
        b'data: ' + json.dumps({
            "type": "response.completed",
            "response": {
                "output": [
                    {"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": "Done."}]}
                ],
                "usage": {"input_tokens": 120, "output_tokens": 10},
            },
        }).encode("utf-8"),
        b"data: [DONE]",
    ]
    responses = iter([
        _FakeResp(200, sse_turn1),
        _FakeResp(200, sse_turn2),
        _FakeResp(400, []),
        _FakeResp(200, sse_turn2),
    ])

    def _fake_post(url: str, **kwargs):
        captured.append((url, kwargs.get("json") or {}))
        return next(responses)

    monkeypatch.setattr(xai_tools, "requests", types.SimpleNamespace(post=_fake_post))
    sample_tools = [{"type": "function", "function": {
        "name": "read_file", "description": "Read a file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
    }}]

    # Turn 1: goes to /responses with reasoning.effort=max and encrypted reasoning requested.
    turn1 = xai_tools.stream_chat_with_tools(
        "k", "https://api.x.ai/v1", [{"role": "user", "content": "Inspect README"}],
        "grok-5-beta", 0.2, sample_tools, reasoning_effort="max",
    )
    assert captured[0][0] == "https://api.x.ai/v1/responses"
    body1 = captured[0][1]
    assert body1["reasoning"] == {"effort": "max"}
    assert body1["include"] == ["reasoning.encrypted_content"]
    assert body1["store"] is False
    assert body1["tools"][0] == {
        "type": "function", "name": "read_file", "description": "Read a file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
    }
    assert turn1["tool_calls"][0]["function"]["name"] == "read_file"
    assert turn1["provider_data"]["xai"]["output"] == output_turn1
    assert turn1["usage"]["cost_usd"] == 250_000 / config.USD_TICKS_PER_DOLLAR

    # Turn 2: replays the encrypted reasoning item + function_call verbatim before tool output.
    streamed: list[str] = []
    turn2 = xai_tools.stream_chat_with_tools(
        "k", "https://api.x.ai/v1",
        [
            {"role": "user", "content": "Inspect README"},
            turn1,
            {"role": "tool", "tool_call_id": "call_1", "content": "# Caelo"},
        ],
        "grok-5-beta", 0.2, sample_tools, on_text=streamed.append, reasoning_effort="max",
    )
    body2 = captured[1][1]
    assert {"type": "reasoning", "id": "rs_1", "encrypted_content": "ENC_BLOB_1"} in body2["input"]
    assert {"type": "function_call_output", "call_id": "call_1", "output": "# Caelo"} in body2["input"]
    assert turn2["content"] == "Done."
    assert streamed == ["Done."]

    # Effort 400 retry drops reasoning and succeeds cleanly.
    turn3 = xai_tools.stream_chat_with_tools(
        "k", "https://api.x.ai/v1", [{"role": "user", "content": "Hi"}],
        "grok-5-beta", 0.2, sample_tools, reasoning_effort="xhigh",
    )
    assert "reasoning" in captured[2][1]
    assert "reasoning" not in captured[3][1]
    assert turn3["content"] == "Done."


def test_retired_image_quality_slug_is_rewritten_to_2_0_low() -> None:
    # Ten sam łańcuch, który xAI zastosuje po 2026-11-02 — ale jawnie, przed wysłaniem.
    assert config.normalize_image_model("grok-imagine-image-quality") == (
        "grok-imagine-image-2.0", "low")
    assert config.normalize_image_model("grok-imagine-image-pro", "medium") == (
        "grok-imagine-image-2.0", "medium")
    assert config.normalize_image_model("grok-imagine-image") == ("grok-imagine-image", None)


def test_xai_video_capabilities_follow_the_video_overview() -> None:
    registry = get_model_registry()
    v15 = registry.find("xai", "grok-imagine-video-1.5").capabilities
    lite = registry.find("xai", "grok-imagine-video-1.5-lite").capabilities
    base = registry.find("xai", "grok-imagine-video").capabilities
    assert (v15.max_reference_images, base.max_reference_images, lite.max_reference_images) == (14, 7, 0)
    assert set(lite.operations) == {"text2video", "img2video"}
    assert {"edit", "extend"} <= set(base.operations) and base.video_extension
    assert "edit" not in v15.operations and "first_last_frame" in v15.operations
    assert (v15.max_reference_audios, v15.max_keyframes) == (3, 4)
    assert (base.max_reference_audios, base.max_keyframes) == (0, 0)
    assert base.reference_duration_max == 10 and not base.reference_with_first_frame
    assert "1080p" in lite.resolutions and "1080p" not in base.resolutions
    assert {"21:9", "5:2"} <= set(v15.aspect_ratios)


def test_retired_xai_slugs_are_not_offered() -> None:
    offered = set(ids("xai", "chat")) | set(ids("xai", "image")) | set(ids("xai", "video"))
    assert offered.isdisjoint(RETIRED_XAI_SLUGS)
    assert set(config.DEFAULT_CHAT_MODELS).isdisjoint(RETIRED_XAI_SLUGS)


def test_voice_realtime_model_is_pinned_to_a_version() -> None:
    # Docs zalecają pin; od 2026-10 grok-voice-2.0 jest deprecated → grok-voice-3.0.
    assert config.VOICE_REALTIME_MODEL == "grok-voice-3.0"
    assert "latest" not in config.VOICE_REALTIME_MODEL


def test_google_catalog_matches_vertex_publisher_list() -> None:
    assert ids("google", "chat") == [
        "gemini-helium", "gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen",
        "gemini-3.8-flash", "gemini-3.6-flash",
        "gemini-3.1-pro-preview", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite",
    ]
    assert ids("google", "image") == [
        "gemini-nano-banana-3", "gemini-nano-banana-2.1",
        "gemini-3.1-flash-image", "gemini-3.1-flash-lite-image",
        "gemini-3-pro-image", "gemini-2.5-flash-image",
    ]
    assert ids("google", "video") == [
        "gemini-omni-1.2-flash", "veo-3.1-generate-preview",
        "veo-3.1-fast-generate-preview", "veo-3.1-lite-generate-preview",
    ]


def test_nano_banana_legacy_is_flagged_before_its_shutdown() -> None:
    legacy = get_model_registry().find("google", "gemini-2.5-flash-image")
    assert legacy is not None
    assert legacy.status == "deprecated"
    assert "2027-03-15" in (legacy.notes or "")


def test_openai_catalog_excludes_approval_gated_models() -> None:
    assert ids("openai", "chat") == [
        "gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna",
        "gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna",
    ]
    assert ids("openai", "image") == [
        "gpt-image-2.6-sunburst", "gpt-image-2.6-flare",
        "gpt-image-2.5-sunburst", "gpt-image-2.5-flare", "gpt-image-2",
    ]
    assert set(ids("openai", "chat")).isdisjoint(GATED_OPENAI_MODELS)
    legacy_img = get_model_registry().find("openai", "gpt-image-2")
    assert legacy_img is not None and legacy_img.status == "deprecated"


def test_context_windows_follow_the_published_catalogs() -> None:
    assert config.context_window_for("grok-5-beta") == 576_000
    assert config.context_window_for("grok-4.7") == 500_000
    assert config.context_window_for("grok-4.6") == 500_000
    assert config.context_window_for("grok-4.5") == 500_000
    assert config.context_window_for("grok-4.3") == 1_000_000
    assert config.context_window_for("grok-4.20-0309-reasoning") == 1_000_000
    assert config.context_window_for("grok-build-0.1") == 256_000
    assert config.context_window_for("gpt-5.6-sol") == 1_050_000
    assert config.context_window_for("gpt-6-astra") == 1_050_000
    assert config.context_window_for("gpt-6.3-astra") == 1_050_000
    assert config.context_window_for("gpt-6.2-sol") == 1_050_000
    assert config.context_window_for("gemini-4-carbon") == 1_048_576
    assert config.context_window_for("gemini-helium") == 1_048_576
    assert config.context_window_for("gemini-3.8-flash") == 1_048_576
    assert config.context_window_for("model-ktorego-nie-znamy") == 256_000
