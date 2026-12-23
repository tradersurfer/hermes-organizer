"""The Drive channel: which one is used, and what each failure means.

Hermes is faked with the documented helper's own shape
(credentialed_provider_request). No network.
"""
import json
import sys
import types
from urllib.parse import parse_qs, urlsplit

import pytest

from hermes_organizer import drive_channel
from hermes_organizer.errors import (
    DriveAuthError,
    DriveCliError,
    DriveTimeoutError,
)


class _Response:
    def __init__(self, status=200, body=None, headers=None):
        self.status, self.headers = status, headers or {}
        self.body = json.dumps(body if body is not None else {}).encode()

    @property
    def text(self):
        return self.body.decode()

    def json(self):
        return json.loads(self.body)


# Named and placed like httpx's base class: the channel recognises network
# errors that way, so it need not import httpx.
_HTTPError = type("HTTPError", (Exception,), {"__module__": "httpx"})
_ReadTimeout = type("ReadTimeout", (_HTTPError,), {"__module__": "httpx"})


@pytest.fixture()
def hermes(monkeypatch):
    """A fake Hermes. ``replies`` are returned (or raised) in order."""
    calls, replies = [], []

    def request(provider, method, url, *, json=None, headers=None, timeout=30):
        calls.append({"provider": provider, "method": method, "url": url,
                      "json": json})
        reply = replies.pop(0) if replies else _Response()
        if isinstance(reply, Exception):
            raise reply
        return reply

    mod = types.ModuleType("hermes_cli.plugin_provider_requests")
    mod.credentialed_provider_request = request
    mod.ProviderNotSignedIn = type("ProviderNotSignedIn", (RuntimeError,), {})
    pkg = types.ModuleType("hermes_cli")
    pkg.__path__ = []
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    monkeypatch.setenv("ORGANIZER_DRIVE_CHANNEL", "hermes")
    monkeypatch.setattr(drive_channel.time, "sleep", lambda s: None)
    return types.SimpleNamespace(calls=calls, replies=replies, mod=mod)


def _args(verb, params, body=None):
    out = ["files", verb, "--params", json.dumps(params)]
    return out + (["--json", json.dumps(body)] if body is not None else [])


UPDATE = _args("update", {"fileId": "f1", "addParents": "new",
                          "removeParents": "old"}, {"name": "a.jpg"})
GET = _args("get", {"fileId": "f1", "fields": "id,name"})


def test_update_is_one_patch_with_name_and_parents(hermes):
    drive_channel.call(UPDATE)
    [call] = hermes.calls
    url = urlsplit(call["url"])
    assert (call["method"], url.hostname) == ("PATCH", "www.googleapis.com")
    assert url.path == "/drive/v3/files/f1"
    assert parse_qs(url.query) == {"addParents": ["new"],
                                   "removeParents": ["old"]}
    assert call["json"] == {"name": "a.jpg"}


def test_list_passes_query_token_and_fields_through(hermes):
    hermes.replies.append(_Response(body={"files": [], "nextPageToken": "t"}))
    params = {"q": "'a' in parents and name = 'it\\'s & co'",
              "fields": "files(id),nextPageToken", "pageToken": "p2",
              "pageSize": 1000}
    assert drive_channel.call(_args("list", params))["nextPageToken"] == "t"
    sent = parse_qs(urlsplit(hermes.calls[0]["url"]).query)
    assert sent == {k: [str(v)] for k, v in params.items()}


@pytest.mark.parametrize("verb", ["delete", "emptyTrash", "copy", ""])
@pytest.mark.parametrize("channel", ["hermes", "cli", "demo"])
def test_no_other_verb_reaches_any_channel(hermes, monkeypatch, verb, channel):
    monkeypatch.setenv("ORGANIZER_DRIVE_CHANNEL", channel)
    monkeypatch.setattr(
        "subprocess.run", lambda *a, **k: pytest.fail("reached the CLI"))
    with pytest.raises(ValueError, match="not allowed"):
        drive_channel.call(_args(verb, {"fileId": "f1"}))
    assert hermes.calls == []


@pytest.mark.parametrize("reply", [
    _Response(503), _Response(500), _ReadTimeout("slow")])
def test_a_write_with_unknown_outcome_is_never_resent(hermes, reply):
    hermes.replies.append(reply)
    with pytest.raises(DriveTimeoutError, match="may still have applied"):
        drive_channel.call(UPDATE)
    assert len(hermes.calls) == 1


@pytest.mark.parametrize("reply", [
    _Response(503), _Response(429), _ReadTimeout("slow")])
