"""robots.txt rules as RFC 9309 defines them.

The standard library's robotparser applies the first rule that matches,
which reads some real files the wrong way round: the Bank of Korea's file
says "Disallow: /" then "Allow: /eng/", which RFC 9309 resolves by the
longest matching rule (so /eng/ pages are allowed). This parser follows the
RFC: the group whose user-agent names this product (else the "*" group), the
longest matching path pattern wins, and allow wins a tie.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True)
class Rule:
    allow: bool
    pattern: str

    def matches(self, path: str) -> bool:
        return _compile(self.pattern).match(path) is not None


_CACHE: dict[str, re.Pattern] = {}


def _compile(pattern: str) -> re.Pattern:
    compiled = _CACHE.get(pattern)
    if compiled is None:
        anchored = pattern.endswith("$")
        body = pattern[:-1] if anchored else pattern
        regex = ".*".join(re.escape(part) for part in body.split("*"))
        compiled = re.compile(regex + ("$" if anchored else ""), re.S)
        _CACHE[pattern] = compiled
    return compiled


def _normalise(path: str) -> str:
    # Compare decoded octets, keeping an encoded slash distinct from a slash.
    return unquote(path.replace("%2F", "%252F").replace("%2f", "%252f"))


class RobotsTxt:
    def __init__(self, text: str, product: str):
        self.product = product.casefold()
        self.rules = self._parse(text)

    def _parse(self, text: str) -> list[Rule]:
        groups: list[tuple[list[str], list[Rule]]] = []
        agents: list[str] = []
        rules: list[Rule] = []
        in_rules = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            key = key.strip().lower()
            value = value.strip()
            if key in ("user-agent", "useragent"):
                if in_rules:
                    groups.append((agents, rules))
                    agents, rules, in_rules = [], [], False
                agents.append(value.split("/")[0].strip().casefold())
            elif key in ("allow", "disallow"):
                if not agents:
                    continue  # rules before any user-agent line belong to no group
                in_rules = True
                if value:  # an empty Disallow allows everything: no rule to keep
                    rules.append(Rule(key == "allow", _normalise(value)))
        if agents:
            groups.append((agents, rules))
        own = [r for names, rs in groups if self.product in names for r in rs]
        if any(self.product in names for names, _ in groups):
            return own
        return [r for names, rs in groups if "*" in names for r in rs]

    def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        path = parts.path or "/"
        if path == "/robots.txt":
            return True
        if parts.query:
            path += "?" + parts.query
        path = _normalise(path)
        best: Rule | None = None
        for rule in self.rules:
            if not rule.matches(path):
                continue
            if best is None or len(rule.pattern) > len(best.pattern) or (
                len(rule.pattern) == len(best.pattern) and rule.allow and not best.allow
            ):
                best = rule
        return best is None or best.allow
