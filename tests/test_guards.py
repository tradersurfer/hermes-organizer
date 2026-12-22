"""Credentials are refused in arguments; ordinary words are not."""
import pytest

from hermes_organizer.guards import credential_problem


@pytest.mark.parametrize("args", [
    {"api_key": "x"},
    {"note": "Bearer abcdefgh12345"},
    {"note": "my password: hunter2"},
    {"folder": "sk-abcdef123456"},
    {"approved_file_ids": ["ok", "ghp_abcdefghij1234567890"]},
    {"options": {"nested": {"client_secret": "x"}}},
    {"note": "ya29.a0AfH6SMBxxxxxxxxxxxx"},
])
def test_credentials_are_refused_and_never_echoed(args):
    problem = credential_problem(args)
    assert problem
    for secret in ("hunter2", "abcdefgh12345", "sk-abcdef", "ghp_", "a0Af"):
        assert secret not in problem


@pytest.mark.parametrize("args", [
    {"folder": "/home/me/Authentic Goods/Author photos"},
    {"note": "approved by the author, as a token of thanks"},
    {"drive_folder_id": "1lTSH_AZkkd1kP2kHMgRnfverxH9By4_Q"},
    {"approved_file_ids": ["1lTSH_AZkkd1kP2kHMgRnfverxH9By4_Q"]},
    {"execute": True, "limit": 10},
])
def test_ordinary_arguments_pass(args):
    assert credential_problem(args) is None
