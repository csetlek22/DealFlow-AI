"""Parser for a LinkedIn *Connections* export (T8).

PRIVACY / SCOPE: this module only parses a CSV file the user has already
exported from LinkedIn. It is a **static snapshot**, not a live sync: nothing
here scrapes LinkedIn, calls the network, or refreshes automatically. Treat an
exported file as personal data and delete it when it is no longer needed.

The export normally begins with a short free-text ``Notes:`` preamble before
the real header row, so the parser locates the header rather than assuming line
one. Parsed contacts are handed to the shared identity/dedup import pipeline.
"""

import csv
import io


def _normalize(value):
    return (value or "").replace("\ufeff", "").strip().lower().replace(" ", "_")


def parse_connections_csv(csv_text):
    """Parse a LinkedIn Connections export into contact dicts.

    Returns a list of ``{first_name, last_name, url, email, company, position,
    connected_on}``. The leading ``Notes:`` preamble is skipped. Raises
    ``ValueError`` when the text is not a Connections export (no header row with
    First Name / Last Name).
    """
    lines = (csv_text or "").splitlines()

    header_index = None
    for index, line in enumerate(lines):
        cells = next(csv.reader([line]), [])
        normalized = {_normalize(cell) for cell in cells}
        if "first_name" in normalized and "last_name" in normalized:
            header_index = index
            break

    if header_index is None:
        raise ValueError(
            "Not a LinkedIn Connections export: no 'First Name,Last Name' "
            "header found."
        )

    reader = csv.DictReader(io.StringIO("\n".join(lines[header_index:])))
    header_keys = {
        _normalize(name): name for name in (reader.fieldnames or [])
    }

    def _get(raw, key):
        header = header_keys.get(key)
        return (raw.get(header) or "").strip() if header else ""

    contacts = []
    for raw in reader:
        if not any((value or "").strip() for value in raw.values()
                   if isinstance(value, str)):
            continue
        contacts.append(
            {
                "first_name": _get(raw, "first_name"),
                "last_name": _get(raw, "last_name"),
                "url": _get(raw, "url"),
                "email": _get(raw, "email_address"),
                "company": _get(raw, "company"),
                "position": _get(raw, "position"),
                "connected_on": _get(raw, "connected_on"),
            }
        )
    return contacts
