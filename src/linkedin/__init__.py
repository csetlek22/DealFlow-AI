"""LinkedIn client boundary (ADR-003): one interface, fake at the mock stage."""

from linkedin.client import LinkedInClient
from linkedin.fake import FakeLinkedInClient

__all__ = ["LinkedInClient", "FakeLinkedInClient"]
