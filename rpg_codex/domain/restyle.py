"""Changement de style : choix des images à regénérer (CDC « Direction artistique par univers », lot 4 : DAU-13 à DAU-15).

Après un changement de fiche, le Studio montre les images de l'univers de base : portrait de chaque PNJ et type de
créature (le confirmé, sinon le dernier candidat), image de chaque lieu, images des scènes préparées (dont les cartes de
rencontre) et cartes générées. Chacune porte la révision de la fiche avec laquelle rpg-media l'a faite (DAU-8, lue en une
fois auprès de media) : « style précédent » quand ce n'est plus la révision courante, « précision modifiée » quand la
précision de son élément (lot 3) a changé depuis.

Le créateur coche les images à regénérer, ou lance « Tout regénérer » : toutes les images au style précédent ou à la
précision modifiée, sauf celles corrigées à la main (DAU-15, même principe que PS-6) et celles déjà en cours. Une image
corrigée à la main ne repart que cochée. Les relances passent par les files existantes avec la raison `restyle`, que
rpg-gm-agents soumet à rpg-media en priorité « background » (hors partie, §7) ; une carte repart en job `universe-maps`
du codex, et sa nouvelle image remplace l'ancienne à la lecture suivante de la liste (murs, lieux placés et lumières
gardés).

Hors liste : la planche de référence (refaite à chaque changement important, DAU-11), la couverture et les images de
référence (posées par le créateur), les portraits des prêts-à-jouer et des joueurs (proposés aux joueurs au lot 5).
Une version de campagne n'a pas d'images propres : ses demandes sont refusées (`forbidden`).
"""
from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field, StringConstraints
from sqlmodel import select

from rpg_codex.core.observability import LOGGER
from .maps import MAP_STYLES, normalize_image
from .models import ArtDirection, Entity, NpcIdentity, PreparedElement, StylePrecision, UniverseMap, UniverseTask, UniverseVersion, utc_now
from .preparation import enqueue, iso
from .repository import DomainError, current_version_in_session
from .schemas import SLUG, StrictModel
from .tasks import request_task, state_of

