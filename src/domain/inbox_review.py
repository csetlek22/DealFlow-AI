"""Local inbox review. Suggestions never assign a person or authorize outreach."""
import re
import unicodedata


def normalize(text):
    folded = unicodedata.normalize("NFKD", text.casefold().replace("ı", "i"))
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


# Specific terms only. Avoid assigning a generic "teklif" or "operasyon".
_TERMS = {
    "Industrial Quote OS": ("urun eslestir", "teknik teklif", "teklif hazirla", "product matching", "parca kodu"),
    "Freight RFQ OS": ("navlun", "forwarder", "freight", "tasima teklifi", "lojistik teklif"),
    "Supplier Data Network": ("tedarikci veri", "tedarikci bilgi", "supplier data", "tedarikci kart"),
    "Recruitment Operations OS": ("ise alim", "aday takip", "recruitment", "mulakat", "ats sistemi"),
    "Compliance Data Network": ("mevzuat", "regulasyon", "uyum surec", "regulatory", "compliance"),
    "Multi-location Operations OS": ("subeler", "cok lokasyon", "magazalar", "multi-location"),
    "Vertical Lead-to-Revenue OS": ("lead takibi", "crm", "satis takibi", "lead follow", "satis hunisi"),
}


def suggest(messages, active):
    text = normalize(" ".join(m["content"] for m in messages[:5]))
    scores = {name: sum(bool(re.search(r"\b" + re.escape(term), text)) for term in terms)
              for name, terms in _TERMS.items() if name in active}
    best = max(scores.values(), default=0)
    winners = [name for name, score in scores.items() if score == best]
    return winners[0] if best and len(winners) == 1 else None


def display_messages(messages):
    """Interpret legacy grouped rows for display without rewriting the import."""
    previous = None
    for msg in messages:
        sender = msg.get("sender", "")
        if sender == "participant":
            if (previous and previous["direction"] != "unknown" and msg.get("created_at")
                    and previous["created_at"] == msg["created_at"]):
                msg.update(sender=previous["sender"], direction=previous["direction"], inferred=True)
            else:
                msg.update(direction="unknown")
        else:
            msg["sender"] = re.sub(r"\s+profilini göster$", "", sender, flags=re.I)
        previous = msg
    return messages
