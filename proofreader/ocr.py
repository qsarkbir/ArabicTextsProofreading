"""Transcribe one page image with Claude, as an independent second reading for proofreading."""
import base64
import sys

MODEL = "claude-opus-5-5"
# Models the proofreader may choose from; label shown in the UI. Haiku has no server-side refusal fallback.
MODELS = {
    "claude-opus-5-5": "Opus 5.5",
    "claude-sonnet-5-5": "Sonnet 5.5（料金 約1/2）",
    "claude-haiku-5-5": "Haiku 5.5（料金 約1/40）",
}
NO_FALLBACK = {"claude-haiku-5-5"}

PROMPT = """This is a scanned page of a printed Arabic book. Transcribe it exactly as printed.

- Keep the printed spelling, even where it looks wrong. Do not correct, normalise, modernise or complete words, and do not add hamzas, vowel signs or punctuation that are not on the page.
- Keep the printed line breaks: one printed line per output line.
- If there is a running header or page number, put it on the first line, starting with "@HEADER ".
- In the main text, leave out marks the editor added: footnote reference numbers such as (1), (٢) or superscript digits, and manuscript folio markers such as [2/أ], [٢ب] or /3أ/ together with any sign attached to them (e.g. "+"). Do not leave an extra space where they were.
- If there are footnotes, write a line "@FOOTNOTES" before them and transcribe them in order. In the footnotes, keep each footnote's own number at its start exactly as printed, e.g. "(1)", so that it can be matched to its place in the main text.
- Write [?] for any word you cannot read; never guess a word from context, especially personal names.
- Output only the transcription, with no comments."""


class OCRUnavailable(Exception):
    pass


def available():
    try:
        import anthropic  # noqa: F401
        return True
    except ImportError:
        return False


def reason():
    """None when OCR can run; otherwise the complete Japanese reason for the UI."""
    if available():
        return None
    if sys.prefix != sys.base_prefix:
        return "この仮想環境には anthropic パッケージが入っていません。pip install -r requirements.txt を実行してください"
    return f"anthropic パッケージが入っていない Python で起動しています（{sys.executable}）。start.bat か .venv\\Scripts\\python -m proofreader で起動してください"


def transcribe(image_bytes, media_type="image/jpeg", model=MODEL, effort="medium"):
    try:
        import anthropic
    except ImportError as e:
        raise OCRUnavailable("anthropic パッケージが入っていません（pip install -r requirements.txt）") from e

    if model not in MODELS:
        raise OCRUnavailable(f"このモデルは使えません: {model}")
    fallback = {} if model in NO_FALLBACK else {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    try:
        client = anthropic.Anthropic()
        response = client.beta.messages.create(
            model=model,
            max_tokens=16000,
            **fallback,
            output_config={"effort": effort},
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                                 "data": base64.standard_b64encode(image_bytes).decode("ascii")}},
                    {"type": "text", "text": PROMPT},
                ],
            }],
        )
    except anthropic.AuthenticationError as e:
        raise OCRUnavailable("APIの認証に失敗しました。ANTHROPIC_API_KEY を設定するか ant auth login を実行してください") from e
    except anthropic.RateLimitError as e:
        raise OCRUnavailable("APIの利用上限に達しました。少し待ってから再実行してください") from e
    except anthropic.APIStatusError as e:
        raise OCRUnavailable(f"APIエラー（{e.status_code}）: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise OCRUnavailable("APIに接続できません。ネットワークを確認してください") from e
    except TypeError as e:  # the SDK reports missing credentials this way, before sending anything
        if "authentication" not in str(e):
            raise
        raise OCRUnavailable("APIキーが設定されていません。.env に ANTHROPIC_API_KEY を書いて再起動するか、ant auth login を実行してください") from e

    if response.stop_reason == "refusal":
        raise OCRUnavailable("このページは読み取りを断られました")
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    return {"text": text, "model": response.model, "truncated": response.stop_reason == "max_tokens",
            "usage": {"input": response.usage.input_tokens, "output": response.usage.output_tokens}}
