"""Build a deterministic, synthetic Markdown example using the business API."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4
from io import BytesIO
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from sqlmodel import select

from rpg_codex.config import Settings
from rpg_codex.core.auth import IdentityVerifier
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import make_engine, migrate
from rpg_codex.domain.models import ArchiveExtension
from rpg_codex.domain.archive import MODELS
from rpg_codex.domain.repository import Repository
from rpg_codex.domain.schemas import EntityCreate, EntityPatch, RelationCreate, UniverseCreate


class ExampleMembership:
    def check(self, subject, campaign_ref=None):
        return {"subject": subject, "campaign_ref": campaign_ref or "", "active": subject == "user/julien",
                "role": "gm" if campaign_ref == "campaign/lantern-coast" else None}


def main():
    destination = Path(__file__).resolve().parents[1] / "examples" / "lantern-coast"
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
        public.update(kid="example-key", use="sig", alg="RS256")
        jwks = root / "jwks.json"
        jwks.write_text(json.dumps({"keys": [public]}))
        now = int(time.time())
        claims = dict(iss="urn:rpg:dev:local", aud="rpg-codex", sub="user/julien", iat=now, nbf=now, exp=now+900,
            jti=str(uuid4()), token_use="user", roles=["user"], campaigns={"campaign/lantern-coast": "gm"},
            scope=["codex:read", "codex:write", "codex:reveal"])
        actor = IdentityVerifier(Settings(development=True, issuer="urn:rpg:dev:local", jwks_file=jwks)).actor(
            jwt.encode(claims, key, algorithm="RS256", headers={"kid": "example-key", "typ": "at+jwt"}))
        engine = make_engine(Settings(development=True, database_url="sqlite://"))
        migrate(engine)
        access = AccessService(Repository(engine), ExampleMembership())
        universe = "universe/lantern-coast"
        access.create_universe(actor, UniverseCreate(id=universe, owner_sub=actor.sub, edition_id="dnd5e-srd-5.2.1",
            name={"en": "Lantern Coast", "fr": "Côte des lanternes"}, description={"fr": "Univers synthétique pour le Studio.\n"}))
        access.link_campaign(actor, universe, "campaign/lantern-coast")

        def entity(type, slug, en, fr, data=None, body=None, public=False):
            access.create_entity(actor, EntityCreate(id=type+"/"+slug, universe_id=universe, type=type,
                name={"en": en, "fr": fr}, data=data or {}, body=body,
                visibility="players" if public else "gm", field_visibility={"name": "players", "body": "players"} if public else {}))

        entity("location", "coast", "The coast", "La côte", body={"en": "Fishing boats follow the lanterns.\n\n", "fr": "Les pêcheurs suivent les lanternes.\n"}, public=True)
        entity("location", "harbor", "Quiet harbor", "Port tranquille", public=True)
        entity("location", "lighthouse", "Old lighthouse", "Vieux phare", body={"fr": "SECRET MJ : la lumière a été cachée sous la cave.\n"})
        entity("faction", "keepers", "Lantern keepers", "Gardiens des lanternes", {"purpose": {"fr": "Maintenir les feux du littoral."}})
        entity("npc", "mara", "Mara", "Mara", {"role": {"en": "Harbor guide", "fr": "Guide du port"}})
        entity("item", "copper-key", "Copper key", "Clé de cuivre", {"category": "key", "weight_kg": 0.1, "properties": {"fr": "Ouvre la porte du phare."}})
        entity("ability", "lantern-sight", "Lantern sight", "Vision de la lanterne", {"kind": "blessing",
            "effect": {"en": "The bearer sees through fog and darkness near a lit lantern.", "fr": "Le porteur voit à travers brume et obscurité près d'une lanterne allumée."},
            "cost": {"fr": "Une prière aux gardiens"}, "usage": {"max_uses": 2, "recharge": "long_rest"},
            "prerequisites": [{"fr": "Initié des gardiens des lanternes"}]})
        entity("scenario", "missing-light", "The missing light", "La lumière disparue", {"premise": {"fr": "Le phare ne s'allume plus."}, "objectives": [{"fr": "Retrouver la lanterne."}]})
        entity("act", "arrival", "Arrival", "Arrivée", {"scenario_id": "scenario/missing-light", "position": 0, "objective": {"fr": "Comprendre la disparition."}})
        entity("scene", "harbor", "Ask at the harbor", "Enquête au port", {"act_id": "act/arrival", "position": 0, "location_id": "location/harbor", "npc_ids": ["npc/mara"]})
        entity("scene", "lighthouse", "Reach the lighthouse", "Atteindre le phare", {"act_id": "act/arrival", "position": 1, "location_id": "location/lighthouse", "issues": [{"id": "return", "text": {"fr": "Revenir consulter Mara."}, "next_scene_id": "scene/harbor"}]})
        entity("clue", "burn-mark", "A burn mark", "Une trace de brûlure", {"scene_id": "scene/harbor", "position": 0, "text": {"fr": "La corde porte une trace de suie."}, "discovery": {"fr": "Observer l'amarre."}, "target_entity_ids": ["location/lighthouse"]})
        access.update_entity(actor, universe, "scene/harbor", EntityPatch(expected_revision=1, data={"act_id": "act/arrival", "position": 0,
            "location_id": "location/harbor", "npc_ids": ["npc/mara"], "issues": [{"id": "follow", "text": {"fr": "Suivre la piste du phare."}, "next_scene_id": "scene/lighthouse"}]}))
        for slug, source, target, kind in (("coast-harbor", "location/coast", "location/harbor", "contains"),
                                         ("coast-lighthouse", "location/coast", "location/lighthouse", "contains"),
                                         ("mara-keepers", "npc/mara", "faction/keepers", "member_of")):
            access.create_relation(actor, RelationCreate(id="relation/"+slug, universe_id=universe, source_id=source, target_id=target, kind=kind))
        access.set_embedding_consent(actor, universe, False)
        fixed = datetime(2026, 10, 15, tzinfo=timezone.utc)
        with access.repository.transaction() as session:
            for kind, model in MODELS.items():
                for row in session.exec(select(model)):
                    for field in ("created_at", "updated_at", "revealed_at"):
                        if hasattr(row, field):
                            setattr(row, field, fixed)
                    session.add(row)
            session.add(ArchiveExtension(universe_id=universe, resource_key="universe.md", payload={"obsidian": {"cssclasses": ["codex-demo"]}}))
        payload = access.export_archive(actor, universe)
        destination.mkdir(parents=True, exist_ok=True)
        with ZipFile(BytesIO(payload)) as archive:
            for name in archive.namelist():
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(name))
        engine.dispose()
    print("Example Markdown generated: examples/lantern-coast (12 entities)")


if __name__ == "__main__":
    main()
