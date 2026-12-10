from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
migrate = Migrate()

from . import messages_db  # noqa: E402,F401
from . import parent_notices_db  # noqa: E402,F401
from . import project_evidence_db  # noqa: E402,F401
from . import roll_call_db  # noqa: E402,F401
