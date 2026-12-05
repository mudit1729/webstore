"""Wrong tries at the stock app's sign-ins: the shop password, the owner
password and Face ID for Master.

In the database rather than in each server process's memory, so the limits
(views.LOCK_AFTER per address, LOCK_TOTAL_AFTER per sign-in) hold however many
processes serve the site. A row is kept for LOCK_SECONDS, and stores a hash of
the address, never the address itself.
"""
from app.extensions import db


class SignInFailure(db.Model):
    __tablename__ = "sign_in_failures"

    id = db.Column(db.Integer, primary_key=True)
    scope = db.Column(db.String(10), nullable=False)  # "shop" or "owner"
    who = db.Column(db.String(64), nullable=False, index=True)  # sha256 of views' key for the address
    at = db.Column(db.Float, nullable=False, index=True)  # time.time() of the wrong try
