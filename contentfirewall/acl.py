"""Unified ACL-indexed Filtering Rules normalization, hashing, and first-match-wins evaluation.

Consolidates feed personalization and alerting into one ordered rule table:
  - action == "allow": show article in feed, do not send an alert
  - action == "deny":  hide article from feed AND suppress alerts immediately
  - action == "alert": show article in feed AND generate an alert (inbox + channels)

A terminal Default Rule (defaultRuleAction: "allow" | "deny" | "alert", default "allow")
handles any article that does not match an explicit higher-priority rule.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

VALID_ACTIONS = ("allow", "deny", "alert")
VALID_CHANNELS = ("fcm", "webhook")
MAX_FILTERING_RULES = 20
DEFAULT_RULE_THRESHOLD = 0.75
DEFAULT_RULE_ACTION = "allow"
DEFAULT_RULE_ID = "default"
_RULE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")

# Backwards-compatible alias
MAX_ALERT_RULES = MAX_FILTERING_RULES


def _default_rule_id(priority: int, action: str, prompt: str) -> str:
    raw = f"{priority}|{action}|{prompt.strip().lower()}"
    return "rule_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]


def normalize_default_rule_action(raw: object) -> str:
    """Validate and normalize the terminal default rule action (defaults to 'allow')."""
    if raw is None or raw == "":
        return DEFAULT_RULE_ACTION
    action = str(raw).strip().lower()
    if action not in VALID_ACTIONS:
        raise ValueError(
            f"Invalid defaultRuleAction '{action}'. Expected one of: {', '.join(VALID_ACTIONS)}"
        )
    return action


def default_rule_descriptor(default_action: str) -> dict[str, Any]:
    """Return a rule-like descriptor representing the terminal catch-all default rule."""
    action = normalize_default_rule_action(default_action)
    return {
        "id": DEFAULT_RULE_ID,
        "priority": None,
        "name": "Default rule",
        "action": action,
        "prompt": "",
        "enabled": True,
        "feeds": [],
        "threshold": 0.0,
        "channels": list(VALID_CHANNELS) if action == "alert" else [],
        "isDefault": True,
    }


def normalize_filtering_rules(
    raw_rules: object,
    *,
    legacy_alert_mode: bool = False,
) -> list[dict[str, Any]]:
    """Validate, normalize, and sort user-defined ACL filtering rules by ascending priority.

    When legacy_alert_mode=True, legacy alert-only actions are mapped into unified actions:
      - legacy "allow" -> "alert" (channels preserved/defaulted)
      - legacy "inbox" -> "alert" (channels=[], inbox-only)
      - legacy "deny"  -> "deny"
    """
    if raw_rules is None:
        return []
    if not isinstance(raw_rules, list):
        raise ValueError("filteringRules must be a list")

    cleaned: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_rules):
        if not isinstance(item, dict):
            raise ValueError("Each filtering rule must be a JSON object")

        raw_priority = item.get("priority", (idx + 1) * 10)
        try:
            priority = max(1, min(9999, int(raw_priority)))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid rule priority: {raw_priority}") from exc

        raw_action = str(item.get("action") or "allow").strip().lower()
        legacy_inbox = False
        if legacy_alert_mode:
            if raw_action == "allow":
                action = "alert"
            elif raw_action == "inbox":
                action = "alert"
                legacy_inbox = True
            elif raw_action in ("deny", "alert"):
                action = raw_action
            else:
                raise ValueError(
                    f"Invalid rule action '{raw_action}'. Expected one of: {', '.join(VALID_ACTIONS)}"
                )
        else:
            if raw_action == "inbox":
                action = "alert"
                legacy_inbox = True
            elif raw_action in VALID_ACTIONS:
                action = raw_action
            else:
                raise ValueError(
                    f"Invalid rule action '{raw_action}'. Expected one of: {', '.join(VALID_ACTIONS)}"
                )

        prompt = str(item.get("prompt") or "").strip()[:500]
        if not prompt:
            raise ValueError("Each filtering rule must include a non-empty prompt")

        name = str(item.get("name") or "").strip()[:80] or f"Rule #{priority}"
        enabled = bool(item.get("enabled", True))

        raw_feeds = item.get("feeds")
        feeds: list[str] = []
        if isinstance(raw_feeds, list):
            feeds = list(dict.fromkeys(str(f).strip() for f in raw_feeds if str(f).strip()))

        raw_threshold = item.get("threshold", DEFAULT_RULE_THRESHOLD)
        try:
            threshold = round(max(0.1, min(0.99, float(raw_threshold))), 2)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid rule threshold: {raw_threshold}") from exc

        raw_channels = item.get("channels")
        if action == "alert":
            if legacy_inbox:
                channels = []
            elif isinstance(raw_channels, list):
                channels = [
                    c
                    for c in dict.fromkeys(str(x).strip().lower() for x in raw_channels)
                    if c in VALID_CHANNELS
                ]
                if not channels and raw_channels:
                    channels = list(VALID_CHANNELS)
                elif len(raw_channels) == 0 and "channels" in item:
                    # Explicit empty list preserves inbox-only alert rule if requested
                    channels = []
                elif not channels:
                    channels = list(VALID_CHANNELS)
            else:
                channels = list(VALID_CHANNELS)
        else:
            channels = []

        raw_id = str(item.get("id") or "").strip()
        rule_id = raw_id if _RULE_ID_RE.match(raw_id) else _default_rule_id(priority, action, prompt)
        if rule_id in seen_ids or rule_id == DEFAULT_RULE_ID:
            rule_id = _default_rule_id(priority + idx + 1, action, f"{prompt}|{idx}")
        seen_ids.add(rule_id)

        cleaned.append(
            {
                "id": rule_id,
                "priority": priority,
                "name": name,
                "action": action,
                "prompt": prompt,
                "enabled": enabled,
                "feeds": feeds,
                "threshold": threshold,
                "channels": channels,
            }
        )
        if len(cleaned) >= MAX_FILTERING_RULES:
            break

    cleaned.sort(key=lambda r: (r["priority"], r["id"]))
    return cleaned


def migrate_legacy_preferences(
    prefs: dict[str, Any],
    *,
    default_threshold: float = DEFAULT_RULE_THRESHOLD,
) -> tuple[list[dict[str, Any]], str]:
    """Synthesize (filteringRules, defaultRuleAction) from legacy personalization + alert fields."""
    rules: list[dict[str, Any]] = []
    clamped_thresh = round(max(0.1, min(0.99, float(default_threshold))), 2)

    if prefs.get("alertsEnabled"):
        raw_alert_rules = prefs.get("alertRules")
        if isinstance(raw_alert_rules, list) and len(raw_alert_rules) > 0:
            try:
                rules.extend(normalize_filtering_rules(raw_alert_rules, legacy_alert_mode=True))
            except ValueError:
                pass
        else:
            legacy_alert = str(prefs.get("alertPrompt") or "").strip()
            if legacy_alert:
                rules.append(
                    {
                        "id": "legacy_alert",
                        "priority": 100,
                        "name": "Alert rule",
                        "action": "alert",
                        "prompt": legacy_alert[:500],
                        "enabled": True,
                        "feeds": [],
                        "threshold": clamped_thresh,
                        "channels": list(VALID_CHANNELS),
                    }
                )

    default_action = DEFAULT_RULE_ACTION
    if prefs.get("personalizationEnabled"):
        p_prompt = str(prefs.get("personalizationPrompt") or "").strip()
        if p_prompt:
            next_priority = min(9999, max((r["priority"] for r in rules), default=100) + 100)
            rules.append(
                {
                    "id": "legacy_personalization",
                    "priority": next_priority,
                    "name": "Personalization",
                    "action": "allow",
                    "prompt": p_prompt[:500],
                    "enabled": True,
                    "feeds": [],
                    "threshold": clamped_thresh,
                    "channels": [],
                }
            )
            default_action = "deny"

    rules.sort(key=lambda r: (r["priority"], r["id"]))
    return rules[:MAX_FILTERING_RULES], default_action


def effective_filtering_policy(
    prefs: dict[str, Any],
    *,
    default_threshold: float = DEFAULT_RULE_THRESHOLD,
    include_disabled: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """Return (rules, default_action) for a user's preferences, migrating legacy fields if needed."""
    has_unified_rules = isinstance(prefs.get("filteringRules"), list) and len(prefs.get("filteringRules") or []) > 0
    explicit_default = prefs.get("defaultRuleAction")
    has_explicit_default = isinstance(explicit_default, str) and explicit_default.strip() != ""

    # Use unified schema if filteringRules are present, or if defaultRuleAction is explicitly set
    # and no unmigrated legacy prompts are active.
    has_legacy_active = bool(
        (prefs.get("alertsEnabled") and (prefs.get("alertRules") or str(prefs.get("alertPrompt") or "").strip()))
        or (prefs.get("personalizationEnabled") and str(prefs.get("personalizationPrompt") or "").strip())
    )

    if has_unified_rules or (has_explicit_default and not has_legacy_active):
        try:
            normalized = normalize_filtering_rules(prefs.get("filteringRules") or [])
        except ValueError:
            normalized = []
        try:
            default_action = normalize_default_rule_action(explicit_default)
        except ValueError:
            default_action = DEFAULT_RULE_ACTION
        rules = normalized if include_disabled else [r for r in normalized if r.get("enabled", True)]
        return rules, default_action

    migrated_rules, migrated_default = migrate_legacy_preferences(prefs, default_threshold=default_threshold)
    if has_explicit_default:
        try:
            migrated_default = normalize_default_rule_action(explicit_default)
        except ValueError:
            pass
    rules = migrated_rules if include_disabled else [r for r in migrated_rules if r.get("enabled", True)]
    return rules, migrated_default


