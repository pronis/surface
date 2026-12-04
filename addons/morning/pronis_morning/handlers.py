"""The morning addon's hai-surface handler module: hands the Morning page its Important mail.

Imported by `addon_seam.load_handlers` when the addon is on. Core's `mail.rank` handler,
the dawn note and the library read the picks through `mail_picks`, so an addon that is off
leaves them empty and silent.
"""

from pronis_morning import mail_rank
from pronis_surface import mail_picks

mail_picks.register(important=mail_rank.important, dismiss=mail_rank.dismiss)
