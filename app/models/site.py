"""What shoppers do on the public website, for Master's Website stats."""
from datetime import datetime, timezone

from app.extensions import db


class SiteEvent(db.Model):
    """One thing a visitor did: opened a page, picked a kind on the phone,
    swiped to a design, tapped WhatsApp. No cookies and no IP address:
    `visitor` is a hash that changes every day, so a person can be counted
    once a day but never followed from one day to the next."""

    __tablename__ = "site_events"
    __table_args__ = (db.Index("ix_site_events_visitor_at", "visitor", "at"),)

    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True)
    visitor = db.Column(db.String(16), nullable=False)
    kind = db.Column(db.String(10), nullable=False)  # page, pick, card, grid, whatsapp, insta
    dress_id = db.Column(db.String(10), nullable=False, default="")
    detail = db.Column(db.String(20), nullable=False, default="")  # the kind picked: kurtis, all…
    device = db.Column(db.String(10), nullable=False, default="")  # phone or laptop
    source = db.Column(db.String(12), nullable=False, default="")  # where an arrival came from; "" inside the site

    def __repr__(self):
        return f"<SiteEvent {self.kind} {self.dress_id or self.detail}>"