KINDS = ("npc_portrait", "location_image", "scene_image", "map")
ITEM_ID = rf"(npc_portrait|location_image|scene_image|map):[a-z0-9]+/{SLUG}"
ASSET_REF = re.compile(r"^media:asset/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# Ordre de grandeur d'une image sur le PC de calcul, pour l'estimation avant « Tout regénérer » (DAU-14).
SECONDS_PER_IMAGE = 60
REASON = "restyle"


class Regenerate(StrictModel):
    """Images cochées (`ids`), et avec `all_previous` toutes celles au style précédent hors corrections à la main."""
    ids: list[Annotated[str, StringConstraints(pattern=rf"^{ITEM_ID}$", max_length=260)]] = Field(
        default_factory=list, max_length=500)
    all_previous: bool = False


def asset_of(value):
    return value if isinstance(value, str) and ASSET_REF.match(value) else None


class RestyleMixin:
    """Méthodes de l'AccessService pour le changement de style."""
    if TYPE_CHECKING:  # fournis par l'AccessService
        repository: Any
        media: Any
        _actor: Any
        _full: Any
        _map_state: Any

    def _restyle_context(self, session, actor, universe_id, campaign_ref, operation):
        self._full(session, actor, universe_id, campaign_ref, operation)
        if campaign_ref is not None or session.get(UniverseVersion, universe_id) is not None:
            raise DomainError("forbidden")  # les images appartiennent à l'univers de base
        if current_version_in_session(session) < 37:
            raise DomainError("schema_not_initialized")

    def _restyle_items(self, session, universe_id):
        """Images de l'univers, sans leur révision (lue ensuite auprès de media, hors transaction)."""
        entities = {entity.id: entity for entity in session.exec(select(Entity).where(Entity.universe_id == universe_id))}
        tasks = {(row.kind, row.target_id): row for row in session.exec(select(UniverseTask).where(
            UniverseTask.universe_id == universe_id, UniverseTask.kind.in_(("npc_portrait", "location_image"))))}
        items = []

        def add(kind, target_id, name, asset, image, *, subject=None, corrected=False, state=None, detail=None):
            items.append({"id": f"{kind}:{target_id}", "kind": kind, "target_id": target_id, "name": name,
                          "detail": detail, "asset_ref": asset, "image": image, "subject_id": subject,
                          "corrected": corrected, "state": state})

        def task_state(kind, target_id):
            state = state_of(tasks.get((kind, target_id)))
            return state if state in ("queued", "in_progress", "error") else None

        for row in session.exec(select(NpcIdentity).where(NpcIdentity.universe_id == universe_id).order_by(NpcIdentity.owner_id)):
            portrait = row.portrait or {}
            confirmed = portrait.get("confirmed")
            chosen = confirmed or ((portrait.get("candidates") or [None])[-1])
            asset = asset_of((chosen or {}).get("asset_ref"))
            if asset is None:
                continue
            entity = entities.get(row.owner_id)
            if row.owner_id.startswith("npc/") and entity is None:
                continue  # PNJ supprimé
            kind, name = row.owner_id.split("/", 1)
            item = "confirmed" if confirmed else chosen.get("id")
            # Portrait importé par le créateur (candidat sans prompt) : corrigé à la main. Des candidats à côté du portrait
            # confirmé attendent le choix du créateur (écran Identités) : « Tout regénérer » ne les refait pas.
            state = task_state("npc_portrait", row.owner_id) or ("to_confirm" if confirmed and portrait.get("candidates")
                                                                  else None)
            add("npc_portrait", row.owner_id, entity.name if entity else {"en": name, "fr": None}, asset,
                f"identities/{kind}/{name}/media/portrait/{item}", subject=row.owner_id if entity else None,
                corrected=bool(confirmed) and not confirmed.get("prompt"), state=state)
        for (kind, target_id), row in sorted(tasks.items()):
            if kind != "location_image" or target_id not in entities:
                continue
            assets = (row.result or {}).get("assets") if isinstance(row.result, dict) else None
            asset = asset_of(assets[0]) if isinstance(assets, list) and assets else None
            if asset is not None:
                add(kind, target_id, entities[target_id].name, asset,
                    f"art-direction/images/location_image/{target_id}/file", subject=target_id,
                    state=task_state(kind, target_id))
        for row in session.exec(select(PreparedElement).where(
                PreparedElement.universe_id == universe_id, PreparedElement.kind == "image",
                PreparedElement.improvised_session.is_(None)).order_by(PreparedElement.owner_id, PreparedElement.position)):
            assets = (row.media or {}).get("assets") or []
            asset = asset_of(assets[0]) if isinstance(assets, list) and assets else None
            scene = entities.get(row.owner_id)
            if asset is None or scene is None:
                continue
            add("scene_image", row.id, scene.name, asset, f"prepared/{row.id.split('/', 1)[1]}/media/0",
                subject=row.owner_id, corrected=row.corrected, detail=row.key,
                state={"in_progress": "in_progress", "error": "error"}.get(row.status))
        for card in session.exec(select(UniverseMap).where(UniverseMap.universe_id == universe_id,
                                                          UniverseMap.source == "generated").order_by(UniverseMap.id)):
            origin = card.origin or {}
            asset = asset_of(origin.get("asset_ref"))
            if asset is None:
                continue
            # Murs, portes ou lumières posés sur l'image : corrigée à la main, la nouvelle image ne leur correspondrait plus.
            add("map", card.id, card.name, asset, f"maps/{card.id.split('/', 1)[1]}/image",
                corrected=bool(card.walls or card.lights),
                state="queued" if origin.get("restyle") else "error" if origin.get("restyle_error") else None)
        return items

    def _restyle_view(self, session, universe_id, items, revisions):
        """Repères « style précédent » et « précision modifiée » ; révision inconnue (media injoignable) : aucun."""
        row = session.get(ArtDirection, universe_id)
        current = row.revision if row is not None and row.status is not None else None
        precisions = {value.element_id: value.revision for value in session.exec(
            select(StylePrecision).where(StylePrecision.universe_id == universe_id))}
        views = []
        for item in items:
            used = revisions.get(item["asset_ref"]) if revisions is not None else None
            known = revisions is not None and item["asset_ref"] in revisions
            revision = used.get("revision") if isinstance(used, dict) else None
            precision = used.get("precision_revision") if isinstance(used, dict) else None
            previous = (current is not None and revision != current) if known else None
            changed = (item["subject_id"] is not None and precision != precisions.get(item["subject_id"])) if known else None
            view = {key: value for key, value in item.items() if key not in ("asset_ref", "subject_id")}
            views.append({**view, "revision": revision, "previous_style": previous, "precision_changed": changed,
                          "selected_by_all": bool(previous or changed) and not item["corrected"] and item["state"] is None})
        return current, views

    def _restyle_revisions(self, universe_id, items, reader):
        refs = sorted({item["asset_ref"] for item in items})
        if not refs or reader is None:
            return {} if not refs else None
        try:
            return reader(universe_id, refs)
        except Exception as error:  # §7 Repli : sans révisions, rien n'est marqué ni relancé par « Tout regénérer »
            LOGGER.warning("Art direction revisions unavailable", extra={"event": "restyle_revisions_unavailable",
                                                                         "error_type": type(error).__name__})
            return None

    def art_direction_images(self, actor, universe_id, *, revisions=None, campaign_ref=None):
        """Images de l'univers et leurs repères (DAU-13), nombre et temps estimé de « Tout regénérer » (DAU-14).
        `revisions(universe_id, asset_refs)` : révisions de fiche par asset, lues auprès de rpg-media."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            self._restyle_context(session, actor, universe_id, campaign_ref, "read")
        self._finish_map_restyles(universe_id)
        with self.repository.transaction() as session:
            items = self._restyle_items(session, universe_id)
        used = self._restyle_revisions(universe_id, items, revisions)
        with self.repository.transaction() as session:
            current, views = self._restyle_view(session, universe_id, items, used)
        count = sum(view["selected_by_all"] for view in views)
        return {"universe_id": universe_id, "revision": current, "revisions_known": used is not None, "items": views,
                "all_previous": {"count": count, "estimated_seconds": count * SECONDS_PER_IMAGE,
                                 "seconds_per_image": SECONDS_PER_IMAGE}}

    def regenerate_art_direction_images(self, actor, universe_id, value: Regenerate, *, revisions=None, campaign_ref=None):
        """Relance les images cochées et, avec `all_previous`, celles au style précédent (DAU-13 à DAU-15)."""
        self._actor(actor, "write")
        value = Regenerate.model_validate(value.model_dump())
        with self.repository.transaction() as session:
            self._restyle_context(session, actor, universe_id, campaign_ref, "write")
            items = self._restyle_items(session, universe_id)
        views = {}
        if value.all_previous:
            used = self._restyle_revisions(universe_id, items, revisions)
            with self.repository.transaction() as session:
                views = {view["id"]: view for view in self._restyle_view(session, universe_id, items, used)[1]}
        by_id = {item["id"]: item for item in items}
        wanted = list(dict.fromkeys([*value.ids, *(ident for ident, view in views.items() if view["selected_by_all"])]))
        launched, skipped, maps = [], [], []
        with self.repository.transaction() as session:
            self._restyle_context(session, actor, universe_id, campaign_ref, "write")
            for ident in wanted:
                item = by_id.get(ident)
                if item is None:
                    skipped.append({"id": ident, "reason": "not_found"})
                elif item["state"] in ("queued", "in_progress"):
                    skipped.append({"id": ident, "reason": "pending"})
                elif item["kind"] == "map":
                    maps.append(item)
                    continue
                elif item["kind"] == "scene_image":
                    row = session.get(PreparedElement, (item["target_id"], universe_id))
                    # Comme « Regénérer » de l'élément (PS-6) : la case cochée est le choix explicite du créateur.
                    row.corrected, row.status, row.error_code, row.source_hash = False, "in_progress", None, None
                    row.author_sub = actor.sub
                    row.revision += 1
                    row.updated_at = utc_now()
                    session.add(row)
                    enqueue(session, universe_id, row.owner_id, REASON)
                    launched.append(ident)
                else:
                    request_task(session, universe_id, item["kind"], item["target_id"], REASON)
                    launched.append(ident)
        for item in maps:
            reason = self._submit_map_restyle(actor, universe_id, item["target_id"])
            (skipped.append({"id": item["id"], "reason": reason}) if reason else launched.append(item["id"]))
        return {"universe_id": universe_id, "launched": launched, "skipped": skipped}

    def art_direction_image_asset(self, actor, universe_id, kind, target_id, *, campaign_ref=None):
        """Référence media d'une image de lieu de la liste (vue MJ) ; les autres ont déjà leur route de fichier."""
        self._actor(actor, "read")
        with self.repository.transaction() as session:
            self._restyle_context(session, actor, universe_id, campaign_ref, "read")
            for item in self._restyle_items(session, universe_id):
                if item["kind"] == kind and item["target_id"] == target_id:
                    return item["asset_ref"]
        raise DomainError("not_found")

    # ---- cartes : job universe-maps du codex, image remplacée quand il est fini ----
    def _submit_map_restyle(self, actor, universe_id, map_id):
        if actor.token_use != "user":
            return "forbidden"  # le job et l'image appartiennent au membre, côté rpg-media
        with self.repository.transaction() as session:
            card = session.get(UniverseMap, {"id": map_id, "universe_id": universe_id})
            origin = dict(card.origin or {}) if card is not None else {}
            if card is None or not origin.get("prompt"):
                return "not_found"
            if origin.get("restyle"):
                return "pending"
            level, width, height = card.level, card.width, card.height
        try:
            job_ref = self.media.submit_map(actor.sub, universe_id, origin["prompt"], width=width, height=height,
                                            style_id=MAP_STYLES[level])
        except DomainError as error:
            return error.code
        with self.repository.transaction() as session:
            card = session.get(UniverseMap, {"id": map_id, "universe_id": universe_id})
            if card is None:
                return "not_found"
            origin = {key: value for key, value in (card.origin or {}).items() if key != "restyle_error"}
            card.origin = {**origin, "restyle": {"job_ref": job_ref, "owner_sub": actor.sub, "requested_at": iso(utc_now())}}
            session.add(card)
        return None

    def _finish_map_restyles(self, universe_id):
        """Nouvelle image des cartes relancées dont le job est fini ; un job en échec laisse l'ancienne (`restyle_error`)."""
        with self.repository.transaction() as session:
            pending = [(card.id, card.origin["restyle"]) for card in session.exec(select(UniverseMap).where(
                UniverseMap.universe_id == universe_id, UniverseMap.source == "generated")) if (card.origin or {}).get("restyle")]
        for map_id, restyle in pending:
            try:
                result = self.media.map_result(restyle["owner_sub"], universe_id, restyle["job_ref"])
            except DomainError:
                continue  # media injoignable : on réessaiera à la lecture suivante
            if result is None:
                continue
            image = None
            if result.get("status") == "done":
                try:
                    image = normalize_image(result["content"], "generated")
                except DomainError:
                    result = {"status": "failed"}
            with self.repository.transaction() as session:
                card = session.get(UniverseMap, {"id": map_id, "universe_id": universe_id})
                if card is None or (card.origin or {}).get("restyle") != restyle:
                    continue
                origin = {key: value for key, value in card.origin.items() if key != "restyle"}
                if image is None:
                    card.origin = {**origin, "restyle_error": "media_failed"}
                    session.add(card)
                    continue
                before = self._map_state(session, card, image=True)
                content, mime, width, height = image
                card.image, card.mime, card.width, card.height = content, mime, width, height
                card.sha256 = hashlib.sha256(content).hexdigest()
                card.origin = {**origin, "asset_ref": result["asset_ref"], "job_ref": restyle["job_ref"],
                               "provider": result.get("provider"), "model": result.get("model")}
                card.revision += 1
                card.updated_at = utc_now()
                session.add(card)
                session.flush()
                self.repository._journal(session, universe_id, card, "update", before)
