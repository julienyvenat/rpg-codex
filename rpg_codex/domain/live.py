"""Édition simultanée dans le Studio (CDC « Partage d'univers, monde partagé et co-création », lot 2 : PU-18, PU-21).

Un seul processus codex sert le Studio : les abonnés d'un univers de base (créateur, co-créateurs, contributeurs) reçoivent
par Server-Sent Events, en moins d'une seconde :
- `change` : un élément vient d'être écrit (id, type, opération, révision, auteur), publié APRÈS la validation de la
  transaction ; jamais son contenu : le Studio le relit par la REST, avec ses droits ;
- `presence` : qui a quel élément ouvert (« qui modifie quoi »), déclaré par chaque Studio toutes les 15 s ; une
  présence sans nouvelle depuis `PRESENCE_TTL` secondes disparaît ;
- `proposals` : la file des propositions et de l'avant / après a changé.

Rien n'est conservé : un redémarrage vide les présences, les Studio se reconnectent et relisent l'univers.
"""
from __future__ import annotations

import asyncio
import threading
from time import monotonic

PRESENCE_TTL = 40
MAX_SUBSCRIBERS = 50  # par univers
MAX_PER_MEMBER = 5  # flux d'un même membre sur un univers (onglets) : un membre ne bloque pas les autres
QUEUE_SIZE = 200  # un abonné qui ne lit plus est déconnecté plutôt que de retenir la mémoire


class Subscriber:
    def __init__(self, universe_id, loop, sub):
        self.universe_id, self.loop, self.sub = universe_id, loop, sub
        self.queue: asyncio.Queue = asyncio.Queue(QUEUE_SIZE)
        self.closed = False

    def push(self, event):
        def put():
            if self.closed:
                return
            try:
                self.queue.put_nowait(event)
            except asyncio.QueueFull:
                self.closed = True  # le flux se termine ; le Studio se reconnecte et relit tout
                while not self.queue.empty():
                    self.queue.get_nowait()
                self.queue.put_nowait(None)
        try:
            self.loop.call_soon_threadsafe(put)
        except RuntimeError:  # boucle fermée
            self.closed = True


class LiveHub:
    def __init__(self):
        self._lock = threading.Lock()
        self._subscribers: dict[str, set[Subscriber]] = {}
        self._presence: dict[str, dict[str, dict]] = {}

    def _room(self, universe_id, sub):
        current = self._subscribers.get(universe_id, set())
        return len(current) < MAX_SUBSCRIBERS and sum(value.sub == sub for value in current) < MAX_PER_MEMBER

    def room(self, universe_id, sub):
        with self._lock:
            return self._room(universe_id, sub)

    def subscribe(self, universe_id, loop, sub) -> Subscriber | None:
        with self._lock:
            if not self._room(universe_id, sub):
                return None
            subscriber = Subscriber(universe_id, loop, sub)
            self._subscribers.setdefault(universe_id, set()).add(subscriber)
            return subscriber

    def unsubscribe(self, subscriber):
        subscriber.closed = True
        with self._lock:
            current = self._subscribers.get(subscriber.universe_id, set())
            current.discard(subscriber)
            if not current:
                self._subscribers.pop(subscriber.universe_id, None)

    def publish(self, universe_id, event):
        with self._lock:
            targets = list(self._subscribers.get(universe_id, ()))
        for subscriber in targets:
            subscriber.push(event)

    # ---------- présence ----------
    def _prune(self, universe_id):
        now = monotonic()
        people = self._presence.get(universe_id, {})
        expired = [sub for sub, value in people.items() if now - value["seen"] > PRESENCE_TTL]
        for sub in expired:
            del people[sub]
        if not people:
            self._presence.pop(universe_id, None)
        return bool(expired)

    def _people(self, universe_id):
        return sorted(({"sub": sub, "name": value["name"], "resource_id": value["resource_id"]}
                       for sub, value in self._presence.get(universe_id, {}).items()), key=lambda value: value["sub"])

    def present(self, universe_id):
        with self._lock:
            changed = self._prune(universe_id)
            people = self._people(universe_id)
        if changed:
            self.publish(universe_id, {"type": "presence", "people": people})
        return people

    def announce(self, universe_id, sub, name, resource_id):
        """Le membre `sub` a `resource_id` ouvert (None : aucun élément ; `leave` : il quitte l'univers)."""
        with self._lock:
            self._prune(universe_id)
            people = self._presence.setdefault(universe_id, {})
            before = people.get(sub)
            if resource_id == "leave":
                people.pop(sub, None)
            else:
                people[sub] = {"name": name, "resource_id": resource_id, "seen": monotonic()}
            changed = before is None or resource_id == "leave" or before["resource_id"] != resource_id \
                or before["name"] != name
            if not people:
                self._presence.pop(universe_id, None)
            result = self._people(universe_id)
        if changed:
            self.publish(universe_id, {"type": "presence", "people": result})
        return result


HUB = LiveHub()
