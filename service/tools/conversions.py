"""Arithmetic and unit conversion, computed rather than generated.

WHY THESE ARE TOOLS AND NOT JUST THE MODEL ANSWERING
----------------------------------------------------
The 2026-08-18 diagnosis put it plainly: with no conversion or calculator tool,
"what's 20% of X" either went to `run_shell` (a calculator via bash) or came
straight out of the model's own arithmetic — "the exact 'confidently wrong
number' failure mode the whole tool-based design exists to avoid elsewhere."

A wrong number is the worst kind of wrong answer, because nothing about it looks
wrong. Every other tool in this registry exists to stop the model inventing
facts; arithmetic deserves the same treatment, and it is the cheapest possible
case to get exactly right.

SAFETY OF `calculate`
---------------------
The expression is parsed with `ast` and walked node by node against an
allow-list. It is NOT `eval`. `eval` on model-generated text is arbitrary code
execution with extra steps — `__import__('os').system(...)` is a valid Python
expression — and no amount of regex pre-filtering makes that safe. Only literal
numbers, the arithmetic operators, and a fixed set of math functions can appear;
anything else is a parse-time refusal, before evaluation.
"""
from __future__ import annotations

import ast
import math
import operator
import re

from service import region
from service.tools.registry import register

# --------------------------------------------------------------------------
# calculate
# --------------------------------------------------------------------------
_BINOPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}

_FUNCS = {
    "sqrt": math.sqrt, "abs": abs, "round": round, "floor": math.floor,
    "ceil": math.ceil, "log": math.log, "log10": math.log10, "log2": math.log2,
    "exp": math.exp, "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "min": min, "max": max, "sum": sum,
}   # "pow" is added below, behind the same size bounds as **
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}

# Exponentiation is the one operator here that can burn CPU and memory without
# any large-looking input: 9**9**9 is three characters of "work" and an
# effectively unbounded integer. Bound the operands rather than the result,
# because by the time there is a result it is already too late.
_MAX_POW_BASE = 1e6
_MAX_POW_EXP = 1000
# pow(base, exp, mod) never grows past the modulus, but its time grows with the
# size of all three, and it is one C call that holds the GIL.
_MAX_MOD_POW_BITS = 4096
_MAX_LIST_ITEMS = 1000


class _BadExpression(ValueError):
    pass


def _real_pow(base, exp):
    """base ** exp, never a complex number. Python gives a negative base to a
    fractional power its complex principal root: "(-27)^(1/3)" came back as
    '(1.5000000000000004+2.598076211353316j)'. An odd root (exp = 1/3, -1/5, ...)
    has one real answer, the one people mean; any other such power is refused."""
    value = pow(base, exp)
    if not isinstance(value, complex):
        return value
    n = 1 / exp
    if math.isfinite(n) and abs(n - round(n)) < 1e-9 and round(n) % 2 == 1:
        return -pow(-base, exp)
    raise _BadExpression("a negative number to that power has no real result")


def _bounded_pow(*args):
    """pow() with the same operand bounds as `**`; the raw builtin is one
    uninterruptible C call, so pow(7, 10**9) would stall the whole service."""
    if len(args) == 2:
        base, exp = args
        if abs(base) > _MAX_POW_BASE or abs(exp) > _MAX_POW_EXP:
            raise _BadExpression("that power is too large to compute")
        return _real_pow(base, exp)
    if len(args) == 3:
        base, exp, mod = args
        if not all(isinstance(v, int) for v in args):
            raise _BadExpression("pow with a modulus needs whole numbers")
        if mod == 0:
            raise _BadExpression("division by zero")
        if max(abs(base), abs(exp), abs(mod)).bit_length() > _MAX_MOD_POW_BITS:
            raise _BadExpression("that power is too large to compute")
        return pow(base, exp, mod)
    raise _BadExpression("pow takes two numbers (or three with a modulus)")


