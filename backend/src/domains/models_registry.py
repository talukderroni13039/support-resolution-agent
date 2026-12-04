"""Imports every ORM model so `Base.metadata` knows all tables."""

from src.domains.agent import models as agent_models  # noqa: F401
from src.domains.chat import models as chat_models  # noqa: F401
from src.domains.orders import models as order_models  # noqa: F401
from src.domains.policies import models as policy_models  # noqa: F401
from src.domains.tickets import models as ticket_models  # noqa: F401
