"""CDC « Créer un univers par chat », lot 1 (UC-4) : co-créateurs invités et jetons limités à un univers.

Par rôle (CDC §13) : écriture refusée hors des univers du membre ; co-créateur invité autorisé, mais jamais sur les
réglages de l'univers ; rôle courant revérifié au hub (un co-créateur retiré n'écrit plus) ; un jeton de la passerelle
Claude (claim `universe`) n'atteint aucun autre univers."""
import pytest
from rpg_kit.identity import InvalidIdentity

from rpg_codex.domain.schemas import EntityPatch, UniverseCreate, UniversePatch
from tests.test_access import Membership, actors, engine, failure, setup, visible  # noqa: F401 (fixtures)
from tests.test_mcp import call
from tests.test_rest import http  # noqa: F401 (fixture)

CO = "user/cora"


def co_creator(actors, membership, universes=("universe/coast",), **extra):
    membership.co_creators = frozenset((CO, u) for u in universes)
    return actors(CO, campaigns={}, universes={u: "co_creator" for u in universes}, **extra)


def test_invited_co_creator_writes_like_the_creator_but_never_on_universe_settings(setup, actors):
    access, membership, owner = setup
    cora = co_creator(actors, membership)
    created = access.create_entity(cora, visible("guild", universe="coast", type="faction"))
    assert created["id"] == "faction/guild"
    access.update_entity(cora, "universe/coast", "faction/guild", EntityPatch(expected_revision=1, tags=["thieves"]))
    access.update_universe(cora, "universe/coast", UniversePatch(expected_revision=1, description={"en": "Rewritten", "fr": None}))
    assert access.get_universe(owner, "universe/coast", lang="en")["description"]["text"] == "Rewritten"
    assert access.get_provenance(owner, "universe/coast", "faction/guild")["provenance"]["created"]["by"] == CO
    context = access.studio_context(cora, "universe/coast")
    assert context["can_edit"] is True and context["owner"] is False and context["co_creator"] is True
    assert (CO, "universe/coast") in membership.calls  # rôle courant demandé au hub
    # Réglages réservés au créateur : droits MJ, campagnes, services.
    with failure("not_found"):
        access.grant_gm(cora, "universe/coast", "user/other", can_edit=True)
    with failure("not_found"):
        access.link_campaign(cora, "universe/coast", "campaign/z")
    # Un autre univers du même créateur reste invisible.
    with failure("not_found"):
        access.get_universe(cora, "universe/island")
    with failure("not_found"):
        access.create_entity(cora, visible("spy", universe="island"))


def test_a_removed_co_creator_or_a_member_without_invitation_cannot_read_nor_write(setup, actors):
    access, membership, owner = setup
    cora = co_creator(actors, membership)
    membership.co_creators = frozenset()  # retiré par le créateur : le claim encore valable ne suffit plus
    for attempt in (lambda: access.get_universe(cora, "universe/coast"),
                    lambda: access.create_entity(cora, visible("guild", universe="coast"))):
        with failure("not_found"):
            attempt()
    stranger = actors("user/eve", campaigns={})
    with failure("not_found"):
        access.create_entity(stranger, visible("guild", universe="coast"))
    with failure("not_found"):
        access.update_universe(stranger, "universe/coast", UniversePatch(expected_revision=1, name={"en": "Mine"}))
    assert access.my_universes(stranger)["items"] == []
    membership.co_creators = frozenset({(CO, "universe/coast")})
    membership.unavailable = True
    with failure("service_unavailable"):
        access.get_universe(cora, "universe/coast")


def test_universe_scoped_token_reaches_only_its_universe(setup, actors):
    access, membership, owner = setup
    scoped = actors("user/owner", campaigns={}, universe="universe/coast")
    access.create_entity(scoped, visible("tower", universe="coast"))
    for attempt in (lambda: access.get_universe(scoped, "universe/island"),
                    lambda: access.create_entity(scoped, visible("tower", universe="island")),
                    lambda: access.grant_gm(scoped, "universe/island", "user/other")):
        with failure("not_found"):
            attempt()
    with failure("forbidden"):
        access.create_universe(scoped, UniverseCreate(id="universe/elsewhere", owner_sub=owner.sub,
                                                      edition_id="dnd5e-srd-5.2.1", name={"en": "Elsewhere"}))
    fresh = actors("user/owner", campaigns={}, universe="universe/fresh")
    assert access.create_universe(fresh, UniverseCreate(id="universe/fresh", owner_sub=owner.sub, edition_id="dnd5e-srd-5.2.1",
                                                        name={"en": "Fresh"}))["owner_sub"] == owner.sub
    assert [u["id"] for u in access.my_universes(fresh)["items"]] == ["universe/fresh"]
    # Sans campagne, même pour le créateur : jamais la version d'une campagne liée à l'univers.
    for attempt in (lambda: access.get_universe(scoped, "universe/coast", campaign_ref="campaign/a"),
                    lambda: access.create_entity(scoped, visible("quay", universe="coast"), campaign_ref="campaign/a")):
        with failure("not_found"):
            attempt()


