"""Small Kiro sign-in gaps against kiro-cli: a lapsed client registration, the social
sign-out revoke, ``whoami`` naming the key, and the social ``provider`` field.

Each test here fails on the code before the change and passes after it. Nothing here
reaches an issuer: the revoke's HTTP session is faked at ``aiohttp.ClientSession``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from datetime import datetime, timezone

import pytest

from kiro_crew import cli_kas
from kiro_crew.auth import refresh
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.auth.whoami import resolve_signed_in, whoami_document
from kiro_crew.cloud.login import parse_login_output
from kiro_crew.testing.wait import default_timeout

_PAST = datetime(2000, 1, 1, tzinfo=timezone.utc)
_FUTURE = datetime(2099, 1, 1, tzinfo=timezone.utc)
_ARN = "arn:aws:kiro:us-east-1:1:profile/p1"
_BUILT_IN = "https://prod.us-east-1.auth.desktop.kiro.dev"
#: ``auth.login.endpoints.SOCIAL_SERVICE_EXTRA_KEY``, spelled out so this file imports on
#: the code before it (the proof run reverts the production change).
SOCIAL_SERVICE_EXTRA_KEY = "social_service"


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kirocrew kas")
    cli_kas.add_kas_parser(parser)
    return parser.parse_args(list(argv))


def _sso(*, lapse: int | None, expires_at: datetime = _PAST, identity="builder_id") -> KasToken:
    return KasToken(
        access_token="atk-secret",
        expires_at=expires_at,
        provider="BuilderId" if identity == "builder_id" else "Enterprise",
        identity=identity,
        refresh_token="rtk-secret",
        profile_arn=_ARN,
        region="us-east-1",
        client_id="cid",
        client_secret="csecret",
        client_secret_expires_at=lapse,
    )


def _social(provider="Github", issuer: str | None = _BUILT_IN) -> KasToken:
    return KasToken(
        access_token="atk-secret",
        expires_at=_FUTURE,
        provider=provider,
        identity="social",
        refresh_token="rtk-social-secret",
        profile_arn=_ARN,
        extra={} if issuer is None else {SOCIAL_SERVICE_EXTRA_KEY: issuer},
    )


@pytest.fixture
def home_store(tmp_path, monkeypatch) -> TokenStore:
    from kiro_crew.auth import bridge

    store = TokenStore(tmp_path)
    monkeypatch.setattr(bridge, "default_token_store", lambda: store)
    return store


# ── B4: an expired client registration cannot renew ──


class TestLapsedRegistration:
    def test_an_expired_token_on_a_lapsed_registration_is_not_usable(self):
        assert not _sso(lapse=int(time.time()) - 60).is_usable()

    def test_identity_center_lapses_the_same_way(self):
        assert not _sso(lapse=int(time.time()) - 60, identity="identity_center").is_usable()

    def test_a_live_registration_still_renews(self):
        assert _sso(lapse=int(time.time()) + 86400).is_usable()

    def test_an_access_token_still_inside_its_life_stays_usable(self):
        assert _sso(lapse=int(time.time()) - 60, expires_at=_FUTURE).is_usable()

    def test_login_starts_a_new_sign_in_over_a_slot_that_cannot_renew(
        self, home_store, capsys, monkeypatch
    ):
        """``kas login`` starts a sign-in over this slot, not "Already signed in"."""
        home_store.save(_sso(lapse=int(time.time()) - 60))
        assert resolve_signed_in(home_store) is None
        from kiro_crew import cli_kas_login

        started: list[str] = []

        async def _device_login(store, **kwargs):
            started.append(kwargs["replaces"])
            return 0

        monkeypatch.setattr(cli_kas_login, "_run_device_login", _device_login)
        assert cli_kas.kas_cmd(_parse("login")) == 0
        assert not parse_login_output(capsys.readouterr().out).already_logged_in
        assert started == ["builder_id"]

    def test_a_crew_task_names_the_lapsed_registration_not_a_missing_token(self):
        from types import SimpleNamespace

        from kiro_crew.crew_image.runtime.container import common
        from kiro_crew.crew_image.runtime.container.supervisor import backend

        delivered = _sso(lapse=int(time.time()) - 60).to_json()
        with pytest.raises(common.ConfigError) as err:
            backend.seed_model_identity(SimpleNamespace(), {backend.ENV_KIRO_IDENTITY: delivered})
        assert "client registration has expired" in str(err.value)
        assert "no refresh token" not in str(err.value)


# ── B14: sign-out revokes a social sign-in at the provider ──


class _Resp:
    def __init__(self, status: int):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    """Stands in for ``aiohttp.ClientSession``: records each POST; *fail* raises
    instead, the way a dead network does."""

    calls: list[tuple[str, dict]] = []
    proxies: list[str | None] = []
    fail: BaseException | None = None
    status = 200

    def __init__(self, *, connector=None):
        assert isinstance(connector, _Connector), "names must resolve off the loop's executor"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def post(self, url, *, json=None, headers=None, proxy=None, allow_redirects=True):  # noqa: A002
        if type(self).fail is not None:
            raise type(self).fail
        assert allow_redirects is False, "a redirect would carry the token elsewhere"
        type(self).calls.append((url, json))
        type(self).proxies.append(proxy)
        return _Resp(type(self).status)


class _Connector:
    def __init__(self, *, resolver=None):
        assert isinstance(resolver, refresh._DaemonResolver)
        self._resolver = resolver


def _join_lookups():
    """Wait for every revoke lookup thread to end, so none outlives a test's patches."""
    import threading

    for thread in threading.enumerate():
        if thread.name == "kirocrew-revoke-lookup":
            thread.join(default_timeout())
            assert not thread.is_alive()