_FUNCS["pow"] = _bounded_pow


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise _BadExpression(f"{node.value!r} is not a number")
        return node.value
    if isinstance(node, ast.BinOp):
        op = _BINOPS.get(type(node.op))
        if op is None:
            raise _BadExpression("that operator isn't allowed")
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(left, list) or isinstance(right, list):
            # [1] * 1000000000 allocates before any size check could run.
            raise _BadExpression("lists can't be used in arithmetic")
        if isinstance(node.op, ast.Pow):
            if abs(left) > _MAX_POW_BASE or abs(right) > _MAX_POW_EXP:
                raise _BadExpression("that power is too large to compute")
            return _real_pow(left, right)
        if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
            raise _BadExpression("division by zero")
        return op(left, right)
    if isinstance(node, ast.UnaryOp):
        op = _UNARY.get(type(node.op))
        if op is None:
            raise _BadExpression("that operator isn't allowed")
        operand = _eval(node.operand)
        if isinstance(operand, list):
            raise _BadExpression("lists can't be used in arithmetic")
        return op(operand)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCS:
            name = getattr(node.func, "id", "that function")
            raise _BadExpression(f"{name} isn't available")
        if node.keywords:
            raise _BadExpression("keyword arguments aren't supported")
        return _FUNCS[node.func.id](*(_eval(a) for a in node.args))
    if isinstance(node, ast.Name):
        if node.id in _CONSTS:
            return _CONSTS[node.id]
        raise _BadExpression(f"{node.id!r} isn't a known constant")
    if isinstance(node, (ast.List, ast.Tuple)):
        if len(node.elts) > _MAX_LIST_ITEMS:
            raise _BadExpression("that list is too long")
        items = [_eval(e) for e in node.elts]
        if any(isinstance(i, list) for i in items):
            raise _BadExpression("nested lists aren't supported")
        return items  # type: ignore[return-value]
    raise _BadExpression("that isn't a plain arithmetic expression")


def _strip_thousands(expr: str) -> str:
    """Remove thousands separators ("1,200" -> "1200") except where the comma
    separates list items or call arguments (sum([1,200]), max(1,200))."""
    out: list[str] = []
    stack: list[bool] = []   # True = brackets whose commas separate items
    i, n = 0, len(expr)
    while i < n:
        ch = expr[i]
        if ch == "[":
            stack.append(True)
        elif ch == "(":
            j = len(out) - 1
            while j >= 0 and out[j] == " ":
                j -= 1
            stack.append(j >= 0 and (out[j].isalnum() or out[j] == "_"))
        elif ch in ")]":
            if stack:
                stack.pop()
        elif ch == "," and not (stack and stack[-1]):
            if (out and out[-1].isdigit() and expr[i + 1:i + 4].isdigit()
                    and len(expr[i + 1:i + 4]) == 3
                    and not expr[i + 4:i + 5].isalnum()):
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _decimal_commas(expr: str) -> str:
    """"3,5 * 2" is three and a half times two where a comma is the decimal mark. Only a
    comma between digits, with one or two after it, outside any brackets (list items and
    call arguments keep theirs), and only when the whole expression has no other comma
    and no decimal point: "1,2,3" stays a list."""
    if (expr.count(",") != 1 or "." in expr or "(" in expr or "[" in expr
            or not re.search(r"[-+*/%]", expr)):
        return expr
    return re.sub(r"(?<=\d),(?=\d{1,2}(?!\d))", ".", expr)


def _tidy(value: float) -> str:
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value)
        if abs(value - round(value)) < 1e-12 and abs(value) < 1e15:
            return f"{int(round(value)):,}"
        if value != 0 and round(value, 10) == 0:
            # Too small for ten decimals: keep significant digits, not "0".
            return f"{value:.6g}"
        text = f"{round(value, 10):,}"
        if "e" in text:
            # Exponent form: stripping zeros would eat the exponent's digits
            # ("1e+20" -> "1e+2"), and the rounding has already cut digits.
            return f"{value:.10g}"
        return text.rstrip("0").rstrip(".")
    return f"{value:,}" if isinstance(value, int) else str(value)


# "20% of 250", "15 percent of 80" — the single most common shape of this
# request, and not valid Python until it is rewritten.
_PCT_OF_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent)\s+of\s+"
    r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)", re.I)
# A % between two numbers, spaced on both sides or on neither ("17 % 5",
# "10%3", "17 % -5"), is modulo. One written onto its number ("20%", "50% - 5")
# is a percentage.
_PCT_SIGN = r"(?:%(?!\d)|\s+%(?!\s*-?\d))"
_PCT_BARE_RE = re.compile(r"(\d+(?:\.\d+)?)" + _PCT_SIGN)
# "64.50 + 20%" is a total with a tip: 64.50 * 1.2, as on any calculator,
# not 64.50 + 0.2. Only a lone number or bracketed group counts as the base;
# a percentage added to anything longer is refused rather than guessed.
_PCT_OP = r"\s*([+-]|\bplus\b|\bminus\b)\s*"
_PCT_ADD_RE = re.compile(
    r"(?:^|(?<=[,(]))\s*(-?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
    r"|\([^()]*\))" + _PCT_OP + r"(\d+(?:\.\d+)?)\s*(?:%|percent\b)"
    r"(?=\s*(?:$|[,)]))", re.I)
