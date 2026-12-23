"""OCR + vision layer for Hermes Organizer.

Local OCR: RapidOCR 3 on ONNX Runtime, on the CPU, with no key and no
network. It runs on Python 3.8 through 3.14 (the old
``rapidocr-onnxruntime`` stopped below 3.13). Its three models ship
inside the ``rapidocr`` wheel; before they are loaded each one is checked
against a SHA-256 fixed in this file (``OCR_MODELS``), copied from
RapidOCR's official model list. A file that does not match is never
loaded. When a model is missing from the wheel, it is fetched once from
RapidOCR's official source (ModelScope, RapidAI/RapidOCR, tag v3.10.0)
into the plugin's data folder, and kept only when it matches.

Vision (optional, OFF until the user turns it on in the plugin's
settings): a second opinion from Cloudflare Workers AI or Gemini for the
files OCR leaves in review. Keys come only from Hermes's secret scope
(``credentials.py``). Each key is sent only to its own provider's host:
a redirect is refused before anything follows it, so a key can never
reach another host. stdlib ``urllib`` only, no SDK.

Cloudflare: Llama 3.2 11B Vision on the native /ai/run endpoint, with
``CLOUDFLARE_API_TOKEN`` and ``CLOUDFLARE_ACCOUNT_ID``. Free tier: 10,000
Neurons/day, reset 00:00 UTC; error 3036 (HTTP 429) means the day's
allowance is spent and is never retried. Gemini: ``GEMINI_API_KEY``, sent
only as the ``x-goog-api-key`` header.

Outside Hermes only (the standalone command line), the Cloudflare account
ID may also come from ``~/.config/hermes-organizer/cloudflare_account_id``.
Inside Hermes that file is never read: it is shared by every profile.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import settings
from .credentials import get_credential, in_hermes
from .prompts import VISION_PROMPT

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

# Images larger than this are downscaled before upload (free-tier friendly).
_MAX_UPLOAD_BYTES = 1_500_000
_MAX_SIDE_PX = 1568

# Verified live 2026-11-12 with the connected free-tier key:
# gemini-2.5-flash answers generateContent with HTTP 404 ("no longer
# available to new users") and gemini-3.8-flash with HTTP 503 (high
# demand) at that time; gemini-3.5-flash works. Override with GEMINI_MODEL.
DEFAULT_GEMINI_MODEL = settings.DEFAULTS["gemini_model"][1]

# Cloudflare Workers AI vision (v0.6) — Llama 3.2 11B Vision via the
# native /ai/run endpoint. Live-verified 2026-11-13: the
# OpenAI-compatible /ai/v1/chat/completions endpoint rejects image
# calls (HTTP 400, code 3030), while POST
# /client/v4/accounts/{account_id}/ai/run/{model} with {"messages": [...]}
# answers with result.response. Authorization: Bearer <token>.
# Free tier: 10,000 Neurons/day, reset 00:00 UTC; one image cost
# ~40 Neurons live (~250 images/day inside the free allowance).
# Override the model with CLOUDFLARE_MODEL.
DEFAULT_CLOUDFLARE_MODEL = settings.DEFAULTS["cloudflare_model"][1]
# Display label for OcrResult.engine / audit logs — the raw model ID
# (@cf/meta/...-instruct) is noisy there.
CLOUDFLARE_ENGINE_LABEL = "cloudflare-llama-3.2-11b-vision"
_CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4/accounts"

_ACCOUNT_ID_RE = re.compile(r"[0-9a-fA-F]{32}")
_MODEL_RE = re.compile(r"@?[A-Za-z0-9][A-Za-z0-9._/-]{0,127}")
_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

# The three local OCR models: file name -> (SHA-256, official source).
# Copied from rapidocr 3.10.1's default_models.yaml (PP-OCRv6 small det
# and rec, PP-OCRv4 mobile cls). They ship inside the rapidocr wheel; the
# URL is used only when a file is missing there.
_MODELSCOPE = ("https://www.modelscope.cn/models/RapidAI/RapidOCR/"
               "resolve/v3.10.0/onnx")
OCR_MODELS = {
    "det": ("PP-OCRv6_det_small.onnx",
            "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
            f"{_MODELSCOPE}/PP-OCRv6/det/PP-OCRv6_det_small.onnx"),
    "cls": ("ch_ppocr_mobile_v2.0_cls_mobile.onnx",
            "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
            f"{_MODELSCOPE}/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
    "rec": ("PP-OCRv6_rec_small.onnx",
            "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
            f"{_MODELSCOPE}/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx"),
}
_MODEL_DOWNLOAD_TIMEOUT = 300
_MODEL_MAX_BYTES = 64 * 1024 * 1024


class OcrUnavailable(RuntimeError):
    """The local OCR engine or one of its models cannot be used."""


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect from a vision provider.

    A redirect would resend the request, key header included, to whatever
    host the answer names. Neither provider's API redirects, so any
    redirect is refused before it is followed.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code,
            "redirect refused: a vision key is only sent to its own provider",
            headers, fp)


_KEYED_OPENER = urllib.request.build_opener(_RefuseRedirects)


def _open_keyed(req: urllib.request.Request, timeout: float):
    """Open a request that carries a key, refusing every redirect.

    Kept as one function so tests (and reviewers) can see that every
    keyed request goes through it.
    """
    return _KEYED_OPENER.open(req, timeout=timeout)


class VisionError(Exception):
    """Vision call failed (network, bad response, unsupported file)."""


class VisionRateLimited(VisionError):
    """Gemini free tier returned HTTP 429 after all retries."""


class VisionOverloaded(VisionError):
    """Gemini free tier returned HTTP 503 (high demand) after all retries."""


class VisionDailyLimit(VisionRateLimited):
    """Cloudflare daily free allowance used up (error 3036, HTTP 429).

    The allowance resets at 00:00 UTC, so retrying cannot help — the
    bridge raises this on the first attempt and never retries it.
    """


class VisionAuthError(VisionError):
    """No key set, or the key was rejected (HTTP 400/403)."""


def _truncate(text: str, limit: int = 300) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


_CLOUDFLARE_ACCOUNT_ID_FILE = os.path.expanduser(
    "~/.config/hermes-organizer/cloudflare_account_id"
)


def _read_account_id_file() -> str | None:
    """Account ID from the local config file, or None when absent.

    Standalone command line only. Inside Hermes the file is never read:
    one file in the home folder would serve every profile. The file holds
    the plain 32-hex-char Account ID (not a secret).
    """
    if in_hermes():
        return None
    try:
        with open(_CLOUDFLARE_ACCOUNT_ID_FILE, "r", encoding="utf-8") as fh:
            value = fh.read().strip()
    except OSError:
        return None
    return value or None


@dataclass
class OcrResult:
    text: str
    engine: str
    char_count: int


def _readable(path: str):
    """What to hand the OCR engine: the file itself, or a plain color copy.

    The engine reads raw pixel numbers. In a palette image those are color
    slots, not colors, and see-through parts come out black, so the text
    disappears. Photos can also be stored sideways with a note to turn them.
    """
    from PIL import Image, ImageOps

    try:
        with Image.open(path) as image:
            if image.mode in ("RGB", "L") and image.getexif().get(274, 1) == 1:
                return path
            image = ImageOps.exif_transpose(image)
            if getattr(image, "has_transparency_data",
                       image.mode in ("RGBA", "LA", "PA")):
                image = image.convert("RGBA")
                paper = Image.new("RGBA", image.size, "white")
                image = Image.alpha_composite(paper, image)
            out = io.BytesIO()
            image.convert("RGB").save(out, "PNG", compress_level=1)
            return out.getvalue()
    except (OSError, ValueError):
        return path  # the engine reports what is wrong with the file


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _packaged_models_dir() -> str | None:
    try:
        import rapidocr  # noqa: PLC0415 - optional until the first scan
    except ImportError:
        return None
    return os.path.join(os.path.dirname(rapidocr.__file__), "models")


def _fetch_model(url: str, dest: str, sha256: str) -> None:
    """Download one model from the official source; keep it only when its
    SHA-256 matches. No key is sent, so following the CDN's redirect is
    safe: the checksum decides what is kept."""
    from . import workspace  # noqa: PLC0415 - avoids an import cycle

    folder = workspace.subfolder("ocr-models")
    fd, tmp = tempfile.mkstemp(prefix=".download-", dir=folder)
    try:
        size = 0
        with os.fdopen(fd, "wb") as out, urllib.request.urlopen(
                url, timeout=_MODEL_DOWNLOAD_TIMEOUT) as resp:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > _MODEL_MAX_BYTES:
                    raise OcrUnavailable(f"OCR model at {url} is too large")
                out.write(chunk)
        if _sha256(tmp) != sha256:
            raise OcrUnavailable(
                f"the OCR model downloaded from {url} does not match its "
                "fixed checksum; it was not kept")
        os.replace(tmp, dest)
    except (OSError, urllib.error.URLError) as exc:
        raise OcrUnavailable(f"could not fetch an OCR model: {exc}") from exc
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def verified_model_paths() -> dict[str, str]:
    """``{"det": path, "cls": path, "rec": path}``, every file checked.

    A packaged model that fails its checksum is never loaded and never
    replaced from the network: a changed wheel is a problem to report,
    not to paper over.
    """
    packaged = _packaged_models_dir()
    if packaged is None:
        raise OcrUnavailable(
            "local OCR needs the rapidocr and onnxruntime packages; run "
            "`hermes plugins doctor hermes-organizer`")
    paths = {}
    for task, (name, sha256, url) in OCR_MODELS.items():
        path = os.path.join(packaged, name)
        if os.path.isfile(path):
            if _sha256(path) != sha256:
                raise OcrUnavailable(
                    f"the OCR model {name} in the rapidocr package does not "
                    "match its fixed checksum, so it was not loaded. "
                    "Reinstall the plugin's packages.")
            paths[task] = path
            continue
        from . import workspace  # noqa: PLC0415 - avoids an import cycle

        cached = workspace.safe_path(os.path.join("ocr-models", name))
        if not (os.path.isfile(cached) and _sha256(cached) == sha256):
            _fetch_model(url, cached, sha256)
        paths[task] = cached
    return paths


class LocalOcr:
    """RapidOCR wrapper. Engine is loaded lazily on first use."""

    ENGINE = "rapidocr-local"

    def __init__(self) -> None:
        self._engine = None

    def _load(self):
        if self._engine is None:
            paths = verified_model_paths()
            try:
                from rapidocr import RapidOCR  # noqa: PLC0415
            except ImportError as exc:
                raise OcrUnavailable(
                    "local OCR needs the rapidocr and onnxruntime packages"
                ) from exc
            self._engine = RapidOCR(params={
                "Det.model_path": paths["det"],
                "Cls.model_path": paths["cls"],
                "Rec.model_path": paths["rec"],
                "Global.log_level": "error",
            })
        return self._engine

    def extract(self, path: str) -> OcrResult:
        engine = self._load()
        output = engine(_readable(path))
        lines = [str(t) for t in (getattr(output, "txts", None) or ()) if t]
        text = "\n".join(lines)
        return OcrResult(text=text, engine=self.ENGINE, char_count=len(text))


class VisionBridge:
    """Vision bridge with two providers: Cloudflare Workers AI (Llama 3.2
    11B Vision) and Gemini.

    Off unless the user picked a provider in the plugin's settings
    (``vision_provider``: ``off``, the default, ``cloudflare`` or
    ``gemini``). The agent cannot turn it on: a tool call can only turn it
    down to ``off``. Keys come from Hermes's secret scope, for the active
    profile, and are sent only to their own provider: every keyed request
    goes through ``_open_keyed``, which refuses redirects.

    Shared behaviour: at least ``min_interval`` seconds between calls,
    exponential backoff on HTTP 429 and HTTP 503 (up to 3 retries
    each), 180s request timeout. Cloudflare error 3036 (daily free
    allowance spent) is never retried.
    """

    def __init__(
        self,
        provider: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        min_interval: float = 4.0,
        backoff_base: float = 2.0,
    ) -> None:
        resolved = (provider or settings.vision_provider()).strip().lower()
        if resolved not in ("gemini", "cloudflare"):
            raise ValueError(
                f"vision provider {resolved!r} is not on: pick 'cloudflare' "
                "or 'gemini' in the plugin's settings to turn vision on"
            )
        self.provider = resolved
        if self.provider == "cloudflare":
            self.api_token = api_key or get_credential("CLOUDFLARE_API_TOKEN")
            self.account_id = get_credential(
                "CLOUDFLARE_ACCOUNT_ID"
            ) or _read_account_id_file()
            self.model = model or str(settings.get("cloudflare_model"))
            self.engine_label = CLOUDFLARE_ENGINE_LABEL
            self.api_key = None
        else:
            self.api_key = (
                api_key
                or get_credential("GEMINI_API_KEY")
                or get_credential("VISION_API_KEY")
            )
            self.model = model or str(settings.get("gemini_model"))
            self.engine_label = self.model
            self.api_token = None
            self.account_id = None
        # The account ID and the model name go into the request's path:
        # anything but their plain shapes could aim the keyed request at
        # another endpoint on the same host.
        if self.account_id and not _ACCOUNT_ID_RE.fullmatch(self.account_id):
            raise ValueError("CLOUDFLARE_ACCOUNT_ID must be 32 hex characters")
        if not _MODEL_RE.fullmatch(self.model or "") or ".." in self.model:
            raise ValueError(f"vision model name {self.model!r} is not valid")
        self.min_interval = min_interval
        self.backoff_base = backoff_base
        self._last_call = 0.0  # monotonic time of the last request attempt
        # Set when a 400/403 (or a missing key) is seen, so the CLI can print
        # one warning line instead of one per file. Never holds key material.
        self.auth_error: str | None = None

    def available(self) -> bool:
        if self.provider == "cloudflare":
            return bool(self.account_id) and bool(self.api_token)
        return bool(self.api_key)

    # -- request plumbing -------------------------------------------------

    def _wait_for_slot(self) -> None:
        """Free-tier pacing: minimum gap between request attempts."""
        if self.min_interval <= 0:
            return
        wait_for = self._last_call + self.min_interval - time.monotonic()
        if wait_for > 0:
            time.sleep(wait_for)

    def _prepare_image(self, path: str) -> tuple[bytes, str]:
        """Read image bytes, downscaling with Pillow when the file is large.

        Returns (bytes, mime_type). Files over ~1.5 MB are resized so the
        longest side is at most 1568 px and re-encoded as JPEG quality 85
        in memory; smaller files go up untouched.
        """
        ext = os.path.splitext(path)[1].lower()
        mime = _MIME_BY_EXT.get(ext)
        if mime is None:
            raise VisionError(f"unsupported image type for vision: {ext or '(none)'}")
        size = os.path.getsize(path)
        if size <= _MAX_UPLOAD_BYTES:
            with open(path, "rb") as fh:
                return fh.read(), mime
        try:
            from PIL import Image
        except ImportError as exc:  # pragma: no cover - Pillow is installed
            raise VisionError("Pillow is required to downscale large images") from exc
        with Image.open(path) as img:
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            if max(img.size) > _MAX_SIDE_PX:
                img.thumbnail((_MAX_SIDE_PX, _MAX_SIDE_PX), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=85)
            return buf.getvalue(), "image/jpeg"

    def _post(self, payload: dict) -> dict:
        """One POST attempt, dispatched to the configured provider.

        Raises VisionRateLimited (429) / VisionDailyLimit (Cloudflare
        3036) / VisionOverloaded (503 or other 5xx) / VisionAuthError /
        VisionError; callers handle retries. Credential material is
        never logged or put in an error.
        """
        if self.provider == "cloudflare":
            return self._post_cloudflare(payload)
        return self._post_gemini(payload)

    @staticmethod
    def _retry_after(exc: urllib.error.HTTPError) -> float | None:
        """Retry-After header as seconds, or None when absent/unparseable."""
        try:
            value = exc.headers.get("Retry-After")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 - headers may be absent
            return None
        try:
            return float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None

    def _post_gemini(self, payload: dict) -> dict:
        """One Gemini POST attempt. Raises VisionRateLimited (429) /
        VisionOverloaded (503) / VisionAuthError / VisionError; callers
        handle retries. The key travels only as the x-goog-api-key
        header, to Google's host only, and is never logged or put in an
        error."""
        url = f"{_GEMINI_API_BASE}/{self.model}:generateContent"
        if not self.api_key:
            self.auth_error = (
                "No Gemini API key set — add GEMINI_API_KEY to Hermes "
                "(free key from Google AI Studio)"
            )
            raise VisionAuthError(self.auth_error)
        headers = {"Content-Type": "application/json",
                   "x-goog-api-key": self.api_key}
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        self._wait_for_slot()
        self._last_call = time.monotonic()
        try:
            with _open_keyed(req, timeout=180) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - best effort only
                pass
            if exc.code == 429:
                err = VisionRateLimited(
                    f"Gemini free tier rate limit (HTTP 429): {_truncate(body)}"
                )
                err.retry_after = self._retry_after(exc)  # type: ignore[attr-defined]
                raise err from exc
            if exc.code == 503:
                # v0.5: the free tier answers 503 ("high demand") when
                # overloaded — the beyond-vision folder test hit 7 of them
                # in two runs. Same treatment as 429: retryable, with the
                # Retry-After header honoured when the server sends one.
                err = VisionOverloaded(
                    f"Gemini free tier overloaded (HTTP 503): {_truncate(body)}"
                )
                err.retry_after = self._retry_after(exc)  # type: ignore[attr-defined]
                raise err from exc
            if exc.code in (400, 403):
                self.auth_error = (
                    "Gemini API key missing or invalid "
                    f"(HTTP {exc.code}) — check GEMINI_API_KEY"
                )
                raise VisionAuthError(self.auth_error) from exc
            raise VisionError(
                f"Gemini request failed (HTTP {exc.code}): {_truncate(body)}"
            ) from exc
        except TimeoutError as exc:
            # A read timeout surfaces raw (not wrapped in URLError); convert
            # it so callers see the documented VisionError type.
            raise VisionError(
                f"Gemini request timed out after 180s: {exc}"
            ) from exc
        except urllib.error.URLError as exc:
            raise VisionError(f"Gemini request failed (network): {exc.reason}") from exc

    def _post_cloudflare(self, payload: dict) -> dict:
        """One Cloudflare Workers AI /ai/run attempt.

        POSTs {"messages": [...]} to
        /client/v4/accounts/{account_id}/ai/run/{model} with
        ``Authorization: Bearer <token>`` (from Hermes's secret scope). The
        token is never logged or put in an error. Error mapping (per
        the official errors page): HTTP 429 carrying internal code
        3036 means the day's free allocation of 10,000 Neurons is
        spent — VisionDailyLimit, never retried; any other 429 (3040,
        capacity) is retryable; 5xx is VisionOverloaded; 400/403 is
        VisionAuthError. The 3036/3040 codes are detected by scanning
        the response body.
        """
        if not self.account_id:
            self.auth_error = (
                "No Cloudflare Account ID set — set "
                "CLOUDFLARE_ACCOUNT_ID or save it to "
                "~/.config/hermes-organizer/cloudflare_account_id"
            )
            raise VisionAuthError(self.auth_error)
        url = (
            f"{_CLOUDFLARE_API_BASE}/{self.account_id}"
            f"/ai/run/{self.model}"
        )
        if not self.api_token:
            self.auth_error = (
                "No Cloudflare API token set — add CLOUDFLARE_API_TOKEN "
                "to Hermes"
            )
            raise VisionAuthError(self.auth_error)
        headers = {"Content-Type": "application/json",
                   "Authorization": f"Bearer {self.api_token}"}
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        self._wait_for_slot()
        self._last_call = time.monotonic()
        try:
            with _open_keyed(req, timeout=180) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - best effort only
                pass
            if exc.code == 429:
                if "3036" in body:
                    # Daily free allowance spent — resets 00:00 UTC.
                    # Retrying cannot help; the caller must not retry.
                    raise VisionDailyLimit(
                        "Cloudflare daily free allowance used up "
                        "(error 3036, HTTP 429) — resets 00:00 UTC; "
                        "upgrade to Workers Paid or wait"
                    ) from exc
                err = VisionRateLimited(
                    f"Cloudflare capacity limit (HTTP 429): {_truncate(body)}"
                )
                err.retry_after = self._retry_after(exc)  # type: ignore[attr-defined]
                raise err from exc
            if exc.code >= 500:
                err = VisionOverloaded(
                    "Cloudflare overloaded "
                    f"(HTTP {exc.code}): {_truncate(body)}"
                )
                err.retry_after = self._retry_after(exc)  # type: ignore[attr-defined]
                raise err from exc
            if exc.code in (400, 403):
                hint = ""
                if "5016" in body or "Model Agreement" in body:
                    # Llama 3.2 model terms not agreed. Accept them in
                    # the dashboard (Workers AI model page), or submit
                    # the prompt "agree" to the model once.
                    hint = (
                        " — Llama 3.2 model terms not agreed: accept them "
                        "in the Cloudflare dashboard (Workers AI model "
                        "page), or submit the prompt 'agree' to the model"
                    )
                self.auth_error = (
                    "Cloudflare API token invalid or not allowed "
                    f"(HTTP {exc.code}) — check CLOUDFLARE_API_TOKEN and "
                    f"CLOUDFLARE_ACCOUNT_ID{hint}"
                )
                raise VisionAuthError(self.auth_error) from exc
            raise VisionError(
                f"Cloudflare request failed (HTTP {exc.code}): {_truncate(body)}"
            ) from exc
        except TimeoutError as exc:
            # A read timeout surfaces raw (not wrapped in URLError);
            # convert it so callers see the documented VisionError type.
            raise VisionError(
                f"Cloudflare request timed out after 180s: {exc}"
            ) from exc
        except urllib.error.URLError as exc:
            raise VisionError(
                f"Cloudflare request failed (network): {exc.reason}"
            ) from exc

    # -- public API -------------------------------------------------------

    def _payload(self, image_bytes: bytes, mime: str) -> dict:
        """Provider-specific request body for one prepared image."""
        b64 = base64.b64encode(image_bytes).decode("ascii")
        if self.provider == "cloudflare":
            # Native /ai/run endpoint: the model is in the URL, the
            # body carries only the messages.
            return {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": VISION_PROMPT},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:{mime};base64,{b64}"
                                },
                            },
                        ],
                    }
                ],
            }
        return {
            "contents": [
                {
                    "parts": [
                        {"text": VISION_PROMPT},
                        {
                            "inline_data": {
                                "mime_type": mime,
                                "data": b64,
                            }
                        },
                    ]
                }
            ]
        }

    def extract(self, path: str) -> OcrResult:
        """Describe + transcribe one image via the configured provider.
        Returns the same OcrResult shape as LocalOcr so the classifier
        can use it directly. Raises VisionAuthError without making a
        request when no credentials are set.
        """
        if not self.available():
            if self.provider == "cloudflare":
                self.auth_error = (
                    "No Cloudflare credentials set — add "
                    "CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID to Hermes"
                )
            else:
                self.auth_error = (
                    "No Gemini API key set — add GEMINI_API_KEY to Hermes "
                    "(free key from Google AI Studio)"
                )
            raise VisionAuthError(self.auth_error)
        image_bytes, mime = self._prepare_image(path)
        payload = self._payload(image_bytes, mime)
        last_exc: VisionError | None = None
        # Initial attempt + up to 3 retries on 429 and on 503/5xx.
        # VisionDailyLimit (Cloudflare 3036) is never retried: the
        # allowance only resets at 00:00 UTC.
        for attempt in range(4):
            try:
                data = self._post(payload)
                break
            except VisionDailyLimit:
                raise
            except (VisionRateLimited, VisionOverloaded) as exc:
                last_exc = exc
                if attempt == 3:
                    if self.provider == "cloudflare":
                        if isinstance(exc, VisionOverloaded):
                            raise VisionOverloaded(
                                "Cloudflare overloaded (HTTP 5xx) "
                                "after 3 retries"
                            ) from exc
                        raise VisionRateLimited(
                            "Cloudflare rate limit (HTTP 429) after 3 retries"
                        ) from exc
                    if isinstance(exc, VisionOverloaded):
                        raise VisionOverloaded(
                            "Gemini free tier overloaded (HTTP 503) "
                            "after 3 retries"
                        ) from exc
                    raise VisionRateLimited(
                        "Gemini free tier rate limit (HTTP 429) after 3 retries"
                    ) from exc
                delay = self.backoff_base * (2 ** attempt)
                retry_after = getattr(exc, "retry_after", None)
                if retry_after:
                    try:
                        delay = min(float(retry_after), 60.0)
                    except (TypeError, ValueError):
                        pass
                if delay > 0:
                    time.sleep(delay)
        else:  # pragma: no cover - loop always breaks or raises
            raise last_exc  # type: ignore[misc]
        text = self._response_text(data)
        return OcrResult(text=text, engine=self.engine_label, char_count=len(text))

    def _response_text(self, data: dict) -> str:
        """Extract the description text from a provider response.

        Gemini: candidates[0].content.parts[*].text. Cloudflare
        (native /ai/run): result.response, with the abandoned
        OpenAI-compatible choices[0].message.content as a fallback.
        Missing parts mean an empty transcription, never a crash.
        """
        if self.provider == "cloudflare":
            try:
                content = data["result"]["response"]
            except (KeyError, TypeError):
                try:
                    content = data["choices"][0]["message"]["content"]
                except (KeyError, IndexError, TypeError):
                    return ""
            return content if isinstance(content, str) else ""
        try:
            parts = data["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError, TypeError):
            return ""
        texts = [str(p.get("text", "")) for p in parts if isinstance(p, dict)]
        return "\n".join(t for t in texts if t)


def render_pdf_page(path: str) -> str | None:
    """First page of a PDF as a temporary PNG, for a vision look at a
    scanned document. None when it cannot be rendered (pdf2image and
    poppler are optional). The caller removes the file.
    """
    try:
        from pdf2image import convert_from_path  # type: ignore

        page = convert_from_path(path, first_page=1, last_page=1, dpi=150)[0]
    except Exception:  # noqa: BLE001 - optional dependency, or a bad PDF
        return None
    from . import workspace  # noqa: PLC0415 - avoids an import cycle

    fd, tmp_path = tempfile.mkstemp(suffix=".png",
                                    dir=workspace.subfolder("tmp"))
    os.close(fd)
    page.save(tmp_path)
    return tmp_path


def extract_text(path: str, ocr: LocalOcr | None = None) -> OcrResult:
    """Best-effort text extraction for one file. PDFs need poppler; otherwise skipped."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        try:
            from pdf2image import convert_from_path  # type: ignore

            pages = convert_from_path(path, first_page=1, last_page=3, dpi=200)
        except Exception as exc:  # noqa: BLE001 - poppler missing is expected
            return OcrResult(text="", engine=f"pdf-skipped: {exc}", char_count=0)
        ocr = ocr or LocalOcr()
        texts = []
        for page in pages:
            # One temp file per page (v0.2 fix: the old fixed path overwrote
            # itself on multi-page PDFs and raced concurrent scans).
            from . import workspace  # noqa: PLC0415 - avoids an import cycle

            tmp = tempfile.NamedTemporaryFile(
                suffix=".png", delete=False, dir=workspace.subfolder("tmp"))
            tmp_path = tmp.name
            tmp.close()
            try:
                page.save(tmp_path)
                texts.append(ocr.extract(tmp_path).text)
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        joined = "\n".join(texts)
        return OcrResult(text=joined, engine="rapidocr-local+pdf2image", char_count=len(joined))
    if ext in SUPPORTED_IMAGE_EXTS:
        return (ocr or LocalOcr()).extract(path)
    return OcrResult(text="", engine="unsupported-type", char_count=0)
