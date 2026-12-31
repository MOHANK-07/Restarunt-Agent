"""Stated constraints stored with the session in SQLite, so a restart does not lose them.

Conversation memory lives in process memory (``app.orchestration.memory``) and is
gone after a restart, while the session itself survives in the SQLite file on the
same disk. Allergies the guest stated must hold for the whole active session, so
the orchestrator stores the session's constraints (allergies, "allergy mentioned",
vegetarian and spice preferences) in ``session_preferences`` whenever a turn
changes them, and reads them at the start of every turn.

The row belongs to the session: it is found only through the caller's token
(``SessionService.active``), and expiry or reset deletes it with the session
(``ON DELETE CASCADE``), so a new session starts without any. Values are checked
against the known names on the way in and out; free text is never stored.
"""

from dataclasses import dataclass
from typing import get_args

from sqlalchemy import select

from app.models import DemoSession, SessionPreference
from app.orchestration.state import Allergen, Constraints, SpicePreference, UnverifiedDiet, diets_of
from app.sessions import SessionService

_ALLERGENS = frozenset(get_args(Allergen))
_SPICE = frozenset(get_args(SpicePreference))
_DIETS = frozenset(get_args(UnverifiedDiet))


def clean(constraints: Constraints) -> Constraints:
    """Only known values; anything else is dropped."""
    return Constraints(
        allergies=sorted(set(constraints["allergies"]) & _ALLERGENS),
        allergy_mentioned=bool(constraints["allergy_mentioned"]) or bool(constraints["allergies"]),
        food_type="veg" if constraints["food_type"] == "veg" else None,
        spice=constraints["spice"] if constraints["spice"] in _SPICE else None,
        diets=sorted(set(diets_of(constraints)) & _DIETS),
    )


@dataclass(frozen=True, slots=True)
class SessionFacts:
    public_id: str
    table_id: str | None
    guest_count: int
    stored: Constraints | None


class PreferenceStore:
    def __init__(self, sessions: SessionService) -> None:
        self._sessions = sessions

    def load(self, token: str | None) -> tuple[str, Constraints | None]:
        """The session's public ID and its stored constraints (None if none were stated)."""
        facts = self.session(token)
        return facts.public_id, facts.stored

    def session(self, token: str | None) -> SessionFacts:
        """What a turn needs from the session row. Counts as session activity.

        Raises ``SessionRequired`` or ``SessionExpired``.
        """
        with self._sessions.active(token) as active:
            seat = active.db.execute(
                select(DemoSession.public_id, DemoSession.table_id, DemoSession.guest_count).where(
                    DemoSession.id == active.session_id
                )
            ).one()
            row = active.db.get(SessionPreference, active.session_id)
            stored = None
            if row is not None:
                stored = clean(
                    Constraints(
                        allergies=list(row.allergies or []),
                        allergy_mentioned=row.allergy_mentioned,
                        food_type=row.food_type,
                        spice=row.spice,
                        diets=list(row.diets or []),  # NULL before schema 9: none stated
                    )
                )
        return SessionFacts(
            public_id=seat.public_id,
            table_id=seat.table_id,
            guest_count=seat.guest_count,
            stored=stored,
        )

    def save(self, token: str | None, constraints: Constraints) -> None:
        values = clean(constraints)
        with self._sessions.active(token) as active:
            row = active.db.get(SessionPreference, active.session_id)
            if row is None:
                active.db.add(
                    SessionPreference(
                        session_id=active.session_id,
                        allergies=values["allergies"],
                        allergy_mentioned=values["allergy_mentioned"],
                        food_type=values["food_type"],
                        spice=values["spice"],
                        diets=values["diets"],
                        updated_at=active.now,
                    )
                )
                return
            # Allergies are only ever added during a session, even by a stale caller.
            row.allergies = sorted(set(row.allergies or []) & _ALLERGENS | set(values["allergies"]))
            row.allergy_mentioned = row.allergy_mentioned or values["allergy_mentioned"]
            row.food_type = values["food_type"]
            row.spice = values["spice"]
            # Diets follow the guest's latest statement: "I'm not vegan any more" removes one.
            row.diets = values["diets"]
            row.updated_at = active.now