def has_alert_rules(rules: list[dict[str, Any]], default_action: str = DEFAULT_RULE_ACTION) -> bool:
    """Return True if the policy can generate any alerts (at least one enabled alert rule or default=alert)."""
    if normalize_default_rule_action(default_action) == "alert":
        return True
    return any(r.get("enabled", True) and str(r.get("action", "")).lower() == "alert" for r in rules)


def compute_policy_hash(
    rules: list[dict[str, Any]],
    default_action: str = DEFAULT_RULE_ACTION,
) -> str:
    """Compute a deterministic hash representing the ordered active ACL policy + default action."""
    canonical = {
        "defaultAction": normalize_default_rule_action(default_action),
        "rules": [
            {
                "priority": int(r.get("priority", 100)),
                "action": str(r.get("action", "allow")).lower(),
                "prompt": str(r.get("prompt", "")).strip().lower(),
                "feeds": sorted(str(f) for f in (r.get("feeds") or [])),
                "threshold": round(float(r.get("threshold", DEFAULT_RULE_THRESHOLD)), 2),
                "channels": sorted(str(c) for c in (r.get("channels") or [])),
            }
            for r in sorted(rules, key=lambda item: (int(item.get("priority", 100)), str(item.get("id", ""))))
            if r.get("enabled", True)
        ],
    }
    serialized = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]


