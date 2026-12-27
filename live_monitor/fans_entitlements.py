"""Conservative profile membership and current guardian-badge evidence.

Guardian numeric fields are not reliable in the guest profile response. Badge
recognition describes what this response displays, not a paid expiry ledger.
"""

import re
from urllib.parse import urlsplit, urlunsplit


def mapping(value):
    return value if isinstance(value, dict) else {}


def club_data(raw):
    return mapping(mapping(mapping(raw).get("fans_club")).get("data"))


def matching_club(club, anchor_id, level):
    owner = club.get("anchor_id")
    return (
        type(owner) in (str, int)
        and str(owner) == anchor_id
        and type(club.get("level")) is int
        and club["level"] == level
    )


def current_icon(club):
    icons = mapping(mapping(club.get("badge")).get("icons"))
    return mapping(next((icons[key] for key in ("6", "5", "4") if key in icons), None))


def public_image_url(image, uri):
    urls = image.get("url_list", [])
    if not isinstance(urls, list) or len(urls) > 8:
        return None
    for url in urls:
        if not isinstance(url, str):
            return None
        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https" or not parsed.hostname
                or not parsed.hostname.endswith(".douyinpic.com")
                or parsed.username or parsed.password or parsed.port not in (None, 443)
                or parsed.path not in {"/img/" + uri, "/img/" + uri + "~tplv-obj.image"}
            ):
                return None
        except ValueError:
            return None
    if not urls:
        return ""
    first = urlsplit(urls[0])
    return urlunsplit((first.scheme, first.netloc, first.path, "", ""))


def displayed_badge(club, level):
    """Use the current display slot, never search an available-icon catalog."""
    icons = mapping(mapping(club.get("badge")).get("icons"))
    selected = current_icon(club)
    uri = selected.get("uri")
    if not isinstance(uri, str):
        return None, "badge_not_returned"
    match = re.fullmatch(
        r"webcast/(star_guard_advanced_badge|star_guard_advanced_gray_badge|ranklist_fansclub_pop_super_badge)_"
        r"([1-9]\d{0,2})_xmp\.png",
        uri,
    )
    if not match or int(match[2]) != level:
        return None, "badge_unrecognized"
    # If the platform also supplies URLs, reject conflicting image metadata.
    if public_image_url(selected, uri) is None:
        return None, "badge_asset_conflict"
    state = {
        "star_guard_advanced_badge": "lit",
        "star_guard_advanced_gray_badge": "dim",
        "ranklist_fansclub_pop_super_badge": "plain",
    }[match[1]]
    # Mixed ordinary/current and guardian decorations are not an off signal.
    if state == "plain" and any(icons.get(key) for key in ("7", "8")):
        return None, "guard_decoration_conflict"
    return state, None


def profile_entitlements(profile, user_data, anchor_id, level, identity_verified, other_identity_verified):
    result = {
        "membership": None,
        "membership_source": None,
        # Reserved for an independently verified current-entitlement API.
        "star_guard": None,
        "star_guard_badge": None,
        "star_guard_badge_source": None,
        "star_guard_badge_reason": "badge_context_unverified",
        "badge_icon_url": "",
        "lamp_icon_url": "",
    }
    profile, user_data = mapping(profile), mapping(user_data)
    club, other = club_data(profile), club_data(user_data)
    if (
        not identity_verified
        or type(level) is not int
        or level <= 0
        or not matching_club(club, anchor_id, level)
        or (other and not matching_club(other, anchor_id, level))
    ):
        return result
    membership = mapping(profile.get("subscribe_info")).get("is_member")
    if type(membership) is bool:
        result.update(membership=membership, membership_source="profile_subscribe_info")
    # Require both independently represented clubs, with matching owner/level.
    if not other or not other_identity_verified:
        return result
    for context in (club, other):
        status = context.get("user_fans_club_status")
        if type(status) is not int or status not in (1, 2):
            result["star_guard_badge_reason"] = "fan_status_unverified"
            return result
        # The observed 0/absent values are non-informative, not 'not opened'.
        # Other values/expiries have no verified guest mapping yet.
        for field in ("user_guard_status", "guard_expired_time"):
            value = context.get(field)
            if value is not None and (type(value) is not int or value != 0):
                result["star_guard_badge_reason"] = "guard_fields_unverified"
                return result
    states = [displayed_badge(context, level) for context in (club, other)]
    for value, reason in states:
        if value is None:
            result["star_guard_badge_reason"] = reason
            return result
    if states[0][0] != states[1][0]:
        result["star_guard_badge_reason"] = "badge_disagreement"
        return result
    state = states[0][0]
    expected_fan_status = 2 if state == "dim" else 1
    if any(context["user_fans_club_status"] != expected_fan_status for context in (club, other)):
        result["star_guard_badge_reason"] = "fan_status_unverified"
        return result
    result.update(
        star_guard_badge=state == "lit",
        star_guard_badge_source="matching_profile_badges",
        star_guard_badge_reason={
            "lit": "matching_guard_badges",
            "dim": "matching_dim_guard_badges",
            "plain": "matching_plain_badges",
        }[state],
    )
    # Only expose the checked public image, dropping signed/query metadata.
    # UI loading failures use a neutral level fallback, never a forged badge.
    image = current_icon(club)
    result["badge_icon_url"] = public_image_url(image, image["uri"]) or ""
    # Slot 1 is decoration only. It does not participate in entitlement/state
    # inference; the current 6/5/4 slots above already established the result.
    lamp = mapping(mapping(mapping(club.get('badge')).get('icons')).get('1'))
    uri = lamp.get('uri')
    expected = rf'webcast/(?:fansclub_level_v6_(?:lightdown_)?|ranklist_fansclub_pop_super_badge_){level}\.png'
    if isinstance(uri, str) and re.fullmatch(expected, uri):
        result['lamp_icon_url'] = public_image_url(lamp, uri) or ''
    return result