_PCT_ADD_UNCLEAR_RE = re.compile(
    r"(?<=[\d)])" + _PCT_OP + r"(?:\d+(?:\.\d+)?|\.\d+)(?:" + _PCT_SIGN + r"|\s*percent\b)", re.I)

# People say "15 times 32" as often as "15*32", and the model relays it
# verbatim. Rewritten BEFORE parsing rather than taught to the parser, so the
# allow-list walk still only ever sees ordinary arithmetic.
#
# "divided by" and "multiplied by" come first: the alternation is ordered
# longest-first so "divided" can't match on its own and strand the "by".
_WORD_OPS = {
    "divided by": "/", "multiplied by": "*", "times": "*", "plus": "+",
    "minus": "-", "over": "/", "modulo": "%", "mod": "%", "x": "*",
}
_WORD_OPS_RE = re.compile(
    r"\b(?:divided\s+by|multiplied\s+by|times|plus|minus|over|(?:modulo|mod)(?!\s*\()|x)\b", re.I)


@register(
    "calculate",
    "Do arithmetic exactly. Use this for ANY calculation — percentages, tips, "
    "totals, splitting a bill, square roots — instead of working the number out "
    "yourself, which risks a confidently wrong answer. Accepts ordinary "
    "expressions ('1234*0.15', '(89+45)/3', 'sqrt(2)') and percentage phrasing "
    "('20% of 250').",
    {
        "type": "object",
        "properties": {
            "expression": {"type": "string",
                           "description": "The calculation, e.g. '18% of 64.50' or '(120+35)*3'."},
        },
        "required": ["expression"],
    },
    category="compute",
    aliases=["what's 20 percent of 250", "split 87 dollars four ways",
             "how much is a 20% tip on 64.50", "what's 15 times 32",
             "add these up for me", "what's the square root of 180"],
)
def calculate(expression: str) -> str:
    raw = (expression or "").strip()
    if not raw:
        return "(error: calculate needs an `expression`.)"

    expr = raw.rstrip("=?").strip()
    expr = _PCT_OF_RE.sub(lambda m: f"({m.group(1)}/100)*({m.group(2).replace(',', '')})", expr)
    expr = _PCT_ADD_RE.sub(
        lambda m: (f"({m.group(1).replace(',', '')})"
                   f"*(1{'-' if m.group(2).lower() in ('-', 'minus') else '+'}{m.group(3)}/100)"),
        expr)
    if _PCT_ADD_UNCLEAR_RE.search(expr):
        return (f"(error: I can't tell what the percentage in {raw!r} is a percentage of. "
                f"Write it as '20% of 155', or bracket the base: '(120+35) + 20%'.)")
    expr = _PCT_BARE_RE.sub(lambda m: f"({m.group(1)}/100)", expr)
    expr = expr.replace("×", "*").replace("÷", "/").replace("^", "**")
    expr = _WORD_OPS_RE.sub(lambda m: _WORD_OPS[m.group(0).lower()], expr)
    expr = _strip_thousands(expr)
    expr = _decimal_commas(expr)

    if len(expr) > 500:
        return "(error: that expression is too long.)"
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return (f"(error: I couldn't read {raw!r} as a calculation. "
                f"Try something like '18% of 64.50' or '(120+35)*3'.)")
    try:
        value = _eval(tree)
        # Formatting can fail too (an integer past Python's digit limit), so
        # it belongs inside the same guard as the evaluation.
        if isinstance(value, list):
            return ", ".join(_tidy(v) for v in value)
        return _tidy(value)
    except _BadExpression as e:
        return f"(error: {e}.)"
    except (ValueError, OverflowError, ZeroDivisionError) as e:
        return f"(error: {e}.)"
    except TypeError:
        return (f"(error: I couldn't work out {raw!r}: a function or operator got "
                f"values it can't use.)")


# --------------------------------------------------------------------------
# convert_units
# --------------------------------------------------------------------------
# Everything is defined against one base unit per dimension, so a conversion is
# always (value * factor_from) / factor_to. Temperature is the exception —
# it is affine, not linear — and is handled separately below.
_LENGTH = {"meter": 1.0, "meters": 1.0, "metre": 1.0, "metres": 1.0,
           "kilometer": 1000.0, "kilometers": 1000.0, "kilometre": 1000.0,
           "kilometres": 1000.0, "centimeter": .01, "centimeters": .01,
           "millimeter": .001, "millimeters": .001,
           "mm": .001, "cm": .01, "m": 1.0, "km": 1000.0,
           "in": .0254, "inch": .0254, "inches": .0254, "ft": .3048,
           "foot": .3048, "feet": .3048, "yd": .9144, "yard": .9144,
           "yards": .9144, "mi": 1609.344, "mile": 1609.344, "miles": 1609.344,
           "nmi": 1852.0}
