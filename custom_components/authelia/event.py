from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AutheliaConfigEntry
from .const import EVENT_TYPES
from .coordinator import AutheliaAgentCoordinator, AutheliaMetricsCoordinator
from .entity import AutheliaEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AutheliaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    if data.agent is not None:
        async_add_entities([AutheliaAgentSecurityEvent(data.agent, entry)])
    else:
        async_add_entities([AutheliaSecurityEvent(data.metrics, entry)])


class AutheliaSecurityEvent(AutheliaEntity[AutheliaMetricsCoordinator], EventEntity):
    """Löst bei jedem Abruf mit neuen Fehlversuchen oder Sperren ein Ereignis aus.

    Die Metriken enthalten keinen Benutzer und keine IP-Adresse. Deshalb enthält das Ereignis nur
    die Anzahl.
    """

    _attr_translation_key = "security"
    def __init__(self, coordinator: AutheliaMetricsCoordinator, entry: AutheliaConfigEntry) -> None:
        super().__init__(coordinator, entry, "security_event")
        self._attr_event_types = list(EVENT_TYPES)

    @callback
    def _handle_coordinator_update(self) -> None:
        for event_type, count in self.coordinator.data.events.items():
            self._trigger_event(event_type, {"count": count})
            self.async_write_ha_state()
        super()._handle_coordinator_update()


class AutheliaAgentSecurityEvent(AutheliaEntity[AutheliaAgentCoordinator], EventEntity):
    """Ereignisse aus der Datenbank, mit Benutzer und IP-Adresse.

    Die eindeutige ID ist gleich wie bei der Variante mit Metriken. Deshalb funktionieren
    Automationen weiter, wenn der Benutzer den Agent später einrichtet.
    """

    _attr_translation_key = "security"

    def __init__(self, coordinator: AutheliaAgentCoordinator, entry: AutheliaConfigEntry) -> None:
        super().__init__(coordinator, entry, "security_event")
        self._attr_event_types = list(EVENT_TYPES)

    @property
    def available(self) -> bool:
        return True  # Die Entität bleibt auch bei einem fehlgeschlagenen Abruf verfügbar.

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.data is not None:
            for event in self.coordinator.data.events:
                self._trigger_event(event.event_type, event.data)
                self.async_write_ha_state()
        super()._handle_coordinator_update()
