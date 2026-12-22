"""2.0.4: the AI returns an optional subject box (focus) with the tags."""

from __future__ import annotations

import io
import json

import pytest
from PIL import Image

from custom_components.frame_curator import ai
from custom_components.frame_curator.ai import (
    TAGGING_SCHEMA,
    _normalized_analysis,
    create_analyzer,
)


class _Response:
    status = 200

    def __init__(self, payload):
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._payload


class _Session:
    def __init__(self, text):
        self.payload = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
        self.json = None

    def post(self, url, *, json, headers, timeout, allow_redirects):
        self.url = url
        self.json = json
        return _Response(self.payload)


def _png(width=4, height=3) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (10, 20, 30)).save(buffer, "PNG")
    return buffer.getvalue()


TAGS = {"tags": ["heart", "candy cane"], "description": "A heart of candy canes."}
FOCUS = {"box_2d": [0, 317, 706, 692], "subject": "candy canes heart"}


def test_ai_jpeg_copy_strips_embedded_metadata():
    source = io.BytesIO()
    exif = Image.Exif()
    exif[270] = "private description"
    Image.new("RGB", (4, 3)).save(
        source, "JPEG", exif=exif, icc_profile=b"private profile", comment=b"private comment",
    )
    with Image.open(source) as original:
        assert {"comment", "exif", "icc_profile"} <= original.info.keys()

    payload = ai.downscale_for_focus(source.getvalue(), always_copy=True)
    with Image.open(io.BytesIO(payload)) as copy:
        assert copy.format == "JPEG"
        assert not {"comment", "exif", "icc_profile"} & copy.info.keys()
    assert b"private" not in payload


# -- the contract -------------------------------------------------------------


def test_normalized_analysis_accepts_an_optional_focus():
    assert ai._parse_analysis(json.dumps(TAGS)) == (["heart", "candy cane"], "A heart of candy canes.", None)
    tags, description, focus = ai._parse_analysis(json.dumps({**TAGS, "focus": FOCUS}))
    # The two-value form the callers used before 2.0.4 is unchanged.
    assert _normalized_analysis(json.dumps({**TAGS, "focus": FOCUS})) == (tags, description)
    assert tags == ["heart", "candy cane"] and focus == FOCUS


@pytest.mark.parametrize(
    "payload",
    [
        {**TAGS, "subject": "x"},  # unknown key
        {**TAGS, "focus": FOCUS, "extra": 1},
        {"tags": TAGS["tags"], "focus": FOCUS},  # description missing
    ],
)
def test_normalized_analysis_keeps_strict_keys(payload):
    with pytest.raises(ValueError):
        _normalized_analysis(json.dumps(payload))


@pytest.mark.parametrize(
    "bad_focus",
    [
        {"box_2d": [0, 0, 0, 0], "subject": "x"},
        {"box_2d": [0, 0, 2000, 10], "subject": "x"},
        {"box_2d": "nope", "subject": "x"},
        "a string",
        None,
        {"box_2d": [0, 0, 10, 10]},  # no subject is fine? no: subject optional
    ],
)
def test_an_invalid_focus_never_fails_tagging(bad_focus):
    result = ai._analysis_result(
        json.dumps({**TAGS, "focus": bad_focus}), provider="p", model="m", start_time=0.0
    )
    assert result["tags"] == ["heart", "candy cane"]
    if isinstance(bad_focus, dict) and bad_focus.get("box_2d") == [0, 0, 10, 10]:
        assert result["focus"]["box"] == [0.0, 0.0, 0.01, 0.01]
        assert result["focus"]["subject"] == ""
    else:
        assert "focus" not in result


def test_analysis_result_converts_the_focus():
    result = ai._analysis_result(json.dumps({**TAGS, "focus": FOCUS}), provider="p", model="gem", start_time=0.0)
    assert result["focus"]["box"] == [0.317, 0.0, 0.692, 0.706]
    assert result["focus"]["source"] == "ai"
    assert result["focus"]["model"] == "gem"
    assert result["focus"]["subject"] == "candy canes heart"
    assert isinstance(result["focus"]["at"], str)


# -- Gemini ---------------------------------------------------------------------


async def test_gemini_tagging_asks_for_the_focus_box():
    session = _Session(json.dumps({**TAGS, "focus": FOCUS}))
    analyzer, error = create_analyzer("gemini", session=session)
    assert error is None
    result = await analyzer.analyze_image(_png(), "Describe", api_key="k")
    assert result["focus"]["box"] == [0.317, 0.0, 0.692, 0.706]
    config = session.json["generationConfig"]
    schema = config["responseJsonSchema"]
    assert set(schema["properties"]) == {"tags", "description", "focus"}
    assert schema["required"] == ["tags", "description"]
    assert schema["additionalProperties"] is False
    prompt = session.json["contents"][0]["parts"][0]["text"]
    assert "box_2d" in prompt and "0-1000" in prompt
    _assert_focus_wording(prompt)