def test_a_read_is_retried(hermes, reply):
    hermes.replies += [reply, _Response(body={"id": "f1"})]
    assert drive_channel.call(GET) == {"id": "f1"}
    assert len(hermes.calls) == 2


def test_a_rate_limited_write_is_retried(hermes):
    limited = _Response(403, {"error": {"errors": [
        {"reason": "userRateLimitExceeded"}]}})
    hermes.replies += [limited, _Response(429), _Response(body={"id": "f1"})]
    assert drive_channel.call(UPDATE) == {"id": "f1"}
    assert len(hermes.calls) == 3


def test_a_plain_403_is_refused_at_once(hermes):
    hermes.replies.append(_Response(403, {"error": "insufficientPermissions"}))
    with pytest.raises(DriveCliError) as info:
        drive_channel.call(UPDATE)
    assert "403" in info.value.stderr
    assert len(hermes.calls) == 1


def test_not_signed_in_names_the_command(hermes):
    hermes.replies.append(hermes.mod.ProviderNotSignedIn(
        "Run `hermes auth add hermes-organizer:google-drive`."))
    with pytest.raises(DriveAuthError, match="hermes auth add"):
        drive_channel.call(GET)


def test_download_writes_the_bytes(hermes, tmp_path):
    reply = _Response()
    reply.body = b"\x89PNG"
    hermes.replies.append(reply)
    dest = tmp_path / "sub" / "a.png"
    drive_channel.download("f1", str(dest))
    assert dest.read_bytes() == b"\x89PNG"
    assert hermes.calls[0]["url"].endswith("/f1?alt=media")


def test_inside_hermes_the_channel_is_always_hermes(hermes, monkeypatch):
    """Teknium's review, items 3 and 6: no installed program and no
    environment variable can take Drive away from Hermes's sign-in."""
    for value in ("cli", "auto", "demo", "ftp"):
        monkeypatch.setenv("ORGANIZER_DRIVE_CHANNEL", value)
        assert drive_channel.channel_name() == "hermes"


def test_there_is_no_command_line_route_to_drive():
    """The hatch_gws_cli route is gone, and nothing starts a program."""
    import inspect

    source = inspect.getsource(drive_channel)
    assert "hatch_gws_cli" not in source.split('"""', 2)[2]
    assert "subprocess" not in source
    assert not hasattr(drive_channel, "DRIVE_CLI")


def test_outside_hermes_drive_says_it_needs_hermes(monkeypatch):
    monkeypatch.delenv("ORGANIZER_DRIVE_CHANNEL", raising=False)
    with pytest.raises(DriveAuthError, match="Hermes"):
        drive_channel.call(GET)


# --- credentials ---

def _fake_scope(monkeypatch, get_secret):
    agent = types.ModuleType("agent")
    agent.__path__ = []
    scope = types.ModuleType("agent.secret_scope")
    scope.get_secret = get_secret
    monkeypatch.setitem(sys.modules, "agent", agent)
    monkeypatch.setitem(sys.modules, "agent.secret_scope", scope)


def test_vision_keys_come_from_the_secret_scope_in_hermes(monkeypatch):
    from hermes_organizer.ocr import VisionBridge

    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "another-profile")
    acct = "0123456789abcdef0123456789abcdef"
    scope = {"CLOUDFLARE_API_TOKEN": "mine", "CLOUDFLARE_ACCOUNT_ID": acct}
    _fake_scope(monkeypatch, lambda name, default=None: scope.get(name))
    bridge = VisionBridge(provider="cloudflare")
    assert (bridge.api_token, bridge.account_id) == ("mine", acct)


def test_a_refused_scope_means_no_key_not_the_environment(monkeypatch):
    from hermes_organizer.credentials import get_credential

    def refuse(name, default=None):
        raise RuntimeError("no profile scope")

    monkeypatch.setenv("GEMINI_API_KEY", "another-profile")
    _fake_scope(monkeypatch, refuse)
    assert get_credential("GEMINI_API_KEY") is None


def test_no_other_credential_store_is_read_in_hermes(monkeypatch):
    from hermes_organizer.ocr import VisionBridge

    vault = types.ModuleType("dynamic_credentials")
    vault.DynamicCredentialError = RuntimeError
    vault.url_with_surrogate_query_param = lambda *a, **k: pytest.fail("vault")
    vault.add_surrogate_to_request = lambda *a, **k: pytest.fail("vault")
    monkeypatch.setitem(sys.modules, "dynamic_credentials", vault)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    _fake_scope(monkeypatch, lambda name, default=None: None)
    assert VisionBridge(provider="gemini", api_key=None).available() is False
    cloudflare = VisionBridge(provider="cloudflare")
    cloudflare.account_id = "acct"
    assert cloudflare.available() is False
