"""
Deliverability analytics service for email tracking, bounce handling,
domain reputation monitoring, and open/click tracking.
"""
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select, func, and_, or_, case
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    EmailTrackingEvent, DomainReputation, EmailDraft, Contact,
    Campaign, User, OutreachEvent
)
from app.db.session import SessionLocal
from app.services.gmail_service import GmailService

logger = logging.getLogger(__name__)


class DeliverabilityService:
    """Service for email deliverability tracking and analytics."""

    # Tracking pixel endpoint
    TRACKING_PIXEL_SIZE = 1  # 1x1 pixel

    # Bounce classification patterns
    HARD_BOUNCE_PATTERNS = [
        r"user unknown",
        r"no such user",
        r"mailbox unavailable",
        r"account (?:does not exist|disabled)",
        r"invalid recipient",
        r"recipient (?:not found|rejected)",
        r"550 5\.1\.1",
        r"550 5\.1\.2",
        r"550 5\.1\.3",
        r"550 5\.1\.4",
        r"550 5\.1\.5",
        r"550 5\.1\.6",
        r"550 5\.1\.7",
    ]

    SOFT_BOUNCE_PATTERNS = [
        r"mailbox full",
        r"quota exceeded",
        r"storage (?:full|limit)",
        r"temporary failure",
        r"try again later",
        r"connection (?:timed out|refused|reset)",
        r"server (?:busy|unavailable|timeout)",
        r"450 4\.2\.2",
        r"450 4\.2\.3",
        r"450 4\.3\.1",
        r"450 4\.4\.\d",
        r"451 4\.4\.\d",
        r"452 4\.2\.2",
        r"452 4\.3\.1",
    ]

    BLOCK_PATTERNS = [
        r"blocked",
        r"blacklisted",
        r"spam",
        r"rejected.*policy",
        r"rejected.*spam",
        r"550 5\.7\.1",
        r"554 5\.7\.1",
        r"RBL",
        r"DNSBL",
    ]

    COMPLAINT_PATTERNS = [
        r"complaint",
        r"abuse",
        r"feedback.*loop",
        r"FBL",
    ]

    def __init__(self):
        pass

    def _classify_bounce(self, smtp_response: str, bounce_reason: str) -> tuple[str, str]:
        """Classify bounce type and reason from SMTP response."""
        text = f"{smtp_response} {bounce_reason}".lower()

        # Check hard bounce
        for pattern in self.HARD_BOUNCE_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return "hard", "Hard bounce - permanent delivery failure"

        # Check soft bounce
        for pattern in self.SOFT_BOUNCE_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return "soft", "Soft bounce - temporary delivery failure"

        # Check block
        for pattern in self.BLOCK_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return "block", "Blocked by recipient server"

        # Check complaint
        for pattern in self.COMPLAINT_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return "complaint", "Spam complaint received"

        return "unknown", "Unknown bounce type"

    def generate_tracking_id(self) -> str:
        """Generate unique tracking ID for email tracking."""
        return str(uuid.uuid4())

    def create_tracking_event(
        self,
        event_type: str,
        email_draft_id: int | None = None,
        contact_id: int | None = None,
        campaign_id: int | None = None,
        user_id: int | None = None,
        recipient_email: str = "",
        sender_domain: str = "",
        smtp_response: str = "",
        bounce_type: str | None = None,
        bounce_reason: str = "",
        user_agent: str = "",
        ip_address: str | None = None,
        metadata: dict | None = None,
    ) -> EmailTrackingEvent:
        """Create and store a tracking event."""
        event = EmailTrackingEvent(
            event_id=self.generate_tracking_id(),
            event_type=event_type,
            email_draft_id=email_draft_id,
            contact_id=contact_id,
            campaign_id=campaign_id,
            user_id=user_id,
            recipient_email=recipient_email.lower(),
            sender_domain=sender_domain,
            smtp_response=smtp_response,
            bounce_type=bounce_type,
            bounce_reason=bounce_reason,
            user_agent=user_agent or "",
            ip_address=ip_address,
            event_metadata=json.dumps(metadata or {}),
        )

        with SessionLocal() as db:
            db.add(event)
            db.commit()
            db.refresh(event)

        return event

    def record_send(
        self,
        email_draft_id: int,
        contact_id: int,
        campaign_id: int | None,
        user_id: int,
        recipient_email: str,
        sender_domain: str,
        smtp_response: str = "",
    ) -> EmailTrackingEvent:
        """Record a sent email."""
        return self.create_tracking_event(
            event_type="sent",
            email_draft_id=email_draft_id,
            contact_id=contact_id,
            campaign_id=campaign_id,
            user_id=user_id,
            recipient_email=recipient_email,
            sender_domain=sender_domain,
            smtp_response=smtp_response,
        )

    def record_delivery(
        self,
        tracking_id: str,
        smtp_response: str = "",
    ) -> Optional[EmailTrackingEvent]:
        """Record successful delivery."""
        with SessionLocal() as db:
            event = db.scalar(
                select(EmailTrackingEvent).where(EmailTrackingEvent.event_id == tracking_id)
            )
            if event:
                event.event_type = "delivered"
                event.smtp_response = smtp_response
                event.occurred_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(event)
                return event
        return None

    def record_bounce(
        self,
        tracking_id: str,
        smtp_response: str,
        bounce_reason: str,
    ) -> Optional[EmailTrackingEvent]:
        """Record a bounce and classify it."""
        bounce_type, bounce_reason_classified = self._classify_bounce(smtp_response, bounce_reason)

        with SessionLocal() as db:
            event = db.scalar(
                select(EmailTrackingEvent).where(EmailTrackingEvent.event_id == tracking_id)
            )
            if event:
                event.event_type = "bounced"
                event.bounce_type = bounce_type
                event.bounce_reason = bounce_reason_classified
                event.smtp_response = smtp_response
                event.occurred_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(event)

                # Update domain reputation
                self._update_domain_reputation(event.sender_domain, bounce_type)

                # If hard bounce, mark contact as bounced (owner-scoped)
                if bounce_type == "hard" and event.contact_id:
                    contact = db.get(Contact, event.contact_id)
                    if contact and (event.user_id is None or contact.owner_id == event.user_id):
                        contact.status = "BOUNCED"
                        db.commit()

                return event
        return None

    def record_open(
        self,
        tracking_id: str,
        user_agent: str = "",
        ip_address: str = "",
    ) -> Optional[EmailTrackingEvent]:
        """Record an email open (from tracking pixel)."""
        with SessionLocal() as db:
            event = db.scalar(
                select(EmailTrackingEvent).where(EmailTrackingEvent.event_id == tracking_id)
            )
            if event:
                # Only record first open
                if event.event_type not in ["opened", "clicked"]:
                    event.event_type = "opened"
                    event.user_agent = user_agent
                    event.ip_address = ip_address
                    event.occurred_at = datetime.now(timezone.utc)
                    db.commit()
                    db.refresh(event)
                    return event
            return None

    def record_click(
        self,
        tracking_id: str,
        user_agent: str = "",
        ip_address: str = "",
        metadata: dict | None = None,
    ) -> Optional[EmailTrackingEvent]:
        """Record a link click."""
        with SessionLocal() as db:
            event = db.scalar(
                select(EmailTrackingEvent).where(EmailTrackingEvent.event_id == tracking_id)
            )
            if event:
                event.event_type = "clicked"
                event.user_agent = user_agent
                event.ip_address = ip_address
                event.event_metadata = json.dumps(metadata or {})
                event.occurred_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(event)
                return event
        return None

    def record_complaint(
        self,
        recipient_email: str,
        sender_domain: str,
        user_id: int | None = None,
    ) -> EmailTrackingEvent:
        """Record a spam complaint."""
        event = self.create_tracking_event(
            event_type="complained",
            user_id=user_id,
            recipient_email=recipient_email,
            sender_domain=sender_domain,
            bounce_type="complaint",
            bounce_reason="Spam complaint received via feedback loop",
        )

        # Update domain reputation
        self._update_domain_reputation(sender_domain, "complaint")

        return event

    def record_unsubscribe(
        self,
        tracking_id: str,
        user_agent: str = "",
        ip_address: str = "",
    ) -> Optional[EmailTrackingEvent]:
        """Record an unsubscribe."""
        with SessionLocal() as db:
            event = db.scalar(
                select(EmailTrackingEvent).where(EmailTrackingEvent.event_id == tracking_id)
            )
            if event:
                event.event_type = "unsubscribed"
                event.user_agent = user_agent
                event.ip_address = ip_address
                event.occurred_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(event)
                return event
        return None

    def _update_domain_reputation(self, domain: str, event_type: str) -> None:
        """Update domain reputation based on event."""
        with SessionLocal() as db:
            rep = db.scalar(
                select(DomainReputation).where(DomainReputation.domain == domain.lower())
            )
            if not rep:
                rep = DomainReputation(domain=domain.lower())
                db.add(rep)

            if event_type == "sent":
                rep.total_sent += 1
            elif event_type == "delivered":
                rep.total_delivered += 1
            elif event_type in ("bounced", "hard"):
                rep.total_bounced += 1
            elif event_type == "complaint":
                rep.total_complained += 1
            elif event_type == "opened":
                rep.total_opened += 1
            elif event_type == "clicked":
                rep.total_clicked += 1

            # Calculate rates
            if rep.total_sent > 0:
                rep.bounce_rate = rep.total_bounced / rep.total_sent
                rep.spam_complaint_rate = rep.total_complained / rep.total_sent
            if rep.total_delivered > 0:
                rep.open_rate = rep.total_opened / rep.total_delivered
                rep.click_rate = rep.total_clicked / rep.total_delivered

            # Calculate reputation score (-1.0 to 1.0)
            # Based on bounce rate, complaint rate, and engagement
            score = 0.0
            if rep.total_sent > 0:
                score = 1.0 - (rep.bounce_rate * 0.4) - (rep.spam_complaint_rate * 0.4)
                if rep.open_rate > 0.2:
                    score += 0.1
                if rep.click_rate > 0.05:
                    score += 0.1
            rep.reputation_score = max(-1.0, min(1.0, score))

            rep.last_checked_at = datetime.now(timezone.utc)
            rep.updated_at = datetime.now(timezone.utc)
            db.commit()

    def get_domain_reputation(self, domain: str) -> Optional[DomainReputation]:
        """Get domain reputation."""
        with SessionLocal() as db:
            return db.scalar(
                select(DomainReputation).where(DomainReputation.domain == domain.lower())
            )

    def get_deliverability_stats(
        self,
        user_id: int,
        days: int = 30,
    ) -> dict:
        """Get deliverability statistics for a user."""
        days = max(1, min(int(days), 365))
        today = datetime.now(timezone.utc).date()
        start_date = today - timedelta(days=days - 1)
        cutoff = datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc)

        with SessionLocal() as db:
            events = db.scalars(
                select(EmailTrackingEvent).where(
                    EmailTrackingEvent.user_id == user_id,
                    EmailTrackingEvent.occurred_at >= cutoff,
                )
            ).all()

        stats = {
            "total_sent": 0,
            "delivered": 0,
            "bounced": 0,
            "hard_bounced": 0,
            "soft_bounced": 0,
            "blocked": 0,
            "opened": 0,
            "clicked": 0,
            "complained": 0,
            "unsubscribed": 0,
            "bounce_rate": 0.0,
            "open_rate": 0.0,
            "click_rate": 0.0,
            "complaint_rate": 0.0,
            "series": [],
        }

        daily = {}
        for offset in range(days):
            day = (start_date + timedelta(days=offset)).isoformat()
            daily[day] = {
                "date": day, "sent": 0, "delivered": 0, "bounced": 0,
                "blocked": 0, "opened": 0, "clicked": 0,
                "complained": 0, "unsubscribed": 0,
            }

        for event in events:
            day = event.occurred_at.date().isoformat()
            row = daily.get(day)
            if event.email_draft_id:
                stats["total_sent"] += 1
                if row is not None:
                    row["sent"] += 1
            if row is not None:
                if event.event_type != "sent" or not event.email_draft_id:
                    row[event.event_type if event.event_type in row else "sent"] += 1
            if event.event_type == "sent":
                if not event.email_draft_id:
                    stats["total_sent"] += 1
            elif event.event_type == "delivered":
                stats["delivered"] += 1
            elif event.event_type == "bounced":
                stats["bounced"] += 1
                if event.bounce_type == "hard":
                    stats["hard_bounced"] += 1
                elif event.bounce_type == "soft":
                    stats["soft_bounced"] += 1
            elif event.event_type == "blocked":
                stats["blocked"] += 1
            elif event.event_type == "opened":
                stats["opened"] += 1
            elif event.event_type == "clicked":
                stats["clicked"] += 1
            elif event.event_type == "complained":
                stats["complained"] += 1
            elif event.event_type == "unsubscribed":
                stats["unsubscribed"] += 1

        sent = stats["total_sent"]
        delivered = stats["delivered"]

        if sent > 0:
            stats["bounce_rate"] = (stats["bounced"] + stats["blocked"]) / sent
            stats["complaint_rate"] = stats.get("complained", 0) / sent
        if delivered > 0:
            stats["open_rate"] = stats["opened"] / delivered
            stats["click_rate"] = stats["clicked"] / delivered

        stats["sent"] = stats["total_sent"]
        stats["series"] = list(daily.values())

        return stats

    def get_domain_reputations(self, user_id: int | None = None, limit: int = 50) -> list[dict]:
        """Return domain reputation derived only from the requesting user's events."""
        limit = max(1, min(int(limit), 100))
        with SessionLocal() as db:
            if user_id is None:
                # Do not expose shared/global reputation rows through this service.
                return []
            sent = func.sum(case((EmailTrackingEvent.event_type == "sent", 1), else_=0))
            delivered = func.sum(case((EmailTrackingEvent.event_type == "delivered", 1), else_=0))
            bounced = func.sum(case((EmailTrackingEvent.event_type == "bounced", 1), else_=0))
            complained = func.sum(case((EmailTrackingEvent.event_type == "complained", 1), else_=0))
            opened = func.sum(case((EmailTrackingEvent.event_type == "opened", 1), else_=0))
            clicked = func.sum(case((EmailTrackingEvent.event_type == "clicked", 1), else_=0))
            rows = db.execute(
                select(
                    EmailTrackingEvent.sender_domain,
                    sent.label("total_sent"),
                    delivered.label("total_delivered"),
                    bounced.label("total_bounced"),
                    complained.label("total_complained"),
                    opened.label("total_opened"),
                    clicked.label("total_clicked"),
                    func.max(EmailTrackingEvent.occurred_at).label("last_checked"),
                )
                .where(
                    EmailTrackingEvent.user_id == int(user_id),
                    EmailTrackingEvent.sender_domain != "",
                )
                .group_by(EmailTrackingEvent.sender_domain)
                .limit(limit)
            ).all()

        results = []
        for row in rows:
            total_sent = int(row.total_sent or 0)
            total_delivered = int(row.total_delivered or 0)
            total_bounced = int(row.total_bounced or 0)
            total_complained = int(row.total_complained or 0)
            total_opened = int(row.total_opened or 0)
            total_clicked = int(row.total_clicked or 0)
            bounce_rate = total_bounced / total_sent if total_sent else 0.0
            complaint_rate = total_complained / total_sent if total_sent else 0.0
            open_rate = total_opened / total_delivered if total_delivered else 0.0
            click_rate = total_clicked / total_delivered if total_delivered else 0.0
            has_outcome_events = total_delivered + total_bounced + total_complained > 0
            score = 1.0 - bounce_rate * 0.4 - complaint_rate * 0.4
            if open_rate > 0.2:
                score += 0.1
            if click_rate > 0.05:
                score += 0.1
            results.append({
                "domain": row.sender_domain,
                "reputation_score": round(max(-1.0, min(1.0, score)), 3) if has_outcome_events else None,
                "spam_complaint_rate": round(complaint_rate, 4),
                "bounce_rate": round(bounce_rate, 4),
                "open_rate": round(open_rate, 4),
                "click_rate": round(click_rate, 4),
                "total_sent": total_sent,
                "total_delivered": total_delivered,
                "total_bounced": total_bounced,
                "total_complained": total_complained,
                "total_opened": total_opened,
                "total_clicked": total_clicked,
                "last_checked": row.last_checked.isoformat() if row.last_checked else None,
            })
        return sorted(results, key=lambda item: item["reputation_score"] if item["reputation_score"] is not None else -2)[:limit]

    def generate_tracking_pixel(self, tracking_id: str) -> str:
        """Generate tracking pixel HTML for email."""
        return f'<img src="{settings.frontend_url.rstrip("/")}/api/track/open/{tracking_id}" width="1" height="1" alt="" style="display:none;">'

    def generate_tracking_link(self, tracking_id: str, destination_url: str) -> str:
        """Generate tracking link for click tracking."""
        from urllib.parse import quote
        return f"{settings.frontend_url.rstrip('/')}/api/track/click/{tracking_id}?url={quote(destination_url, safe='')}"

    def process_inbound_webhook(
        self,
        payload: dict,
        provider: str = "gmail",
    ) -> Optional[EmailTrackingEvent]:
        """Process inbound webhook from email provider (SendGrid, Postmark, etc.)."""
        event_type = payload.get("event", "").lower()
        email = payload.get("email", "").lower()
        tracking_id = payload.get("tracking_id") or payload.get("message_id") or ""

        if not tracking_id:
            return None

        with SessionLocal() as db:
            event = db.scalar(
                select(EmailTrackingEvent).where(EmailTrackingEvent.event_id == tracking_id)
            )
            if not event:
                return None

            if event_type in ("delivered", "delivery"):
                event.event_type = "delivered"
                event.occurred_at = datetime.now(timezone.utc)
            elif event_type in ("bounce", "bounced"):
                reason = payload.get("reason", "")
                self._classify_bounce(payload.get("smtp_response", ""), reason)
                # bounce is handled by record_bounce
            elif event_type in ("open", "opened"):
                event.event_type = "opened"
            elif event_type in ("click", "clicked"):
                event.event_type = "clicked"
            elif event_type in ("bounce", "bounced"):
                event.event_type = "bounced"
            elif event_type in ("complaint", "spamreport", "spam_report"):
                event.event_type = "complained"
            elif event_type in ("unsubscribe", "unsubscribed"):
                event.event_type = "unsubscribed"

            event.occurred_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(event)
            return event


# Global instance
deliverability_service = DeliverabilityService()


def get_deliverability_service() -> DeliverabilityService:
    """Get the global deliverability service instance."""
    return deliverability_service
