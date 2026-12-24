"""Suggest new CSS selectors for fields that broke after a site redesign.

The idea: ScrapeGuard already knows what correct data looked like, because it
stored the last healthy run. When a field (say `company`) suddenly comes back
empty, those known-good values usually still appear on the page; they just
moved to a different element. So we search a snapshot of the new page for
elements whose text (or attribute) equals values from the last good run, and
turn the best-supported match into a selector such as `span.employer-name`.

No AI model and no guessing: every suggestion comes with how many known
values it matched, so a person can judge it before changing their scraper.
Standard library only.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
SKIP_TAGS = {"script", "style", "noscript", "template", "head"}
SKIP_ATTRS = {"class", "id", "style", "href", "src"}  # href/src hold URLs, handled as plain attributes below
MIN_MATCHES = 2


def norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text)).strip().lower()


@dataclass
class Element:
    tag: str
    classes: list[str]
    attrs: dict[str, str]
    parent: "Element | None"
    children: list["Element"] = field(default_factory=list)
    text_parts: list[str] = field(default_factory=list)

    def text(self) -> str:
        return norm(" ".join([*self.text_parts, *(child.text() for child in self.children)]))


class TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("root", [], {}, None)
        self.current = self.root
        self.elements: list[Element] = []
        self.skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skip_depth or tag in SKIP_TAGS:
            if tag not in VOID_TAGS:
                self.skip_depth += 1
            return
        values = {name: value or "" for name, value in attrs}
        element = Element(tag, values.get("class", "").split(), values, self.current)
        self.current.children.append(element)
        self.elements.append(element)
        if tag not in VOID_TAGS:
            self.current = element

    def handle_endtag(self, tag: str) -> None:
        if self.skip_depth:
            self.skip_depth -= 1
            return
        node = self.current
        while node.parent is not None and node.tag != tag:  # tolerate unclosed tags
            node = node.parent
        if node.parent is not None:
            self.current = node.parent

    def handle_data(self, data: str) -> None:
        if not self.skip_depth and data.strip():
            self.current.text_parts.append(data)


def parse(html: str) -> list[Element]:
    builder = TreeBuilder()
    builder.feed(html)
    builder.close()
    return builder.elements


def own_selectors(element: Element) -> list[str]:
    selectors = []
    if element.attrs.get("id") and not re.search(r"\d", element.attrs["id"]):
        selectors.append(f"{element.tag}#{element.attrs['id']}")
    selectors += [f"{element.tag}.{cls}" for cls in element.classes if re.fullmatch(r"[A-Za-z_][\w-]*", cls)]
    return selectors


def text_selectors(element: Element) -> list[str]:
    """Selectors for an element; for a bare tag like <a>, anchor it on its parent ("h2.title a")."""
    own = own_selectors(element)
    if own or element.parent is None:
        return own
    return [f"{parent} {element.tag}" for parent in own_selectors(element.parent)]


def matches(element: Element, selector: str) -> bool:
    if " " in selector:
        parent_selector, tag = selector.rsplit(" ", 1)
        return element.tag == tag and element.parent is not None and matches(element.parent, parent_selector)
    if "#" in selector:
        tag, ident = selector.split("#", 1)
        return element.tag == tag and element.attrs.get("id") == ident
    tag, cls = selector.split(".", 1)
    return element.tag == tag and cls in element.classes


def extract(element: Element, selector: str) -> str:
    if "::attr(" in selector:
        return norm(element.attrs.get(selector.split("::attr(")[1].rstrip(")"), ""))
    return element.text()


def selects(element: Element, selector: str) -> bool:
    base = selector.split("::")[0]
    if base.endswith("]"):
        tag, attr = base[: base.index("[")], base[base.index("[") + 1 : -1]
        return element.tag == tag and attr in element.attrs
    return matches(element, base)


def suggest_selectors(pages: list[str], known_values: dict[str, list[Any]]) -> dict[str, dict[str, Any] | None]:
    """For each field, the best new selector found in `pages`, or None.

    known_values maps a field name to values it had in the last healthy run.
    """
    elements = [element for html in pages for element in parse(html)]
    results: dict[str, dict[str, Any] | None] = {}
    for name, raw_values in known_values.items():
        originals = {norm(value): str(value).strip() for value in raw_values if value not in (None, "") and len(norm(value)) >= 2}
        values = set(originals)
        if not values:
            results[name] = None
            continue

        # candidate selector -> set of known values it produced
        support: dict[str, set[str]] = defaultdict(set)
        for element in elements:
            text = element.text()
            # Prefer the innermost element: skip if a child carries the same text.
            if text in values and not any(child.text() == text for child in element.children):
                for selector in text_selectors(element):
                    support[f"{selector}::text"].add(text)
            for attr, value in element.attrs.items():
                if attr not in SKIP_ATTRS and norm(value) in values:
                    support[f"{element.tag}[{attr}]::attr({attr})"].add(norm(value))

        best = None
        for selector, matched in support.items():
            if len(matched) < MIN_MATCHES:
                continue
            selected = [element for element in elements if selects(element, selector)]
            hits = sum(1 for element in selected if extract(element, selector) in values)
            precision = hits / len(selected) if selected else 0
            score = (len(matched), precision)
            if best is None or score > best[0]:
                best = (score, selector, matched, len(selected), hits)

        if best is None:
            results[name] = None
            continue
        (distinct, precision), selector, matched, total, hits = best
        results[name] = {
            "selector": selector,
            "matched_known_values": distinct,
            "elements_matching_known_values": hits,
            "elements_with_selector": total,
            "confidence": "high" if distinct >= 3 and precision >= 0.8 else "medium" if precision >= 0.5 else "low",
            "examples": [originals[value] for value in sorted(matched)[:3]],
        }
    return results