async def test_gemini_tagging_without_focus_still_works():
    session = _Session(json.dumps(TAGS))
    analyzer, _ = create_analyzer("gemini", session=session)
    result = await analyzer.analyze_image(_png(), "Describe", api_key="k")
    assert result["tags"] == ["heart", "candy cane"] and "focus" not in result


def test_openai_and_anthropic_keep_the_strict_two_key_schema():
    assert set(TAGGING_SCHEMA["properties"]) == {"tags", "description"}
    assert TAGGING_SCHEMA["required"] == ["tags", "description"]


async def test_gemini_focus_only_request():
    session = _Session(json.dumps(FOCUS))
    analyzer, _ = create_analyzer("gemini", model="gemini-3.5-flash-lite", session=session)
    assert analyzer.supports_focus is True
    big = _png(3000, 2160)
    result = await analyzer.analyze_focus(big, api_key="k")
    assert result["focus"]["box"] == [0.317, 0.0, 0.692, 0.706]
    assert result["focus"]["model"] == "gemini-3.5-flash-lite"
    config = session.json["generationConfig"]
    assert set(config["responseJsonSchema"]["properties"]) == {"box_2d", "subject", "keep_whole"}
    assert config["temperature"] == 0
    # A downscaled copy (long edge <= 1536) is sent, not the original.
    sent = session.json["contents"][0]["parts"][1]["inline_data"]
    assert sent["mime_type"] == "image/jpeg"
    import base64

    with Image.open(io.BytesIO(base64.b64decode(sent["data"]))) as image:
        assert max(image.size) <= 1536 and image.size == (1536, 1106)


@pytest.mark.parametrize(
    "text",
    [
        json.dumps({"box_2d": [0, 0, 0, 0], "subject": "x"}),
        json.dumps({"box_2d": [0, 317, 706, 692], "subject": "x", "tags": []}),
        "not json",
    ],
)
async def test_gemini_focus_only_rejects_bad_answers(text):
    analyzer, _ = create_analyzer("gemini", session=_Session(text))
    result = await analyzer.analyze_focus(_png(), api_key="k")
    assert "error" in result and "focus" not in result


async def test_other_providers_do_not_support_focus_only():
    for provider in ("openai", "anthropic"):
        analyzer, _ = create_analyzer(provider, session=_Session("{}"))
        assert analyzer.supports_focus is False
        result = await analyzer.analyze_focus(_png(), api_key="k")
        assert "error" in result


def test_downscale_keeps_small_images_and_shrinks_big_ones():
    small = _png(100, 50)
    assert ai.downscale_for_focus(small) == small
    with Image.open(io.BytesIO(ai.downscale_for_focus(_png(2160, 3000)))) as image:
        assert image.size == (1106, 1536)


# -- the curator stores the focus (2.0.4) ---------------------------------------


class _FocusAnalyzer:
    supports_focus = True

    def __init__(self, focus=True):
        self._focus = focus

    async def analyze_image(self, data, prompt, *, api_key):
        result = {"tags": ["heart"], "description": "A heart."}
        if self._focus:
            result["focus"] = {"box": [0.3, 0.0, 0.7, 0.7], "source": "ai", "subject": "heart", "model": "g", "at": "t"}
        return result


def _curator_for(hass, name, api, analyzer):
    from pathlib import Path
    from types import SimpleNamespace

    from custom_components.frame_curator.curator import ContentCurator

    inbox = Path(hass.config.path("www", f"{name}-inbox"))
    library = Path(hass.config.path("www", f"{name}-library"))
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "art.png").write_bytes(_png(8, 6))
    entry = SimpleNamespace(options={"inbox_dir": str(inbox), "library_dir": str(library), "ai_provider": "gemini", "gemini_api_key": "k"})
    curator = ContentCurator(hass, entry, api)
    curator._build_analyzer = lambda: (analyzer, "k", None)
    return curator


async def test_process_inbox_stores_the_focus(hass):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    api = SimpleNamespace(async_add_local_art=AsyncMock(), async_get_reserved_local_art_names=AsyncMock(return_value=set()))
    curator = _curator_for(hass, "focus", api, _FocusAnalyzer())
    assert (await curator.async_process_inbox())["count"] == 1
    kwargs = api.async_add_local_art.await_args.kwargs
    assert kwargs["focus"]["box"] == [0.3, 0.0, 0.7, 0.7]


async def test_process_inbox_without_focus_passes_none(hass):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    api = SimpleNamespace(async_add_local_art=AsyncMock(), async_get_reserved_local_art_names=AsyncMock(return_value=set()))
    curator = _curator_for(hass, "nofocus", api, _FocusAnalyzer(focus=False))
    assert (await curator.async_process_inbox())["count"] == 1
    assert api.async_add_local_art.await_args.kwargs["focus"] is None


