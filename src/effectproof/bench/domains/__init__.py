from .calendar import Calendar
from .helpdesk import Helpdesk
from .retail import Retail

DOMAINS = {"retail": Retail, "helpdesk": Helpdesk, "calendar": Calendar}

__all__ = ["DOMAINS", "Retail", "Helpdesk", "Calendar"]
