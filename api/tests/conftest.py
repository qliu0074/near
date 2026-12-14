"""Load Settings defaults without reading private files or inheriting deployment settings."""
import os
from unittest.mock import patch

# Dataclass defaults are evaluated when app.config is first imported. Restore
# the caller's environment immediately so pytest and other tools keep theirs.
with patch.dict(os.environ, {'NEAR_SKIP_DOTENV': '1', 'DATABASE_URL': 'sqlite:///:memory:'}, clear=True):
    import app.config