_MASS = {"gram": .001, "grams": .001, "kilogram": 1.0, "kilograms": 1.0,
         "kilo": 1.0, "kilos": 1.0, "milligram": 1e-6, "milligrams": 1e-6,
         "mg": 1e-6, "g": .001, "kg": 1.0, "t": 1000.0, "tonne": 1000.0,
         "oz": .028349523125, "ounce": .028349523125, "ounces": .028349523125,
         "lb": .45359237, "lbs": .45359237, "pound": .45359237,
         "pounds": .45359237, "stone": 6.35029318, "st": 6.35029318}
_VOLUME = {"ml": .001, "l": 1.0, "liter": 1.0, "litre": 1.0, "liters": 1.0,
           "litres": 1.0, "tsp": .00492892159375, "tbsp": .01478676478125,
           "cup": .2365882365, "cups": .2365882365,
           "floz": .0295735295625, "fl oz": .0295735295625,
           "fluid ounce": .0295735295625, "fluid ounces": .0295735295625,
           "pints": .473176473, "quarts": .946352946,
           "milliliter": .001, "milliliters": .001, "millilitre": .001,
           "millilitres": .001, "pt": .473176473, "pint": .473176473,
           "qt": .946352946, "quart": .946352946,
           "gal": 3.785411784, "gallon": 3.785411784, "gallons": 3.785411784}
# A pint is 568 ml in the UK and Ireland, 473 ml in the US: the person's own, unless they say.
_IMPERIAL = {"tsp": .00591938802083, "tbsp": .0177581640625, "cup": .284130625, "cups": .284130625,
             "floz": .0284130625, "fl oz": .0284130625, "fluid ounce": .0284130625,
             "fluid ounces": .0284130625, "pt": .56826125, "pint": .56826125, "pints": .56826125,
             "qt": 1.1365225, "quart": 1.1365225, "quarts": 1.1365225,
             "gal": 4.54609, "gallon": 4.54609, "gallons": 4.54609}
_IMPERIAL_REGIONS = frozenset({"GB", "IE"})
_MEASURE = re.compile(r"^(us|u\.s\.|american|uk|imperial|british)\s+(.+)$")


def _volume_factor(unit: str) -> tuple[float, str] | None:
    """(litres per unit, "US"/"imperial"/"") for a volume unit; the system named in the unit
    ("US gallon", "imperial pint") wins over the person's country."""
    named = _MEASURE.match(unit)
    system = ""
    if named:
        system = "US" if named.group(1) in ("us", "u.s.", "american") else "imperial"
        unit = named.group(2)
    if unit not in _VOLUME:
        return None
    if unit not in _IMPERIAL:
        return _VOLUME[unit], ""
    if not system:
        system = "imperial" if region.region() in _IMPERIAL_REGIONS else "US"
    return (_IMPERIAL if system == "imperial" else _VOLUME)[unit], system


_TIME = {"ms": .001, "s": 1.0, "sec": 1.0, "second": 1.0, "seconds": 1.0,
         "min": 60.0, "minute": 60.0, "minutes": 60.0, "h": 3600.0,
         "hr": 3600.0, "hour": 3600.0, "hours": 3600.0, "day": 86400.0,
         "days": 86400.0, "week": 604800.0, "weeks": 604800.0}
_DATA = {"kilobyte": 1e3, "kilobytes": 1e3, "megabyte": 1e6, "megabytes": 1e6,
         "gigabyte": 1e9, "gigabytes": 1e9, "terabyte": 1e12, "terabytes": 1e12,
         "b": 1.0, "byte": 1.0, "bytes": 1.0, "kb": 1e3, "mb": 1e6, "gb": 1e9,
         "tb": 1e12, "kib": 1024.0, "mib": 1024.0 ** 2, "gib": 1024.0 ** 3,
         "tib": 1024.0 ** 4, "bit": .125, "bits": .125,
         "kilobit": 125.0, "kilobits": 125.0, "kbit": 125.0,
         "megabit": 125e3, "megabits": 125e3, "mbit": 125e3,
         "gigabit": 125e6, "gigabits": 125e6, "gbit": 125e6,
         "terabit": 125e9, "terabits": 125e9, "tbit": 125e9}
