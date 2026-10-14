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
from rpg_codex.core.identity import InvalidIdentity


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

