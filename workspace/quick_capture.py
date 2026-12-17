"""Deterministic, local-only suggestions for owner-reviewed opportunity capture."""

import re

from django.utils.dateparse import parse_date

from .models import DiscoveryItem


URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
LABELS = {
    "title": re.compile(r"^\s*(?:title|role|project)\s*:\s*(.+)$", re.IGNORECASE),
    "company_hint": re.compile(r"^\s*(?:company|client|agency|organization)\s*:\s*(.+)$", re.IGNORECASE),
    "technical_requirements": re.compile(r"^\s*(?:technical requirements|tech stack|technologies|skills)\s*:\s*(.+)$", re.IGNORECASE),
    "geographic_restriction": re.compile(r"^\s*(?:location|geography|timezone|time zone)\s*:\s*(.+)$", re.IGNORECASE),
    "compensation_evidence": re.compile(r"^\s*(?:budget|compensation|rate|pay|salary)\s*:\s*(.+)$", re.IGNORECASE),
    "published_at": re.compile(r"^\s*(?:published|posted|date)\s*:\s*(\d{4}-\d{2}-\d{2})\s*$", re.IGNORECASE),
}


def suggest_engagement_type(text):
    """Return only conservative explicit-text suggestions; never a confirmed fact."""
    normalized = " ".join(text.casefold().split())
    if re.search(r"\b(i am|i'm|we are) (?:available|looking) for (?:freelance )?(?:work|projects|clients)\b|\bfreelancer available for work\b", normalized):
        return DiscoveryItem.EngagementType.SELF_PROMOTION, "The text appears to advertise the author's availability. Review before saving."
    if re.search(r"\b(full[- ]time employee|permanent employment|salaried position|employee position)\b", normalized):
        return DiscoveryItem.EngagementType.EMPLOYMENT, "The text explicitly describes employee employment. Review before saving."
    if re.search(r"\b(subcontract(?:ing)?|white[- ]label|overflow work)\b", normalized) and re.search(r"\b(agency|development partner|delivery partner)\b", normalized):
        return DiscoveryItem.EngagementType.AGENCY, "The text mentions agency subcontracting or partner demand. Review before saving."
    if re.search(r"\b(training|trainer|workshop|instructor)\b", normalized) and re.search(r"\b(looking for|seeking|need|needed|require|hiring|engage)\b", normalized):
        return DiscoveryItem.EngagementType.TRAINING, "The text appears to state a training requirement. Review before saving."
    if re.search(r"\b(freelance|freelancer|independent contractor)\b", normalized) and re.search(r"\b(looking for|seeking|need|needed|required|hiring|engage|contract)\b", normalized):
        return DiscoveryItem.EngagementType.FREELANCE, "The text explicitly mentions a freelance or independent-contractor requirement. Review before saving."
    if re.search(r"\b(contract developer|contract development|software development contract)\b", normalized):
        return DiscoveryItem.EngagementType.CONTRACT, "The text mentions contract development. Review before saving."
    return DiscoveryItem.EngagementType.UNKNOWN, "No supported explicit engagement label was found; keep it Unknown unless you verify the source."


def parse_pasted_opportunity(text):
    """Extract only labeled values and URLs from text supplied by the owner."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    values = {}
    for line in lines:
        for key, pattern in LABELS.items():
            match = pattern.match(line)
            if not match or key in values:
                continue
            value = match.group(1).strip()
            if key == "published_at":
                parsed = parse_date(value)
                if parsed:
                    values[key] = parsed
            elif key == "technical_requirements":
                values[key] = "\n".join(part.strip() for part in re.split(r"[,;|]", value) if part.strip())
            else:
                values[key] = value

    title = values.get("title", "")
    if not title:
        for line in lines:
            if any(pattern.match(line) for pattern in LABELS.values()) or URL_PATTERN.fullmatch(line):
                continue
            title = line.lstrip("#*-• ").strip()[:220]
            break
    url_match = URL_PATTERN.search(text)
    source_url = url_match.group(0).rstrip(".,);]}") if url_match else ""
    engagement, explanation = suggest_engagement_type(text)
    values.update({
        "title": title,
        "source_url": source_url,
        "original_text": text[:12000],
        "engagement_type": engagement,
    })
    return values, explanation
