"""Helpers shared by NewAlbumsThisYear.py (CLI) and app.py (local web UI)."""
import re


def fetch_all(fetch, page_size=50):
    """Call a paged tidalapi method until it returns no more items.

    TIDAL sometimes returns fewer items than requested on a page that is not the last
    (e.g. 49 of 50), so only an empty page ends the loop.
    """
    items, offset = [], 0
    while True:
        page = fetch(limit=page_size, offset=offset)
        if not page:
            return items
        items.extend(page)
        offset += page_size


def quality_info(album):
    """Return (rank, label) for an album. Higher rank = better version."""
    tags = {str(t).upper() for t in (getattr(album, "media_metadata_tags", None) or [])}
    base = str(getattr(album, "audio_quality", "") or "").upper()
    labels = []
    rank = 0
    if "HIRES_LOSSLESS" in tags or base in ("HI_RES", "HI_RES_LOSSLESS"):
        labels.append("Hi-Res Lossless")
        rank = 3
    elif "LOSSLESS" in tags or base == "LOSSLESS":
        labels.append("Lossless")
        rank = 2
    elif base:
        labels.append(base.replace("_", " ").title())
        rank = 1
    if "DOLBY_ATMOS" in tags:
        labels.append("Dolby Atmos")
        rank += 0.5
    if "SONY_360RA" in tags:
        labels.append("360 Reality Audio")
    return rank, " + ".join(labels)


def release_kind(album):
    """Return 'Live', 'Album', 'EP' or 'Single'."""
    title = f"{album.name or ''} {getattr(album, 'version', '') or ''}"
    if re.search(r"\blive\b", title, re.IGNORECASE):
        return "Live"
    kind = str(getattr(album, "type", "") or "").upper()
    return {"EP": "EP", "SINGLE": "Single"}.get(kind, "Album")