@pytest.fixture
def revoke_session(monkeypatch):
    _Session.calls = []
    _Session.proxies = []
    _Session.fail = None
    _Session.status = 200
    monkeypatch.delenv("KIRO_AUTH_SERVICE_URL", raising=False)
    monkeypatch.setattr(refresh.aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(refresh.aiohttp, "TCPConnector", _Connector)
    # No read of this host's proxy settings.
    monkeypatch.setattr(refresh, "resolve_proxy", lambda url: None)
    yield _Session
    _join_lookups()


class TestSocialRevoke:
    def test_logout_revokes_the_social_refresh_token_at_the_built_in_host(
        self, home_store, revoke_session
    ):
        home_store.save(_social())
        asyncio.run(KasLoginService(home_store).logout("social"))
        assert home_store.resolve() is None
        assert revoke_session.calls == [
            (
                "https://prod.us-east-1.auth.desktop.kiro.dev/logout",
                {"refreshToken": "rtk-social-secret"},
            )
        ]
        assert refresh.REVOKE_DEADLINE_SECS <= 5

    def test_a_failed_revoke_still_ends_signed_out(self, home_store, revoke_session, caplog):
        revoke_session.fail = OSError("down")
        home_store.save(_social())
        with caplog.at_level(logging.DEBUG, logger="kiro_crew.auth.refresh"):
            asyncio.run(KasLoginService(home_store).logout("social"))
        assert home_store.resolve() is None
        assert "rtk-social-secret" not in caplog.text

    def test_a_failure_after_the_delete_still_revokes(
        self, home_store, revoke_session, monkeypatch
    ):
        """Once the social slot is gone no retry can find its token, so a later step
        that fails (the sign-out marker) must not skip the revoke."""
        from kiro_crew.auth.store import TokenStoreError

        home_store.save(_social())

        def _marker_fails():
            raise TokenStoreError("disk full")

        monkeypatch.setattr(home_store, "bump_signout_generation", _marker_fails)
        with pytest.raises(TokenStoreError):
            asyncio.run(KasLoginService(home_store).logout("social"))
        assert [body for _, body in revoke_session.calls] == [{"refreshToken": "rtk-social-secret"}]

    def test_a_delete_that_falls_back_still_revokes_what_it_read(
        self, home_store, revoke_session, monkeypatch
    ):
        from kiro_crew.auth.store import TokenStoreError

        home_store.save(_social())

        def _read_then_fail(identity, should_delete):
            should_delete(home_store.load(identity))
            raise TokenStoreError("transient")

        monkeypatch.setattr(home_store, "delete_if", _read_then_fail)
        asyncio.run(KasLoginService(home_store).logout("social"))
        assert home_store.resolve() is None
        assert [body for _, body in revoke_session.calls] == [{"refreshToken": "rtk-social-secret"}]

    def test_a_stalled_lookup_is_abandoned_at_the_deadline(
        self, home_store, revoke_session, monkeypatch
    ):
        """Sign-out returns while the proxy lookup is still stuck: the lookup runs on a
        daemon thread the caller's loop never joins. Nothing is required of WHEN the
        lookup starts, only that sign-out did not wait for it to be released."""
        import threading

        entered, release = threading.Event(), threading.Event()

        def _stuck(url):
            entered.set()
            assert release.wait(default_timeout()), "the test never released the lookup"
            raise OSError("released")  # never a real lookup after the test

        monkeypatch.setattr(refresh, "REVOKE_DEADLINE_SECS", 0.2)  # flake-ok: must expire, untimed
        monkeypatch.setattr(refresh, "resolve_proxy", _stuck)
        home_store.save(_social())
        try:
            asyncio.run(KasLoginService(home_store).logout("social"))
            returned_unreleased = not release.is_set()
            sent_by_then = list(revoke_session.calls)
            reached = entered.wait(default_timeout())
        finally:
            release.set()
        _join_lookups()
        assert returned_unreleased and reached
        assert home_store.resolve() is None
        assert sent_by_then == []

    def test_a_stalled_dns_answer_does_not_hold_the_process_open(self, tmp_path):
        """``kas logout`` must EXIT while name resolution is still stuck: a lookup in an
        executor worker would be joined at interpreter exit. The child gives up on the
        revoke only once its DNS lookup is reached (as the deadline does), then exits
        with the lookup still blocked."""
        import subprocess
        import sys

        script = tmp_path / "revoke_child.py"
        script.write_text(
            "import asyncio, socket, threading\n"
            "entered, stuck = threading.Event(), threading.Event()\n"
            "def _hang(*a, **k):\n"
            "    entered.set()\n"
            "    stuck.wait(600)\n"
            "    raise OSError('released')\n"
            "socket.getaddrinfo = _hang\n"
            "from kiro_crew.auth import refresh\n"
            "from kiro_crew.auth.store import KasToken\n"
            "refresh.resolve_proxy = lambda url: None\n"
            "refresh.REVOKE_DEADLINE_SECS = 600.0\n"
            "token = KasToken.from_json(" + repr(_social().to_json()) + ")\n"
            "async def main():\n"
            "    revoke = asyncio.ensure_future(refresh.revoke_social(token))\n"
            "    while not entered.is_set():\n"
            "        await asyncio.sleep(0.01)\n"
            "    revoke.cancel()\n"
            "    try:\n"
            "        await revoke\n"
            "    except asyncio.CancelledError:\n"
            "        pass\n"
            "asyncio.run(main())\n"
            "print('returned', not stuck.is_set())\n",
            encoding="utf-8",
        )
        done = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
            cwd=str(tmp_path),
        )
        assert done.returncode == 0, done.stderr[-2000:]
        assert "returned True" in done.stdout, done.stdout

    def test_the_resolver_answers_without_aiohttp_3_10_names(self, monkeypatch):
        """setup.cfg allows aiohttp 3.9, which has no ``aiohttp.abc.ResolveResult``."""
        import aiohttp.abc

        monkeypatch.delattr(aiohttp.abc, "ResolveResult", raising=False)
        hosts = asyncio.run(refresh._DaemonResolver().resolve("127.0.0.1", 443))
        _join_lookups()
        assert hosts and hosts[0]["host"] == "127.0.0.1" and hosts[0]["port"] == 443

    def test_the_revoke_takes_the_proxy_the_refresh_path_uses(
        self, home_store, revoke_session, monkeypatch
    ):
        monkeypatch.setattr(refresh, "resolve_proxy", lambda url: "https://proxy.example:443")
        home_store.save(_social())
        asyncio.run(KasLoginService(home_store).logout("social"))
        assert home_store.resolve() is None
        assert revoke_session.proxies == ["https://proxy.example:443"]

    def test_a_refused_revoke_still_ends_signed_out(self, home_store, revoke_session):
        revoke_session.status = 500
        home_store.save(_social())
        asyncio.run(KasLoginService(home_store).logout("social"))
        assert home_store.resolve() is None

    def test_the_cli_logout_revokes_too(self, home_store, revoke_session, capsys):
        home_store.save(_social())
        assert cli_kas.kas_cmd(_parse("logout")) == 0
        assert "Signed out of Kiro Crew." in capsys.readouterr().out
        assert [url for url, _ in revoke_session.calls] == [
            "https://prod.us-east-1.auth.desktop.kiro.dev/logout"
        ]

    @pytest.mark.parametrize("issuer", ["https://mirror.example.com", None])
    def test_a_token_from_another_or_unknown_issuer_is_never_sent(
        self, home_store, revoke_session, issuer
    ):
        """A mirror's token, or one stored before the issuer was recorded, stays local
        whatever this shell's ``KIRO_AUTH_SERVICE_URL`` says."""
        home_store.save(_social(issuer=issuer))
        asyncio.run(KasLoginService(home_store).logout("social"))
        assert home_store.resolve() is None
        assert revoke_session.calls == []

    def test_a_social_sign_in_records_the_service_it_asked(self, monkeypatch):
        """The issuer is the service the token request went to, even when the setting
        changes while that request is in flight."""
        from kiro_crew.auth.login import portal
        from kiro_crew.auth.store import SocialProvider

        class _Answer:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def json(self, content_type=None):
                return {"accessToken": "a", "refreshToken": "r", "profileArn": _ARN}

        class _Exchange:
            def post(self, url, **kwargs):
                assert url.startswith("https://mirror.example.com/")
                # A reload lands while the request is out.
                monkeypatch.delenv("KIRO_AUTH_SERVICE_URL")
                return _Answer()

        monkeypatch.setenv("KIRO_AUTH_SERVICE_URL", "https://mirror.example.com")
        monkeypatch.setattr(portal, "resolve_proxy", lambda url: None)
        token = asyncio.run(
            portal.exchange_code(SocialProvider.GOOGLE, "c", "v", "http://x", session=_Exchange())
        )
        assert token.extra == {SOCIAL_SERVICE_EXTRA_KEY: "https://mirror.example.com"}

    @pytest.mark.parametrize(
        ("rotated", "issuer"),
        [("rtk-new", "https://mirror.example.com"), (None, _BUILT_IN)],
    )
    def test_a_refresh_records_who_issued_the_refresh_token_it_keeps(
        self, monkeypatch, rotated, issuer
    ):
        """A replacement token is the answering service's; a kept one keeps its issuer."""

        class _Answer:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def json(self):
                body = {"accessToken": "a2", "expiresIn": 3600, "profileArn": _ARN}
                if rotated:
                    body["refreshToken"] = rotated
                return body

        class _Refresh:
            def post(self, url, **kwargs):
                return _Answer()

        monkeypatch.setenv("KIRO_AUTH_SERVICE_URL", "https://mirror.example.com")
        monkeypatch.setattr(refresh, "resolve_proxy", lambda url: None)
        renewed = asyncio.run(refresh._refresh_social(_social(), session=_Refresh()))
        assert renewed.extra[SOCIAL_SERVICE_EXTRA_KEY] == issuer

    def test_the_revoke_sends_the_token_the_delete_removed(self, home_store, revoke_session):
        """Read under the refresh lock the delete takes: a rotation that landed first
        is the token revoked, never its predecessor."""
        home_store.save(_social())
        rotated = _social()
        rotated.refresh_token = "rtk-rotated-secret"
        real_delete_if = home_store.delete_if

        def _rotate_then_delete_if(identity, should_delete):
            if identity == "social":
                home_store.save(rotated)
            return real_delete_if(identity, should_delete)

        home_store.delete_if = _rotate_then_delete_if
        asyncio.run(KasLoginService(home_store).logout("social"))
        assert home_store.resolve() is None
        assert [body for _, body in revoke_session.calls] == [
            {"refreshToken": "rtk-rotated-secret"}
        ]

    def test_a_non_social_sign_out_revokes_nothing(self, home_store, revoke_session):
        home_store.save(_sso(lapse=None, expires_at=_FUTURE))
        asyncio.run(KasLoginService(home_store).logout("builder_id"))
        assert revoke_session.calls == []