async def test_add_and_tag_local_art_write_focus(hass, tmp_path):
    import json as _json

    from custom_components.frame_curator.api import SamsungFrameClient

    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(tmp_path / "art_library_x.db"))
    focus = {"box": [0.3, 0.0, 0.7, 0.7], "source": "ai", "subject": "heart", "model": "g", "at": "t"}
    await client.async_add_local_art("/media/lib/a.jpg", "red", "d", 3000, 2160, 10, focus=focus)
    await client.async_add_local_art("/media/lib/b.jpg", "", "", 3000, 2160, 10)
    assert await client.async_tag_local_art("/media/lib/b.jpg", "blue", "d", focus=focus)
    with client._get_db() as conn:
        rows = {row["name"]: row["focus"] for row in conn.execute("SELECT name, focus FROM local_art")}
    assert _json.loads(rows["a.jpg"]) == focus and _json.loads(rows["b.jpg"]) == focus


def test_both_parsers_reject_duplicate_keys():
    """One module-level _unique_keys guards the tagging and focus-only answers."""
    with pytest.raises(ValueError, match="Duplicate"):
        ai._parse_analysis('{"tags": ["a"], "tags": ["b"], "description": "d"}')
    with pytest.raises(ValueError, match="Duplicate"):
        ai._parse_focus_only('{"box_2d": [0, 0, 1, 1], "box_2d": [0, 0, 2, 2], "subject": "s"}')
    assert not hasattr(ai._parse_analysis, "unique_keys")


def _assert_focus_wording(prompt: str) -> None:
    """General principles (structure and key phrases), nothing tied to a test image."""
    for phrase in (
        "16:9",
        "may be cropped",
        "tightest box around the subject itself",
        "the thing the picture is about",
        "only in contact with the subject",
        "holding, supporting, displaying or framing it",
        "even when it is large or prominent",
        "plain background",
        "empty space",
        "no single subject",
        "most visual interest",
        "uniform",
        "keep_whole",
        "[ymin,xmin,ymax,xmax]",
        "0-1000",
    ):
        assert phrase in prompt, phrase
    lowered = prompt.lower()
    for overfit in ("hand", "wrist", "candy", "cane", "heart", "bark", "stocking", "levitan"):
        assert overfit not in lowered, overfit

def test_both_prompts_carry_the_cropping_wording():
    _assert_focus_wording(ai._tagging_prompt("Describe this image", focus=True))
    _assert_focus_wording(ai._FOCUS_ONLY_PROMPT)
    # Without focus (OpenAI, Anthropic) the tagging prompt says nothing about it.
    assert "16:9" not in ai._tagging_prompt("Describe this image")


async def test_focus_only_request_sends_the_new_prompt():
    session = _Session(json.dumps(FOCUS))
    analyzer, _ = create_analyzer("gemini", session=session)
    await analyzer.analyze_focus(_png(), api_key="k")
    _assert_focus_wording(session.json["contents"][0]["parts"][0]["text"])


# -- keep_whole ----------------------------------------------------------------------


def test_schemas_require_keep_whole_inside_focus():
    for schema in (ai.GEMINI_TAGGING_SCHEMA["properties"]["focus"], ai.FOCUS_SCHEMA):
        assert schema["properties"]["keep_whole"] == {"type": "boolean"}
        assert schema["required"] == ["box_2d", "subject", "keep_whole"]


def test_both_prompts_explain_keep_whole():
    for prompt in (ai._tagging_prompt("Describe this image", focus=True), ai._FOCUS_ONLY_PROMPT):
        assert "keep_whole" in prompt
        for word in ("painting", "drawing", "illustration", "poster", "signature", "photographs", "textures", "patterns", "scenes"):
            assert word in prompt, word


@pytest.mark.parametrize(("value", "expected"), [(True, True), (False, False), (None, False), ("true", False), (1, False)])
def test_keep_whole_is_read_as_a_strict_bool_and_never_fails(value, expected):
    focus = {"box_2d": [0, 0, 1000, 1000], "subject": "x"}
    if value is not None:
        focus["keep_whole"] = value
    result = ai._analysis_result(json.dumps({**TAGS, "focus": focus}), provider="p", model="m", start_time=0.0)
    assert result["tags"] == ["heart", "candy cane"]
    assert result["focus"]["keep_whole"] is expected


async def test_focus_only_accepts_keep_whole():
    session = _Session(json.dumps({**FOCUS, "keep_whole": True}))
    analyzer, _ = create_analyzer("gemini", session=session)
    result = await analyzer.analyze_focus(_png(), api_key="k")
    assert result["focus"]["keep_whole"] is True
    # Old-shape answers (no keep_whole) still pass, as false.
    analyzer, _ = create_analyzer("gemini", session=_Session(json.dumps(FOCUS)))
    assert (await analyzer.analyze_focus(_png(), api_key="k"))["focus"]["keep_whole"] is False


def test_the_focus_principles_stay_short():
    """Long prompts drift: the shared focus principles stay under 150 words
    (the final wording chosen on 2026-12-03 is 131)."""
    assert len(ai._FOCUS_WHY.split()) < 150