def test_my_universes_lists_creator_and_co_creator_roles(setup, actors):
    access, membership, owner = setup
    assert [(u["id"], u["role"]) for u in access.my_universes(owner)["items"]] == [
        ("universe/coast", "creator"), ("universe/island", "creator")]
    cora = co_creator(actors, membership, ("universe/island",))
    assert [(u["id"], u["role"], u["revision"]) for u in access.my_universes(cora, lang="fr")["items"]] == [
        ("universe/island", "co_creator", 1)]


@pytest.mark.parametrize("extra", [{"universes": {"universe/coast": "owner"}}, {"universes": ["universe/coast"]},
                                   {"universes": {"campaign/a": "co_creator"}}, {"universe": "campaign/a"},
                                   {"universe": 3}])
def test_malformed_co_creation_claims_invalidate_the_token(actors, extra):
    with pytest.raises(InvalidIdentity):
        actors(CO, campaigns={}, **extra)


def test_service_tokens_never_carry_co_creation_claims(actors):
    with pytest.raises(InvalidIdentity):
        actors("service/gm-agents", universe="universe/coast")


def test_mcp_list_my_universes_and_scoped_writes(http):
    client, token, access, membership, owner = http
    membership.co_creators = frozenset({(CO, "universe/coast")})
    client.headers["Authorization"] = "Bearer " + token(CO, campaigns={}, scopes=["codex:read", "codex:write"],
                                                        universes={"universe/coast": "co_creator"}, universe="universe/coast")
    listed = call(client, "list_my_universes", {"lang": "fr"})
    assert not listed.get("isError") and [u["id"] for u in listed["structuredContent"]["items"]] == ["universe/coast"]
    entity = visible("guild", universe="coast", type="faction").model_dump()
    assert not call(client, "create_entity", {"universe_id": "universe/coast", "entity": entity,
                                              "conversation_id": "conv-1"}).get("isError")
    refused = call(client, "create_entity", {"universe_id": "universe/island",
                                             "entity": visible("guild", universe="island", type="faction").model_dump()})
    assert refused["isError"] and refused["structuredContent"]["error"]["code"] == "not_found"


def test_hub_co_creator_adapter_reads_the_current_role_and_fails_closed(setup, actors):
    import httpx
    from rpg_codex.core.membership import HubMembership
    seen = []

    def response(request):
        seen.append(request)
        return httpx.Response(200, json={"subject": CO, "universe_id": "universe/coast", "active": True, "role": "co_creator"})
    checker = HubMembership("https://hub.test", lambda: "server-token", transport=httpx.MockTransport(response))
    assert checker.co_creator(CO, "universe/coast")["active"] is True
    assert seen[0].url.path == "/api/v1/identity/universe-check"
    assert dict(seen[0].url.params) == {"subject": CO, "universe_id": "universe/coast"}
    assert seen[0].headers["Authorization"] == "Bearer server-token"
    access, _, owner = setup
    cora = actors(CO, campaigns={}, universes={"universe/coast": "co_creator"})
    for result in (httpx.Response(500, text="SECRET"), httpx.Response(200, text="x"*5000),
                   httpx.Response(200, json={"subject": "user/other", "universe_id": "universe/coast", "active": True,
                                             "role": "co_creator"}),
                   httpx.Response(200, json={"subject": CO, "universe_id": "universe/island", "active": True,
                                             "role": "co_creator"})):
        access.membership = HubMembership("https://hub.test", lambda: "t", transport=httpx.MockTransport(lambda r: result))
        with failure("service_unavailable"):
            access.get_universe(cora, "universe/coast")


def test_a_universe_scoped_token_checks_the_current_role_even_without_the_claim(setup, actors):
    """Jeton de la passerelle émis AVANT l'invitation : sans claim `universes`, le rôle courant du hub suffit."""
    access, membership, owner = setup
    early = actors(CO, campaigns={}, universe="universe/coast")
    with failure("not_found"):
        access.create_entity(early, visible("guild", universe="coast", type="faction"))
    membership.co_creators = frozenset({(CO, "universe/coast")})  # invitation acceptée entre-temps
    assert access.create_entity(early, visible("guild", universe="coast", type="faction"))["id"] == "faction/guild"
    assert [u["role"] for u in access.my_universes(early)["items"]] == ["co_creator"]


def test_review_fixes_scoped_settings_archives_and_resilient_lists(setup, actors):
    from rpg_codex.domain.archive import ArchiveService
    access, membership, owner = setup
    # Un jeton de la passerelle n'atteint jamais les réglages, même sur l'univers qu'il vise.
    scoped = actors("user/owner", campaigns={}, universe="universe/coast")
    with failure("not_found"):
        access.grant_gm(scoped, "universe/coast", "user/other")
    # Un co-créateur exporte l'univers depuis le Studio, comme le créateur.
    cora = co_creator(actors, membership)
    assert ArchiveService(access).export(cora, "universe/coast")
    # Hub injoignable : l'univers co-créé est omis, ceux du membre restent listés.
    both = actors("user/owner", campaigns={}, universes={"universe/other": "co_creator"})
    membership.unavailable = True
    access.membership.check = lambda subject, campaign_ref=None: {"subject": subject, "campaign_ref": campaign_ref or "",
                                                                  "active": True, "role": None}
    assert [u["id"] for u in access.list_universes(cora)["items"]] == []
    assert [u["id"] for u in access.my_universes(both)["items"]] == ["universe/coast", "universe/island"]