def rule_matches_feed_urls(
    rule: dict[str, Any],
    article_feed_urls: set[str],
    feed_id_to_url: dict[str, str],
) -> bool:
    """Return True if an ACL rule applies to an article from article_feed_urls."""
    scoped_feeds = rule.get("feeds") or []
    if not scoped_feeds or not article_feed_urls:
        return True
    allowed_urls = {feed_id_to_url.get(fid, fid) for fid in scoped_feeds}
    return bool(allowed_urls & article_feed_urls)


def evaluate_filtering_acl(
    rules: list[dict[str, Any]],
    scores_by_rule_id: dict[str, dict[str, Any]],
    *,
    default_action: str = DEFAULT_RULE_ACTION,
    inbox_threshold: float | None = None,
) -> dict[str, Any]:
    """Evaluate ordered ACL filtering rules using first-match-wins semantics + terminal default rule.

    Returns a verdict dict containing:
      - action: "allow" | "deny" | "alert"
      - showInFeed: bool (True for allow/alert, False for deny)
      - shouldAlert: bool (True only for alert)
      - matched: bool (alias for shouldAlert for alert-pipeline ergonomics)
      - deliveryTier: "push" | "inbox_only" | "ignore"
      - suppressedByDeny: bool
      - rule: winning rule dict (or default_rule_descriptor when default rule applies)
      - matchedDefault: bool
      - channels: list[str]
      - matchProbability: float
      - urgency: str
      - urgencyScore: float | None
    """
    resolved_default = normalize_default_rule_action(default_action)
    ordered = sorted(
        (r for r in rules if r.get("enabled", True)),
        key=lambda r: (int(r.get("priority", 100)), str(r.get("id", ""))),
    )

    borderline_alert: dict[str, Any] | None = None
    best_prob = 0.0
    best_urgency = "low"

    for rule in ordered:
        rid = str(rule["id"])
        score = scores_by_rule_id.get(rid)
        if not score:
            continue
        prob = float(score.get("matchProbability", 0.0))
        urg = str(score.get("urgency") or "medium")
        urg_score = score.get("urgencyScore")
        if prob > best_prob:
            best_prob = prob
            best_urgency = urg

        threshold = float(rule.get("threshold", DEFAULT_RULE_THRESHOLD))
        action = str(rule.get("action") or "allow").lower()

        if prob >= threshold:
            if action == "deny":
                return {
                    "action": "deny",
                    "showInFeed": False,
                    "shouldAlert": False,
                    "matched": False,
                    "deliveryTier": "ignore",
                    "suppressedByDeny": True,
                    "rule": rule,
                    "matchedDefault": False,
                    "channels": [],
                    "matchProbability": prob,
                    "urgency": urg,
                    "urgencyScore": urg_score,
                }
            if action == "allow":
                return {
                    "action": "allow",
                    "showInFeed": True,
                    "shouldAlert": False,
                    "matched": False,
                    "deliveryTier": "ignore",
                    "suppressedByDeny": False,
                    "rule": rule,
                    "matchedDefault": False,
                    "channels": [],
                    "matchProbability": prob,
                    "urgency": urg,
                    "urgencyScore": urg_score,
                }
            # action == "alert"
            rule_channels = list(rule.get("channels") or [])
            tier = "push" if rule_channels else "inbox_only"
            return {
                "action": "alert",
                "showInFeed": True,
                "shouldAlert": True,
                "matched": True,
                "deliveryTier": tier,
                "suppressedByDeny": False,
                "rule": rule,
                "matchedDefault": False,
                "channels": rule_channels,
                "matchProbability": prob,
                "urgency": urg,
                "urgencyScore": urg_score,
            }

        if (
            inbox_threshold is not None
            and action == "alert"
            and borderline_alert is None
            and prob >= inbox_threshold
        ):
            borderline_alert = {
                "action": "alert",
                "showInFeed": True,
                "shouldAlert": True,
                "matched": True,
                "deliveryTier": "inbox_only",
                "suppressedByDeny": False,
                "rule": rule,
                "matchedDefault": False,
                "channels": [],
                "matchProbability": prob,
                "urgency": urg,
                "urgencyScore": urg_score,
            }

    if borderline_alert is not None and resolved_default != "alert":
        return borderline_alert

    # Terminal catch-all Default Rule
    def_rule = default_rule_descriptor(resolved_default)
    if resolved_default == "alert":
        return {
            "action": "alert",
            "showInFeed": True,
            "shouldAlert": True,
            "matched": True,
            "deliveryTier": "push",
            "suppressedByDeny": False,
            "rule": def_rule,
            "matchedDefault": True,
            "channels": list(VALID_CHANNELS),
            "matchProbability": 1.0,
            "urgency": best_urgency if best_prob > 0 else "medium",
            "urgencyScore": None,
        }
    if resolved_default == "allow":
        return {
            "action": "allow",
            "showInFeed": True,
            "shouldAlert": False,
            "matched": False,
            "deliveryTier": "ignore",
            "suppressedByDeny": False,
            "rule": def_rule,
            "matchedDefault": True,
            "channels": [],
            "matchProbability": best_prob,
            "urgency": best_urgency,
            "urgencyScore": None,
        }
    # resolved_default == "deny"
    return {
        "action": "deny",
        "showInFeed": False,
        "shouldAlert": False,
        "matched": False,
        "deliveryTier": "ignore",
        "suppressedByDeny": False,
        "rule": def_rule,
        "matchedDefault": True,
        "channels": [],
        "matchProbability": best_prob,
        "urgency": best_urgency,
        "urgencyScore": None,
    }


# ---------------------------------------------------------------------------
# Backwards-compatible aliases for legacy callers
# ---------------------------------------------------------------------------

def normalize_alert_rules(raw_rules: object) -> list[dict[str, Any]]:
    return normalize_filtering_rules(raw_rules, legacy_alert_mode=True)


def effective_alert_rules(
    prefs: dict[str, Any],
    default_threshold: float = DEFAULT_RULE_THRESHOLD,
) -> list[dict[str, Any]]:
    rules, default_action = effective_filtering_policy(prefs, default_threshold=default_threshold)
    if not has_alert_rules(rules, default_action):
        return []
    return rules


def compute_rules_hash(
    rules: list[dict[str, Any]],
    default_action: str = DEFAULT_RULE_ACTION,
) -> str:
    return compute_policy_hash(rules, default_action=default_action)


def evaluate_acl(
    rules: list[dict[str, Any]],
    scores_by_rule_id: dict[str, dict[str, Any]],
    *,
    default_action: str = "deny",
    inbox_threshold: float = 0.55,
) -> dict[str, Any]:
    return evaluate_filtering_acl(
        rules,
        scores_by_rule_id,
        default_action=default_action,
        inbox_threshold=inbox_threshold,
    )
