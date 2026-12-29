"""Size names. An order may use letters (S, M, 2XL), numbers (41, 42, 41.5) or any other short text, three, four or more sizes.
Files spell the same size in different ways ("m", " M ", "Size M"; 41, "41", "41.0"; "XXL", "2XL"), so sizes are compared by size_key().
The name shown and written to the result file is the one used in the `order` of the file. A number is never matched with a letter: 41 and M have no fixed relation.
web/src/sizes.ts is the same code for the page; tests/size_cases.json is checked against both."""

from __future__ import annotations
import re, unicodedata

MAX_SIZES, MAX_LEN = 12, 24
_WORDS = {
    "small": "S",
    "medium": "M",
    "large": "L",
    "xsmall": "1XS",
    "extrasmall": "1XS",
    "xlarge": "1XL",
    "extralarge": "1XL",
    "xxlarge": "2XL",
    "xxxlarge": "3XL",
}


class SizeError(ValueError):
    """The size names of an order cannot be understood; the message is for the user."""


def size_name(x) -> str:
    """The name as shown: 41 and 41.0 (JSON numbers) -> "41"; text without the spaces around it."""
    if isinstance(x, bool) or x is None:
        raise SizeError("Tên cỡ phải là chữ hoặc số.")
    if isinstance(x, float) and x.is_integer():
        x = int(x)
    s = " ".join(unicodedata.normalize("NFC", str(x)).split())
    if not s:
        raise SizeError("Tên cỡ đang để trống.")
    if len(s) > MAX_LEN:
        raise SizeError(f"Tên cỡ «{s[:MAX_LEN]}...» dài quá {MAX_LEN} ký tự.")
    if any(unicodedata.category(c)[0] == "C" for c in s):
        raise SizeError("Tên cỡ có ký tự không đọc được.")
    return s


def size_key(x) -> str:
    """Equal for two spellings of one size."""
    s = unicodedata.normalize("NFKC", size_name(x)).lower()
    s = re.sub(r"^(?:size|sz|cỡ)[\s.:_-]*(?=\S)", "", s)
    if re.fullmatch(r"\d+(?:[.,]\d+)?", s):
        a, _, b = s.replace(",", ".").partition(".")
        b = b.rstrip("0")
        return (a.lstrip("0") or "0") + ("." + b if b else "")
    t = re.sub(r"[\s._-]", "", s)
    if t in _WORDS:
        return _WORDS[t]
    if m := re.fullmatch(r"(x+)([sl])", t):
        return f"{len(m[1])}X{m[2].upper()}"
    if m := re.fullmatch(r"([1-9])x([sl])", t):
        return f"{m[1]}X{m[2].upper()}"
    return t.upper() if t in ("s", "m", "l") else s


def sort_key(x):
    """Letters from small to large, then numbers ascending, then other names (digits inside them compared as numbers)."""
    k = size_key(x)
    if k in ("S", "M", "L"):
        return (0, "SML".index(k), ())
    if m := re.fullmatch(r"(\d)X([SL])", k):
        return (0, -int(m[1]) if m[2] == "S" else 2 + int(m[1]), ())
    if re.fullmatch(r"\d+(\.\d+)?", k):
        return (1, float(k), ())
    return (2, 0, tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.findall(r"\d+|\D+", k)))


def sort_sizes(names) -> list:
    return sorted(names, key=sort_key)


def unify(raw: dict) -> dict:
    """The exam input with one name per size everywhere: the pieces get the name used in `order`. Sizes that only the pieces have keep their first spelling."""
    names, order = {}, {}
    for k, q in raw["order"].items():
        n = size_name(k)
        key = size_key(n)
        if key in names:
            raise SizeError(
                f"Đơn hàng ghi cỡ «{names[key]}» và «{n}» như hai cỡ, nhưng đây là hai cách ghi của cùng một cỡ. Hãy gộp lại thành một."
            )
        names[key] = n
        order[n] = q
    if sum(1 for q in order.values() if q) > MAX_SIZES:
        raise SizeError(f"Đơn hàng có {sum(1 for q in order.values() if q)} cỡ, nhiều quá. Tối đa {MAX_SIZES} cỡ.")
    pieces = [{**p, "size": names.setdefault(size_key(p["size"]), size_name(p["size"]))} for p in raw["pieces"]]
    return {**raw, "order": {n: order[n] for n in sort_sizes(order)}, "pieces": pieces}
