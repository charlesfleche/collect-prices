"""Read the structured data of a product page: JSON-LD, microdata and Open Graph.

Standard library only (``html.parser``, ``json``). The extractor never guesses: it
returns what the page declares, and the adapter decides whether it is enough.
"""

import json
from dataclasses import dataclass, field
from decimal import Decimal
from html.parser import HTMLParser
from typing import Any

_VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
     "track", "wbr"}
)  # fmt: skip


@dataclass
class MicrodataItem:
    type: str
    props: dict[str, list[Any]] = field(default_factory=dict)

    def first(self, name: str) -> Any:
        values = self.props.get(name)
        return values[0] if values else None


@dataclass
class PageData:
    json_ld: list[Any] = field(default_factory=list)
    json_ld_errors: int = 0
    microdata: list[MicrodataItem] = field(default_factory=list)
    meta: dict[str, list[str]] = field(default_factory=dict)  # og:*, product:* properties
    # Magento price amounts, grouped by price box: the data-product-id of the nearest
    # enclosing element (None outside any), then data-price-type ("finalPrice",
    # "oldPrice") -> amounts. A page has one box for the product and one for each
    # related product it shows.
    price_boxes: dict[str | None, dict[str, list[str]]] = field(default_factory=dict)


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.data = PageData()
        # Open elements: (tag, item opened by this element, property name waiting for text)
        self._stack: list[tuple[str, MicrodataItem | None, str | None]] = []
        self._items: list[MicrodataItem] = []
        self._text: list[list[str]] = []
        self._script: list[str] | None = None
        self._box_ids: list[tuple[int, str]] = []  # (stack depth, data-product-id)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "script" and values.get("type", "").lower() == "application/ld+json":
            self._script = []
        if tag == "meta" and "property" in values:
            self.data.meta.setdefault(values["property"].lower(), []).append(
                values.get("content", "").strip()
            )
        if "data-price-type" in values and "data-price-amount" in values:
            box = self._box_ids[-1][1] if self._box_ids else None
            types = self.data.price_boxes.setdefault(box, {})
            types.setdefault(values["data-price-type"], []).append(values["data-price-amount"])
        if "data-product-id" in values and tag not in _VOID:
            self._box_ids.append((len(self._stack), values["data-product-id"].strip()))

        itemprop = values.get("itemprop")
        new_item: MicrodataItem | None = None
        if "itemscope" in values:
            new_item = MicrodataItem(values.get("itemtype", ""))
            if itemprop and self._items:
                self._add(itemprop, new_item)
            else:
                self.data.microdata.append(new_item)
        waiting: str | None = None
        if itemprop and new_item is None and self._items:
            if "content" in values:
                self._add(itemprop, values["content"].strip())
            elif tag in {"link", "a"} and "href" in values:
                self._add(itemprop, values["href"].strip())
            elif tag not in _VOID:
                waiting = itemprop
                self._text.append([])
        if tag in _VOID:
            return
        self._stack.append((tag, new_item, waiting))
        if new_item is not None:
            self._items.append(new_item)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._script is not None:
            self._read_json_ld("".join(self._script))
            self._script = None
        if not any(open_tag == tag for open_tag, _, _ in self._stack):
            return  # a stray end tag
        while self._stack:
            open_tag, item, waiting = self._stack.pop()
            if self._box_ids and self._box_ids[-1][0] == len(self._stack):
                self._box_ids.pop()
            if waiting is not None:
                text = " ".join("".join(self._text.pop()).split())
                self._add(waiting, text)
            if item is not None:
                self._items.pop()
            if open_tag == tag:
                return

    def handle_data(self, data: str) -> None:
        if self._script is not None:
            self._script.append(data)
        for buffer in self._text:
            buffer.append(data)

    def _add(self, name: str, value: Any) -> None:
        if self._items:
            for prop in name.split():
                self._items[-1].props.setdefault(prop, []).append(value)

    def _read_json_ld(self, text: str) -> None:
        try:
            # parse_float keeps prices exact: 11.99, not 11.9900000000000002131628.
            self.data.json_ld.append(json.loads(text, parse_float=Decimal))
        except ValueError:
            self.data.json_ld_errors += 1


def extract(html: str) -> PageData:
    parser = _Extractor()
    parser.feed(html)
    parser.close()
    return parser.data


def json_ld_nodes(data: Any) -> list[dict[str, Any]]:
    """Every JSON object of a JSON-LD document, through lists and ``@graph``."""
    nodes: list[dict[str, Any]] = []
    stack = [data]
    while stack:
        value = stack.pop()
        if isinstance(value, list):
            stack.extend(reversed(value))
        elif isinstance(value, dict):
            nodes.append(value)
            if "@graph" in value:
                stack.append(value["@graph"])
    return nodes


def has_type(node: dict[str, Any], name: str) -> bool:
    types = node.get("@type")
    types = types if isinstance(types, list) else [types]
    # "https://schema.org/Product", "Product" or a compact "schema:Product" (review m3 N4)
    return any(
        isinstance(t, str) and t.rsplit("/", 1)[-1].rsplit(":", 1)[-1] == name for t in types
    )