_SPEED = {"mps": 1.0, "m/s": 1.0, "kmh": 1 / 3.6, "km/h": 1 / 3.6,
          "kph": 1 / 3.6, "mph": .44704, "knot": .514444, "knots": .514444}

_DIMENSIONS = {"length": _LENGTH, "mass": _MASS, "volume": _VOLUME,
               "time": _TIME, "data": _DATA, "speed": _SPEED}
_TEMPS = {"c", "celsius", "f", "fahrenheit", "k", "kelvin"}


def _to_celsius(v: float, unit: str) -> float:
    if unit in ("c", "celsius"):
        return v
    if unit in ("f", "fahrenheit"):
        return (v - 32) * 5 / 9
    return v - 273.15


def _from_celsius(c: float, unit: str) -> float:
    if unit in ("c", "celsius"):
        return c
    if unit in ("f", "fahrenheit"):
        return c * 9 / 5 + 32
    return c + 273.15


def _norm_unit(unit: str) -> str:
    # "Mb" is megabits and "MB" megabytes; lowercasing would merge them.
    bits = re.fullmatch(r"([KMGT])b", (unit or "").strip())
    if bits:
        return bits.group(1).lower() + "bit"
    u = (unit or "").strip().lower().replace("°", " ")
    u = re.sub(r"\bdegrees?\b", " ", u)
    return re.sub(r"\s+", " ", u).strip()


@register(
    "convert_units",
    "Convert a measurement between units — length, weight, volume, "
    "temperature, speed, time, or data size. Use this rather than converting "
    "in your head. Example: value=180, from_unit='lb', to_unit='kg'.",
    {
        "type": "object",
        "properties": {
            "value": {"type": "number", "description": "The number to convert."},
            "from_unit": {"type": "string", "description": "Unit to convert FROM, e.g. 'lb', 'miles', 'F', 'GB'."},
            "to_unit": {"type": "string", "description": "Unit to convert TO, e.g. 'kg', 'km', 'C', 'MB'."},
        },
        "required": ["value", "from_unit", "to_unit"],
    },
    category="compute",
    aliases=["how many kilometers is a marathon", "what's 180 pounds in kilos",
             "convert 350 fahrenheit to celsius", "how many cups in a litre",
             "is 30 degrees hot in fahrenheit", "how many gigabytes is that"],
)
def convert_units(value: float, from_unit: str, to_unit: str) -> str:
    src = _norm_unit(from_unit)
    dst = _norm_unit(to_unit)
    if not src or not dst:
        return "(error: convert_units needs both `from_unit` and `to_unit`.)"
    if isinstance(value, bool):
        return f"(error: {value!r} isn't a number.)"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return f"(error: {value!r} isn't a number.)"
    if not math.isfinite(value):
        return f"(error: {value!r} isn't a finite number.)"

    if src in _TEMPS or dst in _TEMPS:
        if src not in _TEMPS or dst not in _TEMPS:
            return (f"(error: can't convert between {from_unit!r} and {to_unit!r} — "
                    f"one is a temperature and the other isn't.)")
        out = _from_celsius(_to_celsius(value, src), dst)
        return f"{_tidy(value)}°{src[0].upper()} = {_tidy(round(out, 4))}°{dst[0].upper()}"

    a, b = _volume_factor(src), _volume_factor(dst)
    if a is not None and b is not None:
        out = value * a[0] / b[0]
        if not math.isfinite(out):
            return "(error: that result is too large to show.)"
        # Outside the US the size meant is said, since the same word is two sizes.
        said = region.region() not in ("", "US")
        def label(unit: str, system: str) -> str:
            unit = _MEASURE.sub(r"\2", unit)
            return f"{unit} ({system})" if system and (said or system == "imperial") else unit
        return f"{_tidy(value)} {label(src, a[1])} = {_tidy(round(out, 4))} {label(dst, b[1])}"

    for dim, table in _DIMENSIONS.items():
        if src in table and dst in table:
            out = value * table[src] / table[dst]
            if not math.isfinite(out):
                return "(error: that value is too large to convert.)"
            return f"{_tidy(value)} {from_unit.strip()} = {_tidy(round(out, 10))} {to_unit.strip()}"

    known = {u for t in _DIMENSIONS.values() for u in t} | _TEMPS
    if src not in known:
        return f"(error: I don't know the unit {from_unit!r}.)"
    if dst not in known:
        return f"(error: I don't know the unit {to_unit!r}.)"
    return (f"(error: {from_unit!r} and {to_unit!r} measure different things, "
            f"so they can't be converted.)")


