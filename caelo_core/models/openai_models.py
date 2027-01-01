"""Testowany katalog modeli OpenAI dla Chat i Code/Agent."""

from __future__ import annotations

from .capabilities import ModelCapabilities
from .types import ModelDescriptor


def openai_models() -> tuple[ModelDescriptor, ...]:
    # id, label, tier, default, poziomy reasoning_effort.
    # Zweryfikowane 2027-01-01 (developers.openai.com/api/docs/models + pricing):
    # Featured: gpt-6.3-astra (flagowiec $8/$40), gpt-6.2-sol (domyslny $2/$10 — tanszy
    # niz dawna Terra $2/$12), gpt-6.1-terra ($1/$5), gpt-6-luna ($0.10/$0.50).
    # Astra i 6.2-sol NIE akceptuja `none`; Terra/Luna/5.6 tak.
    _ALL_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
    _REASONING_REQUIRED = ("low", "medium", "high", "xhigh", "max")
    specs = (
        ("gpt-6.3-astra", "GPT-6.3 Astra", "pro", False, _REASONING_REQUIRED),
        ("gpt-6.2-sol", "GPT-6.2 Sol", "standard", True, _REASONING_REQUIRED),
        ("gpt-6.1-terra", "GPT-6.1 Terra", "standard", False, _ALL_EFFORTS),
        ("gpt-6-luna", "GPT-6 Luna", "economy", False, _ALL_EFFORTS),
        ("gpt-6-astra", "GPT-6 Astra", "pro", False, _REASONING_REQUIRED),
        ("gpt-5.6-sol", "GPT-5.6 Sol", "pro", False, _ALL_EFFORTS),
        ("gpt-5.6-terra", "GPT-5.6 Terra", "standard", False, _ALL_EFFORTS),
        ("gpt-5.6-luna", "GPT-5.6 Luna", "economy", False, _ALL_EFFORTS),
    )
    chat_models = tuple(ModelDescriptor(
        id=model_id,
        provider="openai",
        label=label,
        media_type="chat",
        tier=tier,
        is_default=is_default,
        notes=(
            "OpenAI Responses API; streaming, image/file input and function calling. "
            "Availability is verified against the authenticated API project."
        ),
        capabilities=ModelCapabilities(
            operations=("chat",),
            input_modalities=("text", "image", "document"),
            output_modalities=("text",),
            supports_streaming=True,
            supports_tools=True,
            supports_temperature=False,
            thinking=True,
            thinking_levels=thinking_levels,
            multi_turn=True,
        ),
    ) for model_id, label, tier, is_default, thinking_levels in specs)
    # GPT Image 2.6 (sunburst/flare) zastepuje wycofywany 2027-02-10 `gpt-image-2`.
    # Rodziny 2.6 i 2.5 wspolna stawka tokenowa ($5/$8/$30) i poziomy quality do max.
    image_specs = (
        # id, label, tier, default, status, poziomy quality
        ("gpt-image-2.6-sunburst", "GPT Image 2.6 Sunburst", "pro", True, "stable",
         ("low", "medium", "high", "xhigh", "max", "auto")),
        ("gpt-image-2.6-flare", "GPT Image 2.6 Flare", "standard", False, "stable",
         ("low", "medium", "high", "xhigh", "max", "auto")),
        ("gpt-image-2.5-sunburst", "GPT Image 2.5 Sunburst", "pro", False, "stable",
         ("low", "medium", "high", "xhigh", "max", "auto")),
        ("gpt-image-2.5-flare", "GPT Image 2.5 Flare", "standard", False, "stable",
         ("low", "medium", "high", "xhigh", "max", "auto")),
        ("gpt-image-2", "GPT Image 2 (legacy)", "pro", False, "deprecated",
         ("low", "medium", "high", "auto")),
    )
    image_models = tuple(ModelDescriptor(
        id=model_id,
        provider="openai",
        label=label,
        media_type="image",
        tier=tier,
        status=status,
        is_default=is_default,
        notes=(
            "OpenAI scheduled shutdown on 2027-02-10; prefer GPT Image 2.6 Sunburst or Flare."
            if status == "deprecated" else
            "OpenAI Images API generation and high-fidelity multi-image editing. "
            "Content filtering is always active; low is the least restrictive mode."
        ),
        capabilities=ModelCapabilities(
            operations=("text2img", "edit", "variation"),
            input_modalities=("text", "image"),
            output_modalities=("image",),
            resolutions=(
                "1024x1024", "1536x1024", "1024x1536", "2048x2048",
                "2048x1152", "3840x2160", "2160x3840", "auto",
            ),
            supports_quality=True,
            quality_levels=quality_levels,
            output_formats=("png", "jpeg", "webp"),
            backgrounds=("auto", "opaque", "transparent"),
            supports_output_compression=True,
            moderation_levels=("low", "auto"),
            # OpenAI documents one-or-more reference images but no smaller public
            # model limit; Caelo keeps its existing upload cap as a local guard.
            max_reference_images=14,
            max_character_reference_images=14,
            max_object_reference_images=14,
            max_style_reference_images=14,
        ),
    ) for model_id, label, tier, is_default, status, quality_levels in image_specs)
    return (*chat_models, *image_models)
