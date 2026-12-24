"""File de commandes device-agent — pont entre les outils MCP (Claude) et
l'app Android, en short-poll des deux cotes (jamais de long-poll HTTP qui
bloquerait un worker ; l'attente cote outil MCP est un sleep asyncio borne,
qui ne bloque pas les autres requetes grace a asyncio).

Une commande appartient a un appareil et meurt avec l'attente de l'outil qui
l'a emise : un appui demande maintenant ne doit jamais partir plus tard, sur un
ecran qui a change.
"""

import asyncio
import uuid


class CommandBus:
    def __init__(self) -> None:
        self.pending: dict[str, list[dict]] = {}          # device_id -> [commande]
        self.owners: dict[str, str] = {}                   # command_id -> device_id
        self.results: dict[str, dict] = {}                 # command_id -> resultat
        self.events: dict[str, asyncio.Event] = {}         # command_id -> event

    def queue_command(self, device_id: str, command_type: str, params: dict) -> str:
        command_id = uuid.uuid4().hex
        self.pending.setdefault(device_id, []).append(
            {"id": command_id, "type": command_type, "params": params}
        )
        self.owners[command_id] = device_id
        self.events[command_id] = asyncio.Event()
        return command_id

    def poll_and_clear(self, device_id: str) -> list[dict]:
        """Appele par l'app (short-poll) : recupere et vide la file de ce device."""
        return self.pending.pop(device_id, [])

    def submit_result(self, device_id: str, command_id: str, result: dict) -> bool:
        """Appele par l'app apres execution d'une commande qui lui etait destinee."""
        if self.owners.get(command_id) != device_id:
            return False
        self.results[command_id] = result
        self.events[command_id].set()
        return True

    def clear(self) -> None:
        """Fin de session : plus rien ne doit partir vers le telephone."""
        for command_id in list(self.owners):
            self._forget(command_id)

    def _forget(self, command_id: str) -> None:
        device_id = self.owners.pop(command_id, None)
        self.events.pop(command_id, None)
        self.results.pop(command_id, None)
        remaining = [c for c in self.pending.get(device_id, []) if c["id"] != command_id]
        if remaining:
            self.pending[device_id] = remaining
        else:
            self.pending.pop(device_id, None)

    async def wait_for_result(self, command_id: str, timeout: float = 8.0) -> dict | None:
        """Appele par l'outil MCP : attend le resultat sans bloquer le serveur
        (asyncio.wait_for cede la main aux autres requetes pendant l'attente).
        """
        event = self.events.get(command_id)
        if not event:
            return None
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return self.results.get(command_id)
        except TimeoutError:
            return None
        finally:
            self._forget(command_id)
