"""Lazy server-owned domain bootstrap for HTTP and stdio. No implicit migrations."""
from threading import Lock

from rpg_codex.domain.repository import DomainError, Repository
from rpg_codex.domain.access import AccessService
from rpg_codex.domain.database import make_engine
from rpg_kit.secrets import read_token_file

from .membership import HubMembership
from .media import MediaMaps, PreparedMedia, UnavailableMedia
from .rules import RulesProvider, UnavailableRules
from .service_token import ServiceTokenProvider
from .embeddings import from_settings


class DomainRuntime:
    def __init__(self, settings, *, hub_origin, access_service=None, membership=None, membership_transport=None):
        self.instance = access_service
        self.engine = make_engine(settings) if settings.database_url and access_service is None else None
        # With hub_secret_file codex obtains and renews its own hub service tokens; otherwise it reads the legacy
        # deployment-managed token file (read at each check, for rotation). The secret wins when both are set.
        self.membership = membership or HubMembership(hub_origin, lambda: read_token_file(settings.membership_token_file),
            secret_file=settings.hub_secret_file, development=settings.development, transport=membership_transport)
        self.rules = RulesProvider(settings.rules_origin, development=settings.development) if settings.rules_origin else UnavailableRules()
        # Cartes générées (lot 6) : jeton de service codex -> rpg-media, obtenu du hub avec le secret machine du codex.
        self.media = UnavailableMedia()
        if settings.media_origin and settings.hub_secret_file and hub_origin:
            token = ServiceTokenProvider(hub_origin.rstrip("/"), settings.hub_secret_file,
                                         scopes=["media:generate", "media:read"], audience="rpg-media")
            self.media = MediaMaps(settings.media_origin, token, development=settings.development)
        # Musique générée (lot 2) : le codex soumet et suit les jobs `music` avec son jeton `media:prepare` ; rpg-media
        # exige aussi `media:generate` pour toute soumission (403 sans lui).
        self.music_media = None
        if settings.media_origin and settings.hub_secret_file and hub_origin:
            self.music_media = PreparedMedia(settings.media_origin, ServiceTokenProvider(
                hub_origin.rstrip("/"), settings.hub_secret_file, scopes=["media:generate", "media:prepare", "media:read"],
                audience="rpg-media"), development=settings.development)
        self.music_provider = settings.music_provider
        self.animation_provider = settings.animation_provider
        self.embeddings = from_settings(settings)
        self.lock = Lock()

    def get(self):
        with self.lock:
            if self.instance is None:
                if self.engine is None:
                    raise DomainError('service_unavailable')
                try:
                    self.instance = AccessService(Repository(self.engine), self.membership, self.rules, self.embeddings,
                                                  media=self.media)
                    self.instance.music_media, self.instance.music_provider = self.music_media, self.music_provider
                    self.instance.animation_provider = self.animation_provider  # portrait animé (ID-14), même client
                except Exception:
                    raise DomainError('service_unavailable') from None
            return self.instance

    def close(self):
        if self.engine is not None:
            self.engine.dispose()
