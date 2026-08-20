"""Reply options — the tappable answers under a question from `/api/chat`.

WHY A TRAILER, AND WHY IT IS STRIPPED HERE

The general discovery bot answers in prose, so unlike `agent.py` — which knows
which branch it is in and hand-authors its buttons — there is nothing here that
knows what the possible answers are except the model that just asked. So the
model emits them, as a final line the diner never sees:

    Which biryani did you have in mind?
    [[OPTIONS]] Chicken | Mutton | Veg

Pipe-delimited rather than JSON on purpose. The trailer arrives mid-stream in
fragments; a truncated JSON object is unparseable garbage, where a truncated
pipe line simply yields fewer options. It also costs fewer tokens, and README
§2's third trap is that token cost here is the bill.

THE ONE THING THIS MODULE MUST NEVER DO is let `[[OPTIONS]]` reach a diner's
screen. `OptionsFilter` holds back the tail of every delta so a sentinel split
across chunk boundaries cannot be half-emitted, and every failure path — no
sentinel, an empty trailer, an unparseable one — yields zero options and
unmodified prose. If the model ignores the instruction entirely, the surface
behaves exactly as it did before this existed.

THE CAPS ARE WHATSAPP'S. They are duplicated from `whatsapp_api.py` rather than
imported because `agent.py` and `whatsapp_api.py` are stdlib-only by deliberate
decision (README §3) and cannot import from this package. Keeping the numbers
in step means a payload built here is renderable on WhatsApp unchanged, which
is what makes reusing it on that side later a wiring job rather than a redesign.
"""

from __future__ import annotations

# Two trailers, ONE filter. A second filter chained after the first would
# double the surface on which `[[` can escape to a diner's screen, and that is
# the only way this feature fails visibly — so both are recognised by the same
# hold-back machinery, tested once.
SENTINELS = {
    "[[OPTIONS]]": "options",
    "[[ADDRESS]]": "address",
}

# Held back from every delta. Sized to the LONGEST sentinel, because a partial
# match of any of them must never be emitted.
_HOLD = max(len(s) for s in SENTINELS) - 1

# Kept for readability at the call sites and in tests; both sentinels are the
# same length today, and `_HOLD` is what actually guards the stream.
SENTINEL = "[[OPTIONS]]"
SENTINEL_ADDRESS = "[[ADDRESS]]"

# Mirrors whatsapp_api.py — see the module docstring on why these are copied.
MAX_BUTTONS = 3
BUTTON_TITLE = 20
MAX_LIST_ROWS = 10
LIST_ROW_TITLE = 24


def _clip(text: str, limit: int) -> str:
    """Collapse whitespace and truncate, matching `whatsapp_api._clip`."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class OptionsFilter:
    """Splits a streaming reply into visible prose and a trailing options line.

    Usage mirrors the stream it wraps: `feed()` every delta and emit whatever
    it returns, then `finish()` once for the remainder and the parsed options.
    """

    def __init__(self) -> None:
        # Text received but not yet safe to emit — see `feed`.
        self._pending = ""
        # None until a sentinel is seen; everything after it accumulates here.
        self._trailer: str | None = None
        # Which sentinel fired: "options", "address", or None.
        self._kind: str | None = None

    def feed(self, delta: str) -> str:
        """Return the part of `delta` that is safe to show the diner now."""
        if self._trailer is not None:
            self._trailer += delta
            return ""

        self._pending += delta

        # The EARLIEST sentinel wins. A model that emits both keeps the first,
        # which is the one it committed to before changing its mind.
        hit = min(
            (
                (self._pending.find(token), token, kind)
                for token, kind in SENTINELS.items()
                if self._pending.find(token) != -1
            ),
            default=None,
        )
        if hit is not None:
            found, token, kind = hit
            # The newline the model puts before the sentinel would otherwise
            # become a trailing blank line in the answer.
            visible = self._pending[:found].rstrip()
            self._kind = kind
            self._trailer = self._pending[found + len(token) :]
            self._pending = ""
            return visible

        # Hold back one character less than the longest sentinel. One arriving
        # split across deltas — "[[OP" then "TIONS]] a | b" — is then always
        # reassembled before any of it could have been emitted, because the
        # longest possible partial match is exactly that long.
        hold = _HOLD
        if len(self._pending) <= hold:
            return ""

        emit, self._pending = self._pending[:-hold], self._pending[-hold:]

        # Trailing whitespace is held back too, because the model writes a
        # newline BEFORE the sentinel. Emitted eagerly, that newline is already
        # gone by the time the sentinel is recognised, and the answer ends with
        # a stray blank line that no later `rstrip` can reach. Held, it is
        # released the moment an ordinary character follows it instead.
        settled = emit.rstrip()
        if settled != emit:
            self._pending = emit[len(settled) :] + self._pending
            emit = settled

        return emit

    def finish(self) -> tuple[str, str | None, list[str]]:
        """`(remaining_text, kind, options)`.

        `kind` is "options", "address", or None. `options` is populated only
        for "options" — an address request carries no payload, because the
        fields are the client's business and a model choosing them is a model
        inventing a form.
        """
        if self._trailer is None:
            # No sentinel ever arrived, so the held-back tail is ordinary text.
            tail, self._pending = self._pending, ""
            return tail, None, []
        if self._kind == "address":
            return "", "address", []
        return "", "options", parse(self._trailer)


def parse(trailer: str) -> list[str]:
    """`" Chicken | Mutton | Veg "` -> `["Chicken", "Mutton", "Veg"]`.

    Anything unparseable yields `[]`. Only the FIRST line is read: a model that
    keeps writing after the trailer should lose the extra text, not smuggle it
    into a button.
    """
    body = trailer.strip()
    if not body:
        return []

    seen: set[str] = set()
    options: list[str] = []
    for raw in body.splitlines()[0].split("|"):
        option = " ".join(raw.split())
        if not option:
            continue
        # Case-insensitive, because "Veg" and "veg" as two buttons is a bug the
        # diner is left to interpret.
        key = option.casefold()
        if key in seen:
            continue
        seen.add(key)
        options.append(option)

    return options[:MAX_LIST_ROWS]


def payload(options: list[str]) -> dict[str, object] | None:
    """The `data-options` event body, or None when there is nothing to show.

    Three or fewer become buttons and more become a list, which is exactly the
    choice `agent.py` makes between `send_buttons` and `send_list`.
    """
    if not options:
        return None

    style = "buttons" if len(options) <= MAX_BUTTONS else "list"
    limit = BUTTON_TITLE if style == "buttons" else LIST_ROW_TITLE
    return {"options": [_clip(o, limit) for o in options], "style": style}
