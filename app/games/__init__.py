"""Games built on app.core.game. Importing this package registers them all."""
from app.core.game import register
from app.games.cah.rules import CahRules

register(CahRules())
