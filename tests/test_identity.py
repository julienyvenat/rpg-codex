import json
import time
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import jwt
import pytest

from rpg_codex.config import Settings
from rpg_codex.core.auth import IdentityVerifier, read_principal
from rpg_kit.identity import InvalidIdentity


@pytest.fixture
def signer(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="test-key", use="sig", alg="RS256")
    jwks_file = tmp_path / "jwks.json"
    jwks_file.write_text(json.dumps({"keys": [jwk]}))
    verifier = IdentityVerifier(Settings(development=True, issuer="urn:rpg:dev:local", jwks_file=jwks_file))

    def token(**changes):
        now = int(time.time())
        claims = dict(iss="urn:rpg:dev:local", aud="rpg-codex", sub="user/julien", iat=now,
                      nbf=now, exp=now + 60, jti=str(uuid4()), token_use="user", roles=["user"],
                      campaigns={"campaign/demo": "gm"}, scope=["codex:read"])
        claims.update(changes)
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test-key", "typ": "at+jwt"})
    return verifier, token


def test_jwt_verifies_codex_identity_and_rejects_wrong_claims(signer):
    verifier, token = signer
    assert verifier.verify(token())["sub"] == "user/julien"
    for changes in ({"aud": "rpg-rules"}, {"iss": "https://attacker.invalid"},
                    {"exp": int(time.time()) - 10}, {"scope": ["rules:read"]},
                    {"roles": ["service"]}, {"campaigns": {"campaign/demo": "admin"}}):
        with pytest.raises(InvalidIdentity):
            verifier.verify(token(**changes))
    with pytest.raises(InvalidIdentity):
        verifier.verify("invalid-token")
    with pytest.raises(ValueError):
        Settings(issuer="urn:rpg:dev:local")


def test_authenticated_dependency_requires_bearer_and_scope(signer):
    verifier, token = signer
    app = FastAPI()
    app.state.identity = verifier

    @app.get("/probe")
    def probe(principal=Depends(read_principal)):
        return {"sub": principal["sub"]}

    with TestClient(app) as client:
        absent = client.get("/probe")
        assert absent.status_code == 401 and absent.headers["WWW-Authenticate"] == "Bearer"
        assert client.get("/probe", headers={"Authorization": "Bearer invalid"}).status_code == 401
        assert client.get("/probe", headers={"Authorization": "Bearer " + token(scope=[])}).status_code == 403
        authorized = client.get("/probe", headers={"Authorization": "Bearer " + token()})
        assert authorized.status_code == 200 and authorized.json() == {"sub": "user/julien"}


def test_verifier_uses_rpg_kit_cache_contract(tmp_path):
    """Shared rpg-kit cache: refresh only for an unknown kid, strict 300 s TTL even if the source is down."""
    import httpx
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="test-key", use="sig", alg="RS256")
    calls, up, clock = [], [True], [1000.0]

    def jwks(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"keys": [jwk]}) if up[0] else httpx.Response(503)

    verifier = IdentityVerifier(Settings(issuer="https://hub.test", jwks_url="https://hub.test/.well-known/jwks.json"),
                                transport=httpx.MockTransport(jwks), clock=lambda: clock[0])

    def token(kid="test-key", **changes):
        now = int(time.time())
        claims = dict(iss="https://hub.test", aud="rpg-codex", sub="user/julien", iat=now, nbf=now, exp=now + 60,
                      jti=str(uuid4()), token_use="user", roles=["user"], campaigns={}, scope=["codex:read"])
        claims.update(changes)
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid, "typ": "at+jwt"})

    assert verifier.verify(token())["sub"] == "user/julien" and len(calls) == 1
    clock[0] += 31
    for bad in (token(exp=int(time.time()) - 1), token(aud="rpg-rules"), token()[:-4] + "AAAA"):
        with pytest.raises(InvalidIdentity):
            verifier.verify(bad)
    assert len(calls) == 1  # expired, wrong audience or bad signature never trigger a download
    with pytest.raises(InvalidIdentity):
        verifier.verify(token(kid="unknown-key"))
    assert len(calls) == 2  # unknown kid: one bounded refresh
    up[0] = False
    clock[0] += 300
    with pytest.raises(InvalidIdentity):
        verifier.verify(token())  # keys expired and source down: refused, no stale cache
    with pytest.raises(ValueError):
        IdentityVerifier(Settings(jwks_url="http://hub.test/.well-known/jwks.json"))


def test_private_token_files_are_read_strictly(tmp_path):
    """stdio RPG_TOKEN_FILE and hub credential go through rpg_kit.secrets (O_NONBLOCK, owner, mode)."""
    import os
    import httpx
    from rpg_kit.secrets import read_token_file
    from rpg_codex.core.membership import HubMembership
    from rpg_codex.domain.repository import DomainError
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    good = private / "token"
    good.write_text("server-token\n")
    good.chmod(0o600)
    assert read_token_file(good) == "server-token"
    public = private / "public"
    public.write_text("server-token")
    public.chmod(0o644)
    fifo = private / "fifo"
    os.mkfifo(fifo, 0o600)
    link = private / "link"
    link.symlink_to(good)
    seen = []

    def hub(request):
        seen.append(request)
        return httpx.Response(200, json={"subject": "user/a", "campaign_ref": "", "active": True, "role": None})
    for path in (public, fifo, link, private / "absent"):
        checker = HubMembership("https://hub.test", lambda: read_token_file(path), transport=httpx.MockTransport(hub))
        with pytest.raises(DomainError) as error:
            checker.check("user/a")  # a FIFO must not block
        assert error.value.code == "service_unavailable"
    assert seen == []
    checker = HubMembership("https://hub.test", lambda: read_token_file(good), transport=httpx.MockTransport(hub))
    assert checker.check("user/a") == {"subject": "user/a", "campaign_ref": "", "active": True, "role": None}
    forbidden = HubMembership("https://hub.test", lambda: read_token_file(good),
                              transport=httpx.MockTransport(lambda request: httpx.Response(403)))
    with pytest.raises(DomainError) as error:
        forbidden.check("user/a", "campaign/a")
    assert error.value.code == "service_unavailable"  # hub 403 not exposed differently to clients