# ── A4: whoami names the key when agent.kas_api_key_first puts it first ──


class TestWhoamiNamesTheKey:
    def test_a_stored_sign_in_behind_the_key_says_the_key_runs(
        self, home_store, capsys, monkeypatch
    ):
        from kiro_crew.agent_sdk import engine_sign_in

        home_store.save(_social("Google"))
        keyed = engine_sign_in.EngineSignIn(engine_sign_in.API_KEY, "key-id")
        monkeypatch.setattr(engine_sign_in, "engine_sign_in", lambda *a, **k: keyed)
        assert cli_kas.kas_cmd(_parse("whoami")) == 0
        out = capsys.readouterr().out
        assert "Signed in to Kiro Crew: SocialGoogle" in out
        assert "New Kiro Agent chats on this host sign in with KIRO_API_KEY" in out

    def test_the_stored_sign_in_alone_names_no_key(self, home_store, capsys, monkeypatch):
        from kiro_crew.agent_sdk import engine_sign_in

        home_store.save(_social("Google"))
        own = engine_sign_in.EngineSignIn(engine_sign_in.LOGIN, "fp")
        monkeypatch.setattr(engine_sign_in, "engine_sign_in", lambda *a, **k: own)
        assert cli_kas.kas_cmd(_parse("whoami")) == 0
        assert "KIRO_API_KEY" not in capsys.readouterr().out


# ── A11: the social label keeps its readers and gains kiro-cli's provider ──


class TestSocialProviderField:
    def test_github_keeps_the_label_and_names_the_provider_as_kiro_cli_does(self):
        assert whoami_document(_social("Github")) == {
            "accountType": "SocialGithub",
            "provider": "GitHub",
        }

    def test_google(self):
        assert whoami_document(_social("Google")) == {
            "accountType": "SocialGoogle",
            "provider": "Google",
        }

    def test_a_non_social_document_has_no_provider(self):
        assert "provider" not in whoami_document(_sso(lapse=None, expires_at=_FUTURE))
