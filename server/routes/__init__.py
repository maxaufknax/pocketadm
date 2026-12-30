"""HTTP routes, one module per area. Each has a `router` that main.py includes."""
from fastapi import Depends

from .. import auth

authed = Depends(auth.require_auth)
