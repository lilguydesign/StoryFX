"""A refused refresh token must end the session instead of being retried forever.

Synthetic provider only: no network, no FormaFX account, no message sent.
"""
from cryptography.fernet import Fernet
import pytest
from storyfx_server.auth_client import AuthClient
from storyfx_server.auth_sessions import AuthSessions
from storyfx_server.store import DomainError, Store


class Provider:
    def __init__(self):
        self.refused, self.owner_down, self.refreshes, self.owner_calls = False, False, 0, 0
        self.live = 'refresh-1'

    def refresh(self, refresh):
        self.refreshes += 1
        if self.refused or refresh != self.live:
            raise DomainError('AUTH_REFUSED', 401)
        self.live = refresh + '-next'
        return {'access_token': 'access-' + self.live, 'refresh_token': self.live, 'expires_at': 5000}

    def owner(self, access):
        self.owner_calls += 1
        if self.owner_down:
            raise DomainError('AUTH_UNAVAILABLE', 503)
        return {'id': 'owner-a', 'email': 'owner-a@example.invalid'}


@pytest.fixture
def setup(tmp_path):
    now = [1000.0]
    store = Store(tmp_path / 'auth.db', clock=lambda: now[0])
    provider = Provider()
    sessions = AuthSessions(store, provider, Fernet.generate_key())
    cookie = sessions.create({'id': 'owner-a', 'email': 'owner-a@example.invalid',
                              'access_token': 'access-0', 'refresh_token': 'refresh-1', 'expires_at': 1500})
    return sessions, provider, cookie, now


def test_refused_refresh_forgets_session_and_stops_calling_gotrue(setup):
    sessions, provider, cookie, now = setup
    provider.refused = True
    now[0] = 1490.0
    for _ in range(5):
        with pytest.raises(DomainError) as error:
            sessions.require(cookie)
        assert error.value.status == 401
    assert provider.refreshes == 1
    with sessions.store.transaction() as db:
        assert db.execute('SELECT COUNT(*) FROM auth_sessions').fetchone()[0] == 0


def test_rotation_is_stored_even_when_owner_check_fails(setup):
    sessions, provider, cookie, now = setup
    now[0] = 1490.0
    provider.owner_down = True
    with pytest.raises(DomainError) as error:
        sessions.require(cookie)
    assert error.value.code == 'AUTH_UNAVAILABLE'
    provider.owner_down = False
    user = sessions.require(cookie)
    assert user['id'] == 'owner-a'
    assert user['tokens']['refresh_token'] == provider.live == 'refresh-1-next'
    assert provider.refreshes == 1


def test_transient_refresh_failure_keeps_session(setup):
    sessions, provider, cookie, now = setup
    now[0] = 1490.0
    original = provider.refresh
    provider.refresh = lambda _token: (_ for _ in ()).throw(DomainError('AUTH_UNAVAILABLE', 503))
    with pytest.raises(DomainError):
        sessions.require(cookie)
    provider.refresh = original
    assert sessions.require(cookie)['tokens']['refresh_token'] == 'refresh-1-next'


def test_client_refresh_returns_rotation_without_owner_lookup():
    client = AuthClient('synthetic-public-key', clock=lambda: 100)
    rotated = client.rotated({'access_token': 'a', 'refresh_token': 'r', 'expires_in': 60})
    assert rotated == {'access_token': 'a', 'refresh_token': 'r', 'expires_at': 160}
    with pytest.raises(DomainError):
        client.rotated({'access_token': 'a'})
